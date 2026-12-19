"""Run a test locally and produce an evidence manifest per run.

Flow (docs/architecture.md, local variant): merge the test's lab.yaml files into an inputs
bundle (ADR 0013) and check it →
resolve customer credentials for the test account → Customer Agent explores → build
the manifest → judge (M2) → clean up what the run created (Janitor, M4).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import httpx

from customer_agent_lab import config, faults, lab
from customer_agent_lab.agents.customer_agent.agent import TimeLimit, build_customer_agent
from customer_agent_lab.agents.customer_agent.prompt import build_task
from customer_agent_lab.agents.customer_agent.transcript import Transcript
from customer_agent_lab.evidence import EvidenceStore, Masker, new_run_id, utcnow
from customer_agent_lab.lambdas import endpoints, service_models
from customer_agent_lab.tools import node_command
from customer_agent_lab.tools.api_exec import LocalSubprocessRunner, make_api_tool, make_file_tool
from customer_agent_lab.tools.browser import PlaywrightBrowser, make_browser_tool
from customer_agent_lab.tools.console import (
    CredentialsSigninProvider,
    LambdaSigninProvider,
    make_console_tool,
)
from customer_agent_lab.tools.guide import USER_AGENT, Guide, GuideError, make_guide_tools
from customer_agent_lab.tools.idc_signin import (
    DEFAULT_SIGN_IN_HOSTS,
    load_user,
    make_idc_signin_tool,
)
from customer_agent_lab.tools.image_build import make_image_build_tools
from customer_agent_lab.tools.journal import (
    ApprovalProvider,
    DenyAll,
    SessionState,
    make_journal_tools,
    make_wait_tool,
)
from customer_agent_lab.tools.presigned import make_presigned_url_tool, presign_commands
from customer_agent_lab.tools.sandbox_tools import AwsCli, CliTool, aws_cli_from, resolve_tools
from customer_agent_lab.tools.scripts import make_script_tool
from customer_agent_lab.tools.shells import make_shell_tools


class RunError(RuntimeError):
    pass


@dataclass
class TargetIdentity:
    account: str
    arn: str


@dataclass
class Customer:
    """How the runner acts as the customer.

    ``env`` gives AWS_* variables for one command; ``session`` a boto3 session for harness
    work in the test account (fixtures, cleanup). Both None means the backend's own
    identity (same-account Code Interpreter role, ADR 0006).
    """

    env: Callable[[], dict[str, str]] | None = None
    session: Callable[[], boto3.Session] | None = None
    # AWS_ENDPOINT_URL_<SERVICE> for commands in the test account (#26); set by
    # with_target, also when env is None (the backend's own identity).
    endpoint_env: dict[str, str] = field(default_factory=dict)
    # target.service_models on this machine (#28); commands get it as AWS_DATA_PATH.
    models_dir: Path | None = None

    def with_target(self, overrides: dict[str, str], models_dir: Path | None = None) -> Customer:
        """This customer with ``target.endpoint_overrides`` and ``target.service_models``
        applied to its commands and boto3 clients."""
        if not overrides and models_dir is None:
            return self
        if models_dir is not None:
            service_models.check(models_dir)
        session = self.session

        def wrapped() -> Any:
            assert session is not None
            s = session()
            if models_dir is not None:
                service_models.add_to_session(s, models_dir)
            return endpoints.wrap(s, overrides)

        return Customer(
            self.env,
            wrapped if session else None,
            endpoints.env_vars(overrides),
            models_dir,
        )

    def command_env(self) -> dict[str, str]:
        """Variables for commands run on this machine (local CLI, fault scripts)."""
        env = dict(self.endpoint_env)
        if self.models_dir is not None:
            env[service_models.DATA_PATH_ENV] = str(self.models_dir)
        return env


@dataclass
class RunOptions:
    test_dir: Path  # a test directory, or an inputs bundle (cloud runs)
    runs_root: Path = Path("runs")
    target_profile: str | None = None
    platform_profile: str | None = None
    bedrock_region: str | None = None
    model_override: str | None = None
    repeat: int | None = None
    max_turns: int = 150
    headless: bool = True
    record_video: bool = False
    approvals: ApprovalProvider = field(default_factory=DenyAll)
    # Called with the target identity before anything runs; return False to abort.
    confirm_target: Callable[[TargetIdentity], bool] = lambda _: True
    callback_handler: Any = None
    judge: bool = True
    on_judge_error: Callable[[Path, Exception], None] = lambda _d, _e: None
    # "local": subprocess + local Playwright. "agentcore": Code Interpreter + AgentCore Browser.
    backend: str = "local"
    code_interpreter_id: str | None = None
    browser_id: str | None = None
    agentcore_region: str | None = None
    run_id: str | None = None  # fixed run id (repeat must be 1)
    # Console sign-in (D11). On agentcore, the platform's sign-in Lambda; locally, the
    # target credentials themselves (they must be temporary).
    console_signin: bool = True
    signin_function: str | None = None
    # Janitor (D5) after each run; locally it uses the target credentials.
    cleanup: bool = True


@dataclass
class Backend:
    """Where the Customer Agent's commands and browser actually run."""

    name: str
    command_runner: Any
    browser: Any
    file_writer: Callable[[str, bytes], None] | None
    closers: list[Callable[[], None]]
    signin: Any = None  # SigninProvider or None

    def close(self) -> None:
        for close in self.closers:
            # Best effort: failing to close one backend must not skip the others.
            with contextlib.suppress(Exception):
                close()


