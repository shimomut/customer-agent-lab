"""Run a charter against a product locally and produce an evidence manifest per run.

Flow (HANDOFF.md §4, local variant): load product/charter/guide and record versions →
resolve customer credentials for the test account → Customer Agent explores → build
the manifest. Judging (M2) and cleanup (Janitor, M4) come later.
"""

from __future__ import annotations

import hashlib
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


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_placeholder(value: str) -> bool:
    return value.startswith("<") and value.endswith(">")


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

    target = boto3.Session(profile_name=opts.target_profile, region_name=region)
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
    return run_dirs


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
    identity: TargetIdentity,
    target: boto3.Session,
    bedrock: Callable[[str], Any],
    versions: dict[str, Any],
    repeat_index: int,
) -> Path:
    run_id = new_run_id()
    masker = Masker({identity.account: "<account-id>"})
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
    browser = PlaywrightBrowser(
        allowed,
        mask_pairs=masker.pairs,
        headless=opts.headless,
        video_dir=store.run_dir / "evidence" / "video" if opts.record_video else None,
    )
    outcome: dict[str, Any]
    usage: dict[str, int] = {}
    guide = Guide(allowed, opts.product_dir, http, store)
    try:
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

        runner = LocalSubprocessRunner(store.workspace_dir, _frozen_env(target), region)
        forbidden = charter.get("constraints", {}).get("forbidden_actions", [])
        tools = [
            *make_guide_tools(guide),
            make_api_tool(runner, store),
            make_file_tool(store),
            make_browser_tool(browser, store, bedrock(models["browser_operator"]), forbidden),
            *make_journal_tools(store, state, opts.approvals),
        ]
        agent = build_customer_agent(
            bedrock(models["customer_agent"]),
            tools,
            product,
            charter,
            run_id,
            hooks=[time_limit],
            callback_handler=opts.callback_handler,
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
        browser.close()
        http.close()

    manifest = {
        "run_id": run_id,
        **versions,
        "guide": guide.loaded_sources,
        "conditions": {
            "models": models,
            "region": region,
            "stage": product["target"].get("stage", "prod"),
            "backend": "local",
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
