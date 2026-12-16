"""Client side of a cloud run (M3): upload a test's inputs, invoke the runtimes, fetch results.

Orchestration lives here for now; scheduled runs (M5) will move it into the platform.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from customer_agent_lab.cloud.s3sync import download_dir, upload_dir
from customer_agent_lab.evidence import new_run_id
from customer_agent_lab.lambdas import endpoints

STACK_NAME = "CustomerAgentLabPlatform"


class CloudError(RuntimeError):
    pass


@dataclass(frozen=True)
class Platform:
    bucket: str
    customer_runtime_arn: str
    judge_runtime_arn: str
    janitor_function: str | None = None
    # Scheduled runs (ADR 0014); None on platforms deployed before it.
    state_machine_arn: str | None = None
    schedule_group: str | None = None
    scheduler_role: str | None = None


def load_platform(session: boto3.Session, stack_name: str = STACK_NAME) -> Platform:
    try:
        stack = session.client("cloudformation").describe_stacks(StackName=stack_name)["Stacks"][0]
    except ClientError as e:
        raise CloudError(f"platform stack {stack_name} not found: {e}") from e
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    try:
        return Platform(
            outputs["BucketName"],
            outputs["CustomerRuntimeArn"],
            outputs["JudgeRuntimeArn"],
            outputs.get("JanitorFunctionName"),
            outputs.get("ScheduledRunStateMachineArn"),
            outputs.get("ScheduleGroupName"),
            outputs.get("SchedulerRoleArn"),
        )
    except KeyError as e:
        raise CloudError(f"platform stack is missing output {e}") from e


def upload_inputs(session: boto3.Session, platform: Platform, bundle_dir: Path, run_id: str) -> int:
    """Upload a test's inputs bundle to s3://bucket/runs/<run_id>/inputs/ (ADR 0013)."""
    return upload_dir(session.client("s3"), bundle_dir, platform.bucket, f"runs/{run_id}/inputs")


def _invoke(session: boto3.Session, arn: str, payload: dict[str, Any], run_id: str) -> dict:
    # Judging is synchronous and takes minutes; the default 60 s read timeout is too short.
    client = session.client(
        "bedrock-agentcore",
        config=Config(read_timeout=900, connect_timeout=30, retries={"max_attempts": 1}),
    )
    resp = client.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=f"cal-{run_id}-{uuid.uuid4().hex[:12]}",  # >= 33 characters
        payload=json.dumps(payload).encode(),
        contentType="application/json",
        accept="application/json",
    )
    body = resp["response"].read()
    data = json.loads(body) if body else {}
    if isinstance(data, dict) and data.get("status") == "error":
        raise CloudError(f"runtime error: {data.get('error')}")
    return data


def _get_json(s3: Any, bucket: str, key: str) -> dict | None:
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def cloud_run(
    session: boto3.Session,
    platform: Platform,
    bundle_dir: Path,
    model: str | None,
    timeout_minutes: int,
    runs_root: Path,
    judge: bool = True,
    log: Callable[[str], None] = print,
    poll_seconds: int = 15,
    cleanup: bool = True,
    janitor_target: dict[str, Any] | None = None,
    mask_accounts: bool = True,
    approval: str | None = None,
) -> Path:
    """Run a bundled test in the cloud, judge it, and download the run directory locally."""
    run_id = new_run_id()
    n = upload_inputs(session, platform, bundle_dir, run_id)
    log(f"uploaded {n} input file(s) to s3://{platform.bucket}/runs/{run_id}/inputs/")
    payload: dict[str, Any] = {"run_id": run_id}
    if model:
        payload["model"] = model
    if approval:
        payload["approval"] = approval
    started = _invoke(session, platform.customer_runtime_arn, payload, run_id)
    log(f"started run {started.get('run_id', run_id)}")

    s3 = session.client("s3")
    deadline = time.monotonic() + timeout_minutes * 60
    while True:
        if _get_json(s3, platform.bucket, f"runs/{run_id}/manifest.json") is not None:
            break
        error = _get_json(s3, platform.bucket, f"runs/{run_id}/error.json")
        if error is not None:
            raise CloudError(f"run {run_id} failed: {error.get('error')}")
        if time.monotonic() > deadline:
            raise CloudError(f"run {run_id} did not finish within {timeout_minutes} minutes")
        time.sleep(poll_seconds)
    log(f"evidence ready: s3://{platform.bucket}/runs/{run_id}/")

    if judge:
        verdict = _invoke(
            session,
            platform.judge_runtime_arn,
            {"run_id": run_id, **({"model": model} if model else {})},
            run_id,
        )
        log(
            f"judged: goal_achieved={verdict.get('goal_achieved')} "
            f"findings={verdict.get('findings')}"
        )
    local = fetch_run(session, platform, run_id, runs_root, log=log)
    if cleanup:
        event = {"run_id": run_id, **(janitor_target or {})}
        result = invoke_janitor(session, platform, event)
        result = endpoints.redact(result, event.get("endpoint_overrides"))
        if mask_accounts:
            result = mask_janitor(result)
        (local / "janitor.json").write_text(json.dumps(result, indent=2, default=str))
        from customer_agent_lab.report import refresh_report

        refresh_report(local)
        log(f"cleanup: {summarize_janitor(result)}")
    return local