def _is_placeholder(value: str) -> bool:
    """True for sample values such as ``<model-id>`` or ``arn:aws:iam::<account-id>:role/x``."""
    return re.search(r"<[^<>]+>", value) is not None


def mask_account_ids(product: dict[str, Any]) -> bool:
    """Credentials are always redacted; account IDs only if the product asks (default)."""
    return product.get("evidence", {}).get("mask_account_ids", True)


def target_role_arn(product: dict[str, Any]) -> str | None:
    """``target.account_role_arn``, or None for same-account mode. Placeholders are errors:
    silently ignoring one could run against an account the operator did not intend."""
    role_arn = product["target"].get("account_role_arn")
    if role_arn and _is_placeholder(role_arn):
        raise RunError(
            f"target.account_role_arn is a placeholder ({role_arn}); set a real role ARN, "
            "or remove it to use the platform's customer role (same account)"
        )
    return role_arn or None


def max_turns(
    opts: RunOptions, charter: dict[str, Any], product: dict[str, Any] | None = None
) -> int:
    """Turn cap: budget.max_turns of the test, else the option."""
    default = ((product or {}).get("budget") or {}).get("max_turns_per_run", opts.max_turns)
    return charter.get("budget", {}).get("max_turns", default)


def endpoint_overrides(product: dict[str, Any]) -> dict[str, str]:
    """``target.endpoint_overrides`` (#26), checked: service name -> https URL."""
    return endpoints.check(product["target"].get("endpoint_overrides"))


def models_dir(product: dict[str, Any], base: Path) -> Path | None:
    """``target.service_models`` (#28) as an absolute path; relative ones are in ``base``
    (the inputs bundle)."""
    rel = product["target"].get("service_models")
    return (Path(base) / rel).resolve() if rel else None


def apply_target(customer: Customer, product: dict[str, Any], base: Path) -> Customer:
    return customer.with_target(endpoint_overrides(product), models_dir(product, base))


def resolve_models(product: dict[str, Any], override: str | None) -> dict[str, str]:
    models = dict(product["model"])
    models.setdefault("browser_operator", models["customer_agent"])
    if override:
        models = {k: override for k in models}
    bad = [k for k, v in models.items() if _is_placeholder(v)]
    if bad:
        raise RunError(
            f"model IDs for {', '.join(bad)} are placeholders; set model in lab.yaml "
            "or pass --model"
        )
    return models


def _frozen_env(session: boto3.Session) -> Callable[[], dict[str, str]]:
    def env() -> dict[str, str]:
        creds = session.get_credentials()
        if creds is None:
            raise RunError("no credentials for the target profile")
        frozen = creds.get_frozen_credentials()
        out = {"AWS_ACCESS_KEY_ID": frozen.access_key, "AWS_SECRET_ACCESS_KEY": frozen.secret_key}
        if frozen.token:
            out["AWS_SESSION_TOKEN"] = frozen.token
        return out

    return env


