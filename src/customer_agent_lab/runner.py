"""Run a charter against a product locally and produce an evidence manifest per run.

Flow (HANDOFF.md §4, local variant): load product/charter/guide and record versions →
resolve customer credentials for the test account → Customer Agent explores → build
the manifest → judge (M2) → clean up what the run created (Janitor, M4).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
import httpx

from customer_agent_lab import config
from customer_agent_lab.agents.customer_agent.agent import TimeLimit, build_customer_agent
from customer_agent_lab.agents.customer_agent.prompt import build_task
from customer_agent_lab.evidence import EvidenceStore, Masker, new_run_id, utcnow
from customer_agent_lab.tools.api_exec import LocalSubprocessRunner, make_api_tool, make_file_tool
from customer_agent_lab.tools.browser import PlaywrightBrowser, make_browser_tool
from customer_agent_lab.tools.console import (
    CredentialsSigninProvider,
    LambdaSigninProvider,
    make_console_tool,
)
from customer_agent_lab.tools.guide import USER_AGENT, Guide, GuideError, make_guide_tools
from customer_agent_lab.tools.journal import (
    ApprovalProvider,
    DenyAll,
    SessionState,
    make_journal_tools,
)


class RunError(RuntimeError):
    pass


@dataclass
class TargetIdentity:
    account: str
    arn: str


@dataclass
class RunOptions:
    product_dir: Path
    charter_id: str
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


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_placeholder(value: str) -> bool:
    """True for sample values such as ``<model-id>`` or ``arn:aws:iam::<account-id>:role/x``."""
    return re.search(r"<[^<>]+>", value) is not None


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


def resolve_models(product: dict[str, Any], override: str | None) -> dict[str, str]:
    models = dict(product["model"])
    models.setdefault("browser_operator", models["customer_agent"])
    if override:
        models = {k: override for k in models}
    bad = [k for k, v in models.items() if _is_placeholder(v)]
    if bad:
        raise RunError(
            f"model IDs for {', '.join(bad)} are placeholders; set them in product.yaml "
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


def run_charter(opts: RunOptions) -> list[Path]:
    """Run the charter ``repeat`` times. Returns the run directories."""
    from strands.models import BedrockModel

    product_path = opts.product_dir / "product.yaml"
    charter_path = opts.product_dir / "charters" / f"{opts.charter_id}.yaml"
    product = config.load_product(product_path)
    charter = config.load_charter(charter_path)
    models = resolve_models(product, opts.model_override)
    region = product["target"]["regions"][0]

    if opts.backend not in ("local", "agentcore"):
        raise RunError(f"unknown backend: {opts.backend}")
    if opts.run_id and (opts.repeat or charter.get("repeat", 1)) != 1:
        raise RunError("a fixed run_id requires repeat=1")
    target: boto3.Session | None = None
    identity: TargetIdentity | None = None
    role_arn = target_role_arn(product)
    if opts.backend == "agentcore" and role_arn:
        raise RunError(
            "target.account_role_arn is not supported on the agentcore backend yet; "
            "omit it to use the platform's customer role (ADR 0006)"
        )
    if opts.backend == "local":
        target = boto3.Session(profile_name=opts.target_profile, region_name=region)
        if role_arn:
            target = assume_target_role(target, role_arn, region)
        ident = target.client("sts").get_caller_identity()
        identity = TargetIdentity(ident["Account"], ident["Arn"])
        if not opts.confirm_target(identity):
            raise RunError("aborted by operator")

    platform = boto3.Session(profile_name=opts.platform_profile, region_name=opts.bedrock_region)

    def bedrock(model_id: str) -> BedrockModel:
        return BedrockModel(model_id=model_id, boto_session=platform)

    versions = {
        "product": {"id": product["id"], "sha256": _sha256_file(product_path)},
        "charter": {"id": charter["id"], "sha256": _sha256_file(charter_path)},
    }
    repeat = opts.repeat or charter.get("repeat", 1)
    run_dirs = []
    repo_root = opts.product_dir.resolve().parents[1]
    for i in range(1, repeat + 1):
        run_dir = _run_once(
            opts,
            product,
            charter,
            charter_path,
            models,
            region,
            identity,
            target,
            bedrock,
            versions,
            i,
        )
        run_dirs.append(run_dir)
        if opts.judge:
            try:
                judge_and_report(run_dir, bedrock(models["judge"]), models["judge"], repo_root)
            except Exception as e:  # keep the run's evidence even if judging fails
                opts.on_judge_error(run_dir, e)
        if opts.cleanup and opts.backend == "local" and target is not None:
            cleanup_run(target, product, run_dir)
    return run_dirs


def assume_target_role(session: boto3.Session, role_arn: str, region: str) -> boto3.Session:
    """Session for ``target.account_role_arn``, assumed from the operator's profile."""
    creds = session.client("sts").assume_role(
        RoleArn=role_arn, RoleSessionName="customer-agent-lab", DurationSeconds=3600
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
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
            result = janitor.run(session, prefix, run_id=run_dir.name, dry_run=dry_run)
        except Exception as e:  # report; never fail the run over cleanup
            result = {"error": f"{type(e).__name__}: {e}"}
    (run_dir / "janitor.json").write_text(json.dumps(result, indent=2, default=str))
    return result


def judge_and_report(run_dir: Path, model: Any, model_id: str, repo_root: Path) -> Path:
    """Judge a finished run and render report.md. Returns the report path."""
    from customer_agent_lab.agents.judge.judge import judge_run
    from customer_agent_lab.report import write_report

    judge_run(run_dir, model, model_id, repo_root)
    return write_report(run_dir)


def _run_once(
    opts: RunOptions,
    product: dict[str, Any],
    charter: dict[str, Any],
    charter_path: Path,
    models: dict[str, str],
    region: str,
    identity: TargetIdentity | None,
    target: boto3.Session | None,
    bedrock: Callable[[str], Any],
    versions: dict[str, Any],
    repeat_index: int,
) -> Path:
    run_id = opts.run_id or new_run_id()
    masker = Masker()
    store = EvidenceStore(opts.runs_root, run_id, masker)
    # Exact charter bytes this run used, so the Judge reads the same version (sha256 matches).
    snapshot = store.run_dir / "inputs" / "charter.yaml"
    snapshot.parent.mkdir(exist_ok=True)
    snapshot.write_bytes(charter_path.read_bytes())
    started_at, t0 = utcnow(), time.monotonic()
    state = SessionState()
    time_limit = TimeLimit(product["budget"]["max_minutes_per_run"] * 60)
    allowed = product["allowed_domains"]

    http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30)
    outcome: dict[str, Any]
    usage: dict[str, int] = {}
    guide = Guide(allowed, opts.product_dir, http, store)
    backend: Backend | None = None
    try:
        backend = _make_backend(opts, store, region, allowed, target)
        if identity is None:
            identity = _identity_via(backend.command_runner)
        masker.add_account(identity.account)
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
            make_api_tool(backend.command_runner, store),
            make_file_tool(store, backend.file_writer),
            make_browser_tool(backend.browser, store, operator, forbidden),
            *make_journal_tools(store, state, opts.approvals),
        ]
        if backend.signin is not None:
            tools.append(make_console_tool(backend.signin, backend.browser, store, run_id, region))
        agent = build_customer_agent(
            bedrock(models["customer_agent"]),
            tools,
            product,
            charter,
            run_id,
            hooks=[time_limit],
            callback_handler=opts.callback_handler,
            console=backend.signin is not None,
        )
        limits: dict[str, int] = {"turns": opts.max_turns}
        if token_cap := product["budget"].get("max_total_tokens_per_run"):
            limits["total_tokens"] = token_cap
        try:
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
            store.write_json("agent_transcript.json", agent.messages)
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
            "repeat_index": repeat_index,
        },
        "started_at": started_at,
        "ended_at": utcnow(),
        "elapsed_seconds": round(time.monotonic() - t0, 1),
        "outcome": {**outcome, "summary": masker.mask(outcome.get("summary", ""))},
        "usage": usage,
        "items": store.items_as_dicts(),
    }
    config.validate("manifest", manifest, source=f"{run_id}/manifest.json")
    store.write_json("manifest.json", manifest)
    return store.run_dir


def _make_backend(
    opts: RunOptions,
    store: EvidenceStore,
    region: str,
    allowed: list[str],
    target: boto3.Session | None,
) -> Backend:
    masker = store.masker
    if opts.backend == "local":
        assert target is not None
        browser = PlaywrightBrowser(
            allowed,
            mask_pairs=masker.pairs,
            headless=opts.headless,
            video_dir=store.run_dir / "evidence" / "video" if opts.record_video else None,
        )
        env = _frozen_env(target)
        runner = LocalSubprocessRunner(store.workspace_dir, env, region)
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
    runner = CodeInterpreterRunner(opts.code_interpreter_id, ac_region, region)
    browser = AgentCoreBrowser(
        allowed,
        ac_region,
        identifier=opts.browser_id or DEFAULT_BROWSER_ID,
        mask_pairs=masker.pairs,
    )
    signin = None
    if opts.console_signin and opts.signin_function:
        signin = LambdaSigninProvider(opts.signin_function, ac_region)
    closers = [browser.close, runner.close]
    return Backend("agentcore", runner, browser, runner.write_file, closers, signin)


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
        "model_calls": int(metrics.cycle_count),
        "tool_calls": sum(m.call_count for m in metrics.tool_metrics.values()),
    }