def invoke_janitor(session: boto3.Session, platform: Platform, event: dict[str, Any]) -> dict:
    """Invoke the platform's Janitor Lambda ({"run_id"} or {"sweep": true}, opt. dry_run)."""
    if not platform.janitor_function:
        raise CloudError("the platform stack has no Janitor (redeploy with M4)")
    resp = session.client("lambda").invoke(
        FunctionName=platform.janitor_function, Payload=json.dumps(event).encode()
    )
    data = json.loads(resp["Payload"].read() or b"{}")
    if resp.get("FunctionError"):
        raise CloudError(f"janitor failed: {data.get('errorMessage', data)}")
    return data


def janitor_target(product: dict[str, Any]) -> dict[str, Any]:
    """Janitor event fields for a test's target: its region, cross-account its account, its
    endpoint overrides (#26), and whether it uses service models (#28)."""
    target: dict[str, Any] = {"region": product["target"]["regions"][0]}
    role_arn = product["target"].get("account_role_arn") or ""
    if role_arn.startswith("arn:") and "<" not in role_arn:
        target["account_id"] = role_arn.split(":")[4]
    if overrides := product["target"].get("endpoint_overrides"):
        target["endpoint_overrides"] = overrides
    if product["target"].get("service_models"):
        target["service_models"] = True  # the Janitor loads them from the run's inputs (#28)
    return target


_ARN_ACCOUNT = re.compile(r"(arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:)\d{12}(:)")


def mask_janitor(result: dict[str, Any]) -> dict[str, Any]:
    """Janitor results carry resource ARNs; mask the account IDs in them before saving."""
    return json.loads(_ARN_ACCOUNT.sub(r"\1<account-id>\2", json.dumps(result, default=str)))


def summarize_janitor(result: dict[str, Any]) -> str:
    if "error" in result or isinstance(result.get("skipped"), str):
        return str(result.get("error") or result.get("skipped"))
    done = [f"{r['type']} {r['name']} ({r['status']})" for r in result.get("resources", [])]
    left = [f"{s['type']} {s['name']} ({s['reason']})" for s in result.get("skipped", [])]
    parts = [f"{len(done)} resource(s): " + (", ".join(done) or "none")]
    if left:
        parts.append(f"not deleted: {', '.join(left)}")
    if kept := result.get("kept"):
        parts.append(f"kept as evidence: {len(kept)}")
    if leftovers := result.get("leftovers"):
        parts.append(
            f"{len(leftovers)} leftover(s), check by hand: "
            + ", ".join(f"{x['type']} {x['name']}" for x in leftovers)
        )
    return "; ".join(parts)


def tail_run(
    session: boto3.Session,
    platform: Platform,
    run_id: str,
    follow: bool = True,
    out: Callable[[str], None] = print,
    poll_seconds: int = 30,
) -> None:
    """Print a running cloud run's journal as it grows (masked; updated every minute)."""
    s3 = session.client("s3")
    seen = 0
    while True:
        try:
            body = s3.get_object(
                Bucket=platform.bucket, Key=f"runs/{run_id}/progress/journal.jsonl"
            )["Body"].read()
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("NoSuchKey", "404"):
                raise
            body = b""
        lines = body.decode().splitlines()
        for line in lines[seen:]:
            item = json.loads(line)
            at = item.get("recorded_at", "")[11:19]
            seq, kind = item.get("seq", "?"), item.get("kind", "")
            out(f"{at} #{seq:>4} {kind:<10} {item.get('summary', '')}")
            if (path := item.get("path")) and path.endswith(".png"):
                out(f"{'':>15} s3://{platform.bucket}/runs/{run_id}/{path}")
        seen = max(seen, len(lines))
        if _get_json(s3, platform.bucket, f"runs/{run_id}/manifest.json") is not None:
            out("-- run finished (manifest.json written)")
            return
        if (err := _get_json(s3, platform.bucket, f"runs/{run_id}/error.json")) is not None:
            out(f"-- run failed: {err.get('error')}")
            return
        if not follow:
            return
        time.sleep(poll_seconds)


def fetch_run(
    session: boto3.Session,
    platform: Platform,
    run_id: str,
    runs_root: Path,
    log: Callable[[str], None] = print,
) -> Path:
    local = runs_root / run_id
    count = download_dir(session.client("s3"), platform.bucket, f"runs/{run_id}", local)
    if count == 0:
        raise CloudError(f"no objects found for run {run_id}")
    if not (local / "manifest.json").exists():
        log(f"run {run_id} has no manifest yet (in progress?): downloaded what is uploaded so far")
    return local