@dataclass
class Prepared:
    """A test merged into an inputs bundle and checked, ready to run."""

    bundle_dir: Path
    settings: dict[str, Any]
    product: dict[str, Any]
    charter: dict[str, Any]
    _tmp: Any = None

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()


def prepare(test_dir: Path) -> Prepared:
    """Bundle a test (or take an existing bundle) and check it, before anything starts."""
    tmp = None
    try:
        if lab.is_bundle(test_dir):
            bundle_dir = test_dir
        else:
            tmp = tempfile.TemporaryDirectory(prefix="cal-inputs-")
            bundle_dir = Path(tmp.name) / "inputs"
            lab.bundle(lab.load(test_dir), bundle_dir)
        settings = lab.read_bundle(bundle_dir)
        lab.check_bundle(bundle_dir, settings)
    except Exception as e:
        if tmp is not None:
            tmp.cleanup()
        if isinstance(e, ValueError) and not isinstance(e, config.ValidationError):
            raise RunError(str(e)) from e
        raise
    return Prepared(
        bundle_dir, settings, lab.product_view(settings), lab.charter_view(settings), tmp
    )


def run_test(opts: RunOptions) -> list[Path]:
    """Run the test ``repeat`` times. Returns the run directories."""
    prepared = prepare(opts.test_dir)
    try:
        return _run_prepared(opts, prepared)
    finally:
        prepared.close()


def _run_prepared(opts: RunOptions, prepared: Prepared) -> list[Path]:
    from strands.models import BedrockModel

    from customer_agent_lab.models import bedrock_model

    product, charter = prepared.product, prepared.charter
    models = resolve_models(product, opts.model_override)
    region = product["target"]["regions"][0]

    if opts.backend not in ("local", "agentcore"):
        raise RunError(f"unknown backend: {opts.backend}")
    if opts.run_id and (opts.repeat or charter.get("repeat", 1)) != 1:
        raise RunError("a fixed run_id requires repeat=1")
    customer: Customer | None = None
    identity: TargetIdentity | None = None
    role_arn = target_role_arn(product)
    if faults.charter_faults(charter) and not role_arn:
        raise RunError("faults need target.account_role_arn (a separate test account)")
    if opts.backend == "local":
        customer = apply_target(
            local_customer(opts.target_profile, role_arn, region), product, prepared.bundle_dir
        )
        assert customer.session is not None
        ident = customer.session().client("sts").get_caller_identity()
        identity = TargetIdentity(ident["Account"], ident["Arn"])
        if not opts.confirm_target(identity):
            raise RunError("aborted by operator")

    platform = boto3.Session(profile_name=opts.platform_profile, region_name=opts.bedrock_region)

    def bedrock(model_id: str) -> BedrockModel:
        return bedrock_model(model_id, boto_session=platform)

    versions = {
        "test": {
            "name": prepared.settings["name"],
            "product": product["id"],
            "sha256": lab.bundle_sha256(prepared.bundle_dir),
        }
    }
    repeat = opts.repeat or charter.get("repeat", 1)
    run_dirs = []
    for i in range(1, repeat + 1):
        run_dir = _run_once(
            opts,
            prepared,
            models,
            region,
            identity,
            customer,
            role_arn,
            bedrock,
            versions,
            i,
        )
        run_dirs.append(run_dir)
        if opts.judge:
            try:
                judge_and_report(run_dir, bedrock(models["judge"]), models["judge"])
            except Exception as e:  # keep the run's evidence even if judging fails
                opts.on_judge_error(run_dir, e)
        if opts.cleanup and customer is not None and customer.session is not None:
            cleanup_run(customer.session(), product, run_dir)
    return run_dirs


def local_customer(profile: str | None, role_arn: str | None, region: str) -> Customer:
    base = boto3.Session(profile_name=profile, region_name=region)
    if role_arn:
        creds = AssumedRoleCredentials(base.client("sts"), role_arn, "customer-agent-lab")
        return Customer(creds.env, lambda: creds.session(region))
    return Customer(_frozen_env(base), lambda: base)


def agentcore_customer(role_arn: str | None, run_id: str, region: str) -> Customer:
    if not role_arn:
        return Customer()
    sts = boto3.Session(region_name=region).client("sts")
    creds = AssumedRoleCredentials(sts, role_arn, f"cal-{run_id}")
    return Customer(creds.env, lambda: creds.session(region))


class AssumedRoleCredentials:
    """Temporary credentials for ``role_arn``, re-assumed shortly before they expire.

    ``env()`` returns them as AWS_* environment variables for one command (ADR 0007).
    """

    REFRESH_MARGIN_SECONDS = 600

    def __init__(self, sts: Any, role_arn: str, session_name: str, duration: int = 3600):
        self.sts, self.role_arn, self.session_name, self.duration = (
            sts,
            role_arn,
            session_name[:64],
            duration,
        )
        self._creds: dict[str, Any] | None = None

    def _fresh(self) -> dict[str, Any]:
        now = datetime.now(UTC)
        if self._creds is None or (self._creds["Expiration"] - now).total_seconds() < (
            self.REFRESH_MARGIN_SECONDS
        ):
            self._creds = self.sts.assume_role(
                RoleArn=self.role_arn,
                RoleSessionName=self.session_name,
                DurationSeconds=self.duration,
            )["Credentials"]
        return self._creds

    def env(self) -> dict[str, str]:
        c = self._fresh()
        return {
            "AWS_ACCESS_KEY_ID": c["AccessKeyId"],
            "AWS_SECRET_ACCESS_KEY": c["SecretAccessKey"],
            "AWS_SESSION_TOKEN": c["SessionToken"],
        }

    def session(self, region: str) -> boto3.Session:
        e = self.env()
        return boto3.Session(
            aws_access_key_id=e["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=e["AWS_SECRET_ACCESS_KEY"],
            aws_session_token=e["AWS_SESSION_TOKEN"],
            region_name=region,
        )


def cleanup_run(
    session: boto3.Session, product: dict[str, Any], run_dir: Path, dry_run: bool = False
) -> dict[str, Any]:
    """Run the Janitor for one run and save its result as ``janitor.json``."""
    from customer_agent_lab.lambdas import janitor

    prefix = product["target"].get("resource_name_prefix")
    if not prefix:
        result: dict[str, Any] = {"skipped": "product has no resource_name_prefix"}
    else:
        try:
            result = janitor.run(
                session,
                prefix,
                run_id=run_dir.name,
                dry_run=dry_run,
                deployment=os.environ.get("CAL_DEPLOYMENT") or None,
            )
        except Exception as e:  # report; never fail the run over cleanup
            result = {"error": f"{type(e).__name__}: {e}"}
    result = endpoints.redact(result, product["target"].get("endpoint_overrides"))
    if mask_account_ids(product):
        from customer_agent_lab.cloud.client import mask_janitor

        result = mask_janitor(result)
    (run_dir / "janitor.json").write_text(json.dumps(result, indent=2, default=str))
    from customer_agent_lab.report import refresh_report

    refresh_report(run_dir)
    return result


def judge_and_report(run_dir: Path, model: Any, model_id: str, inputs: Any = None) -> Path:
    """Judge a finished run and render report.md. Returns the report path. ``inputs``
    picks another rubric and references (re-judging, ADR 0020)."""
    from customer_agent_lab.agents.judge.judge import judge_run
    from customer_agent_lab.report import write_report

    judge_run(run_dir, model, model_id, inputs)
    return write_report(run_dir)


def _run_once(
    opts: RunOptions,
    prepared: Prepared,
    models: dict[str, str],
    region: str,
    identity: TargetIdentity | None,
    customer: Customer | None,
    role_arn: str | None,
    bedrock: Callable[[str], Any],
    versions: dict[str, Any],
    repeat_index: int,
) -> Path:
    run_id = opts.run_id or new_run_id()
    if customer is None:  # agentcore: one role session per run, named after it
        customer = apply_target(
            agentcore_customer(role_arn, run_id, opts.agentcore_region or region),
            prepared.product,
            prepared.bundle_dir,
        )
    overrides = endpoint_overrides(prepared.product)
    masker = Masker()
    for value, placeholder in endpoints.mask_pairs(overrides):  # never in evidence or prompts
        masker.add(value, placeholder)
    store = EvidenceStore(opts.runs_root, run_id, masker)
    # The inputs bundle (ADR 0013): merged settings and every file they name, including the
    # Judge-only rubric and references. The Judge reads only this copy.
    inputs = store.run_dir / "inputs"
    lab.copy_bundle(prepared.bundle_dir, inputs)
    product, charter, settings = prepared.product, prepared.charter, prepared.settings
    started_at, t0 = utcnow(), time.monotonic()
    state = SessionState()
    time_limit = TimeLimit(product["budget"]["max_minutes_per_run"] * 60)
    transcript = Transcript(store)  # agent_transcript.jsonl, never given to the Judge (D3)
    allowed = product["allowed_domains"]

    http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30)
    outcome: dict[str, Any]
    usage: dict[str, int] = {}
    guide = Guide(allowed, inputs, http, store)
    backend: Backend | None = None
    clients: dict[str, Any] = {}
    cli_tools = resolve_tools(product["target"].get("cli_tools", []))  # checked in run_charter
    aws_cli = aws_cli_from(product["target"].get("aws_cli"))
    node_policy = node_command.policy_from(product["target"].get("node_commands"))
    try:
        backend = _make_backend(
            opts,
            store,
            region,
            allowed,
            customer,
            cli_tools,
            node_policy,
            # Sessions start before the fixtures; the agent's budget starts after them.
            (product["budget"]["max_minutes_per_run"] + _setup_minutes(inputs, product, charter))
            * 60,
            aws_cli,
        )
        if identity is None:
            identity = _identity_via(backend.command_runner)
        clients = client_versions(backend.command_runner, backend.name, aws_cli is not None)
        if mask_account_ids(product):
            masker.add_account(identity.account)
        environment = _prepare_fixtures(
            opts, inputs, product, charter, customer, run_id, region, store
        )
        workspace_files: list[str] = []
        if ws := product.get("workspace"):
            from customer_agent_lab.tools.api_exec import _local_writer
            from customer_agent_lab.workspace import copy_workspace

            writer = backend.file_writer or _local_writer(store)
            workspace_files = copy_workspace(inputs / ws, writer, store)
        time_limit.restart()  # fixture setup does not count against the agent's budget
        for src in product["guide"]:
            try:
                guide.load(src["type"], src["value"])
            except (GuideError, httpx.HTTPError) as e:
                store.record(
                    "note",
                    f"agent_failure: could not load guide {src['value']}: {e}",
                    data={"kind": "agent_failure", "source": src},
                )
        if not guide.pages:
            raise RunError("no guide pages could be loaded")

        forbidden = charter.get("constraints", {}).get("forbidden_actions", [])
        operator = bedrock(models["browser_operator"])
        tools = [
            *make_guide_tools(guide),
            make_api_tool(backend.command_runner, store, tools=cli_tools),
            make_file_tool(store, backend.file_writer),
            make_browser_tool(backend.browser, store, operator, forbidden),
            *make_journal_tools(store, state, opts.approvals),
            make_wait_tool(store, time_limit.seconds_left),
        ]
        if node_policy is not None:
            tools.append(
                node_command.make_node_tool(
                    backend.command_runner, store, node_policy, backend.name
                )
            )
        close_shells: Callable[[], None] | None = None
        if backend.name == "agentcore" or product["target"].get("shells", {}).get("local"):
            shell_tools, close_shells = make_shell_tools(
                backend.command_runner, store, backend.name, cli_tools
            )
            tools += shell_tools
        # Locally, shells would run on the operator's machine: only with target.shells.local.
        if product["target"].get("allow_scripts"):
            if backend.name == "agentcore":
                tools.append(make_script_tool(backend.command_runner, store))
            else:  # never run model-written scripts on the operator's machine
                store.record(
                    "note",
                    "observation: scripts are disabled on the local backend",
                    data={"kind": "observation", "detail": "allow_scripts ignored locally"},
                )
        if idc := product["target"].get("identity_center"):
            session = customer.session() if customer.session else boto3.Session()
            try:
                idc_user = load_user(session, idc["secret_id"], idc.get("region", region))
            except Exception as e:  # never with the secret's content
                raise RunError(
                    f"could not read the Identity Center test user: {type(e).__name__}"
                ) from None
            tools.append(
                make_idc_signin_tool(
                    backend.browser,
                    store,
                    idc_user,
                    idc.get("sign_in_hosts") or DEFAULT_SIGN_IN_HOSTS,
                )
            )
        if builds := product["target"].get("image_builds"):
            tools += make_image_build_tools(
                backend.command_runner, store, run_id, region, builds["project"], builds["bucket"]
            )
        if backend.signin is not None:
            tools.append(make_console_tool(backend.signin, backend.browser, store, run_id, region))
        tools.append(
            make_presigned_url_tool(
                backend.command_runner,
                backend.browser,
                store,
                allowed,
                presign_commands(product["target"].get("presigned_url_commands")),
                cli_tools,
            )
        )
        fault_ctl = _fault_controller(
            opts, inputs, product, charter, customer, run_id, region, store, environment
        )
        if fault_ctl is not None and fault_ctl.agent_triggerable:
            tools.append(fault_ctl.make_tool())
        agent = build_customer_agent(
            bedrock(models["customer_agent"]),
            tools,
            product,
            charter,
            run_id,
            hooks=[time_limit],
            callback_handler=opts.callback_handler,
            console=backend.signin is not None,
            scripts=any(getattr(t, "tool_name", "") == "run_script" for t in tools),
            shells=any(getattr(t, "tool_name", "") == "open_shell" for t in tools),
            environment=environment,
            method=_read_optional(inputs, settings.get("working_method")),
            workspace_files=workspace_files,
            transcript=transcript,
        )
        limits: dict[str, int] = {"turns": max_turns(opts, charter, product)}
        if token_cap := product["budget"].get("max_total_tokens_per_run"):
            limits["total_tokens"] = token_cap
        try:
            if fault_ctl is not None:
                fault_ctl.start()  # timed faults count from the start of the agent's session
            result = agent(build_task(charter), limits=limits)
            outcome = _outcome(state, result.stop_reason, time_limit.hit, str(result))
            usage = _usage(result.metrics)
        except Exception as e:
            outcome = {
                "status": "error",
                "reported_by": "runner",
                "summary": f"{type(e).__name__}: {e}",
            }
        finally:
            if fault_ctl is not None:
                fault_ctl.stop()
            if close_shells is not None:
                close_shells()
    except Exception as e:
        outcome = {
            "status": "error",
            "reported_by": "runner",
            "summary": f"{type(e).__name__}: {e}",
        }
    finally:
        if backend is not None:
            backend.close()
        http.close()

    manifest = {
        "run_id": run_id,
        **versions,
        "guide": guide.loaded_sources,
        "conditions": {
            "models": models,
            "region": region,
            "stage": product["target"].get("stage", "prod"),
            "backend": opts.backend,
            **({"endpoint_overrides": sorted(overrides)} if overrides else {}),
            **(
                {
                    "service_models": [
                        {k: m[k] for k in ("service", "api_version", "sha256")}
                        for m in service_models.check(customer.models_dir)
                    ]
                }
                if customer.models_dir is not None
                else {}
            ),
            **({"clients": clients} if clients else {}),
            "repeat_index": repeat_index,
        },
        "started_at": started_at,
        "ended_at": utcnow(),
        "elapsed_seconds": round(time.monotonic() - t0, 1),
        "outcome": {**outcome, "summary": masker.mask(outcome.get("summary", ""))},
        "usage": usage,
        "context": transcript.context(),
        "items": store.items_as_dicts(),
    }
    config.validate("manifest", manifest, source=f"{run_id}/manifest.json")
    store.write_json("manifest.json", manifest)
    return store.run_dir


def _setup_minutes(inputs: Path, product: dict[str, Any], charter: dict[str, Any]) -> int:
    from customer_agent_lab import fixtures

    return fixtures.setup_minutes(product, charter, inputs)


def _fault_controller(
    opts: RunOptions,
    inputs: Path,
    product: dict[str, Any],
    charter: dict[str, Any],
    customer: Customer,
    run_id: str,
    region: str,
    store: EvidenceStore,
    environment: list[dict[str, Any]],
) -> faults.FaultController | None:
    """Faults the charter uses (ADR 0011), run with the test account's credentials."""
    if not faults.charter_faults(charter):
        return None
    if customer.env is None:
        raise RunError("faults need target.account_role_arn (a separate test account)")
    return faults.FaultController(
        inputs,
        product,
        charter,
        store,
        customer.env,
        {
            **faults.context_env(run_id, region, config.run_tags(product, run_id), environment),
            **customer.command_env(),
        },
        opts.approvals,
    )


def _read_optional(base: Path, rel: str | None) -> str | None:
    return (base / rel).read_text(encoding="utf-8") if rel else None


def _prepare_fixtures(
    opts: RunOptions,
    inputs: Path,
    product: dict[str, Any],
    charter: dict[str, Any],
    customer: Customer,
    run_id: str,
    region: str,
    store: EvidenceStore,
) -> list[dict[str, Any]]:
    from customer_agent_lab import fixtures

    if not charter.get("fixtures"):
        return []
    if customer.session is None:
        raise RunError("fixtures need target.account_role_arn (a separate test account)")
    try:
        env = fixtures.prepare(
            customer.session(),
            product,
            charter,
            inputs,
            run_id,
            region,
            log=lambda m: store.record("note", f"fixture: {m}", data={"kind": "fixture"}),
        )
    except fixtures.FixtureError as e:
        store.record(
            "note", f"agent_failure: {e}"[:200], data={"kind": "agent_failure", "detail": str(e)}
        )
        raise RunError(str(e)) from e
    for f in env:
        store.record(
            "note",
            f"fixture ready: {f['name']} ({f['stack_name']})",
            data={"kind": "fixture", **f},
        )
    return env


def _make_backend(
    opts: RunOptions,
    store: EvidenceStore,
    region: str,
    allowed: list[str],
    customer: Customer,
    cli_tools: list[CliTool],
    node_policy: node_command.NodePolicy | None,
    budget_seconds: int,
    aws_cli: AwsCli | None = None,
) -> Backend:
    masker = store.masker
    if opts.backend == "local":
        assert customer.env is not None
        missing = [t.name for t in cli_tools if shutil.which(t.name) is None]
        if missing:
            raise RunError(f"CLI tools not found on PATH for the local backend: {missing}")
        if node_policy is not None and shutil.which(node_command.PLUGIN) is None:
            raise RunError(f"node_commands needs {node_command.PLUGIN} on PATH")
        browser = PlaywrightBrowser(
            allowed,
            mask_pairs=masker.pairs,
            headless=opts.headless,
            video_dir=store.run_dir / "evidence" / "video" if opts.record_video else None,
        )
        env = customer.env
        runner = LocalSubprocessRunner(store.workspace_dir, env, region, customer.command_env())
        signin = CredentialsSigninProvider(env) if opts.console_signin else None
        return Backend("local", runner, browser, None, [browser.close], signin)

    from customer_agent_lab.tools.agentcore_backends import (
        DEFAULT_BROWSER_ID,
        AgentCoreBrowser,
        CodeInterpreterRunner,
    )

    if not opts.code_interpreter_id:
        raise RunError("the agentcore backend needs a code interpreter id")
    ac_region = opts.agentcore_region or region
    sandbox_tools = list(cli_tools)
    if node_policy is not None:
        sandbox_tools.append(node_policy.plugin)
    # Sessions outlive the run's time budget a little, so cleanup steps still work.
    session_seconds = min(budget_seconds + 1800, 8 * 3600)
    runner = CodeInterpreterRunner(
        opts.code_interpreter_id,
        ac_region,
        region,
        session_timeout_seconds=session_seconds,
        credentials=customer.env,
        cli_tools=sandbox_tools,
        extra_env=customer.endpoint_env,
        service_models=service_models.files(customer.models_dir) if customer.models_dir else None,
        files={node_command.HELPER_FILE: node_command.helper_source()} if node_policy else None,
        aws_cli=aws_cli,
    )
    browser = AgentCoreBrowser(
        allowed,
        ac_region,
        identifier=opts.browser_id or DEFAULT_BROWSER_ID,
        session_timeout_seconds=session_seconds,
        mask_pairs=masker.pairs,
    )
    signin = None
    if opts.console_signin and customer.env is not None:  # cross-account: build it here
        signin = CredentialsSigninProvider(customer.env)
    elif opts.console_signin and opts.signin_function:  # same account: platform Lambda
        signin = LambdaSigninProvider(opts.signin_function, ac_region)
    closers = [browser.close, runner.close]
    return Backend("agentcore", runner, browser, runner.write_file, closers, signin)


_CLIENT_LIBS = (
    "import importlib.metadata as m, json\n"
    "out = {}\n"
    "for name in ('boto3', 'botocore'):\n"
    "    try:\n"
    "        out[name] = m.version(name)\n"
    "    except m.PackageNotFoundError:\n"
    "        out[name] = None\n"
    "print(json.dumps(out))\n"
)


def _first_line(stdout: str, stderr: str) -> str | None:
    lines = (stdout.strip() or stderr.strip()).splitlines()
    return lines[0][:200] if lines else None


def client_versions(runner: Any, backend: str, pinned: bool = False) -> dict[str, Any]:
    """The client versions the customer's commands run with (#55): the first line of
    ``aws --version`` and, in the sandbox, boto3 and botocore of its python3. A probe
    that fails leaves its entry out; it never fails the run."""
    if backend == "local":
        return local_client_versions()
    out: dict[str, Any] = {}
    result = runner.run(["aws", "--version"], 60)
    if result.exit_code == 0 and (line := _first_line(result.stdout, result.stderr)):
        out["aws_cli"] = line
        out["aws_cli_source"] = "pinned" if pinned else "sandbox"
    result = runner.run(["python3", "-c", _CLIENT_LIBS], 60)
    if result.exit_code == 0:
        try:
            libs = json.loads(result.stdout.strip().splitlines()[-1])
            out.update({k: libs.get(k) for k in ("boto3", "botocore")})
        except (ValueError, IndexError, AttributeError):
            pass
    return out


def local_client_versions() -> dict[str, Any]:
    """``aws --version`` of the operator's CLI, without credentials. Python libraries are
    not recorded: locally, python is the harness's own, not the customer's."""
    aws = shutil.which("aws")
    if aws is None:
        return {}
    try:
        proc = subprocess.run(
            [aws, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    line = _first_line(proc.stdout, proc.stderr)
    if proc.returncode != 0 or not line:
        return {}
    return {"aws_cli": line, "aws_cli_source": "local"}


def _identity_via(runner: Any) -> TargetIdentity:
    """Ask the backend itself who the customer is (e.g. the code interpreter's role)."""
    result = runner.run(["aws", "sts", "get-caller-identity", "--output", "json"], 60)
    if result.exit_code != 0:
        raise RunError(f"could not determine the customer identity: {result.stderr[:300]}")
    ident = json.loads(result.stdout)
    return TargetIdentity(ident["Account"], ident["Arn"])


def _outcome(state: SessionState, stop_reason: str, time_hit: bool, last: str) -> dict[str, Any]:
    if state.outcome:
        return {"status": state.outcome, "reported_by": "agent", "summary": state.summary}
    if time_hit or stop_reason.startswith("limit_"):
        reason = "time limit" if time_hit else stop_reason.removeprefix("limit_").replace("_", " ")
        return {
            "status": "budget_exhausted",
            "reported_by": "runner",
            "summary": f"Stopped: {reason} reached.",
        }
    return {
        "status": "not_achieved",
        "reported_by": "runner",
        "summary": f"Agent stopped without calling finish ({stop_reason}). Last message: "
        f"{last[:500]}",
    }


def _usage(metrics: Any) -> dict[str, int]:
    u = metrics.accumulated_usage
    return {
        "input_tokens": int(u.get("inputTokens", 0)),
        "output_tokens": int(u.get("outputTokens", 0)),
        "total_tokens": int(u.get("totalTokens", 0)),
        "cache_read_input_tokens": int(u.get("cacheReadInputTokens", 0)),
        "cache_write_input_tokens": int(u.get("cacheWriteInputTokens", 0)),
        "model_calls": int(metrics.cycle_count),
        "tool_calls": sum(m.call_count for m in metrics.tool_metrics.values()),
    }
