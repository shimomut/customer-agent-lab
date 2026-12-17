"""Orchestrator for scheduled cloud runs (ADR 0014).

The ``ScheduledRun`` state machine calls this function once per step with
``{"action": ..., "state": {...}}`` and gets the updated state back. The steps are those
of ``customer-agent-lab run`` on the agentcore backend:

- ``start``: check the limits, copy ``schedules/<name>/inputs/`` to a new run's
  ``runs/<run_id>/inputs/``, and start the Customer runtime (asynchronous).
- ``poll_run``: has the run written ``manifest.json`` or ``error.json``?
- ``judge``: start the Judge runtime in asynchronous mode.
- ``poll_judge``: has it written ``report.json`` or ``judge_error.json``?
- ``cleanup``: invoke the Janitor for the run's target.
- ``record``: write ``schedules/<name>/runs/<run_id>.json`` for ``schedule show``.

Standard library and boto3 only (ADR 0006).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
import uuid
from datetime import UTC, datetime
from typing import Any

SCHEDULE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
MAX_CONCURRENT_RUNS = 2
JUDGE_TIMEOUT_SECONDS = 3600


class ScheduleError(ValueError):
    pass


def new_run_id(now: datetime | None = None) -> str:
    """Same format as ``customer_agent_lab.evidence.new_run_id``."""
    now = now or datetime.now(UTC)
    return f"{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


# Findings about the run, not the product (ADR 0024); agent-failure is the legacy name.
RUN_CATEGORIES = frozenset({"test-setup", "agent", "harness", "agent-failure"})


def _product_findings(findings: list[dict[str, Any]]) -> int:
    return sum(1 for f in findings if f.get("category") not in RUN_CATEGORIES)


def _now() -> float:
    return time.time()


def _get_json(s3: Any, bucket: str, key: str) -> dict[str, Any] | None:
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except s3.exceptions.NoSuchKey:
        return None


def _put_json(s3: Any, bucket: str, key: str, data: Any) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(data, indent=2, default=str).encode(),
        ContentType="application/json",
    )


def _invoke_runtime(agentcore: Any, arn: str, payload: dict[str, Any], run_id: str) -> dict:
    resp = agentcore.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=f"cal-{run_id}-{uuid.uuid4().hex[:12]}",  # >= 33 characters
        payload=json.dumps(payload).encode(),
        contentType="application/json",
        accept="application/json",
    )
    body = resp["response"].read()
    data = json.loads(body) if body else {}
    if isinstance(data, dict) and data.get("status") == "error":
        raise ScheduleError(f"runtime error: {data.get('error')}")
    return data


class Orchestrator:
    def __init__(self, s3: Any, agentcore: Any, lambda_: Any, sfn: Any, env: dict[str, str]):
        self.s3, self.agentcore, self.lambda_, self.sfn = s3, agentcore, lambda_, sfn
        self.bucket = env["CAL_BUCKET"]
        self.customer_arn = env["CAL_CUSTOMER_RUNTIME_ARN"]
        self.judge_arn = env["CAL_JUDGE_RUNTIME_ARN"]
        self.janitor = env.get("CAL_JANITOR_FUNCTION", "")

    # -- steps ------------------------------------------------------------------------

    def start(self, state: dict[str, Any]) -> dict[str, Any]:
        name = str(state.get("schedule", ""))
        if not SCHEDULE_RE.match(name):
            raise ScheduleError("invalid schedule name")
        meta = _get_json(self.s3, self.bucket, f"schedules/{name}/schedule.json")
        if meta is None:
            raise ScheduleError(f"schedule {name} has no schedule.json")
        state = {**state, "meta": meta}
        running = self._running_executions(state)
        if running > MAX_CONCURRENT_RUNS:  # this execution counts itself
            return {**state, "status": "skipped", "reason": f"{running - 1} runs in progress"}
        run_id = new_run_id()
        copied = self._copy_inputs(name, run_id)
        if not copied:
            raise ScheduleError(f"schedule {name} has no inputs")
        payload: dict[str, Any] = {"run_id": run_id}
        if meta.get("model"):
            payload["model"] = meta["model"]
        if meta.get("approval"):
            payload["approval"] = meta["approval"]
        _invoke_runtime(self.agentcore, self.customer_arn, payload, run_id)
        timeout = int(meta.get("timeout_minutes", 60)) * 60
        return {
            **state,
            "run_id": run_id,
            "status": "running",
            "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "deadline": _now() + timeout,
        }

    def poll_run(self, state: dict[str, Any]) -> dict[str, Any]:
        prefix = f"runs/{state['run_id']}/"
        if _get_json(self.s3, self.bucket, prefix + "manifest.json") is not None:
            return {**state, "status": "ran"}
        error = _get_json(self.s3, self.bucket, prefix + "error.json")
        if error is not None:
            return {**state, "status": "failed", "error": str(error.get("error"))[:500]}
        if _now() > state["deadline"]:
            return {**state, "status": "failed", "error": "the run did not finish in time"}
        return state

    def judge(self, state: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {"run_id": state["run_id"], "async": True}
        if state["meta"].get("model"):
            payload["model"] = state["meta"]["model"]
        _invoke_runtime(self.agentcore, self.judge_arn, payload, state["run_id"])
        return {**state, "status": "judging", "deadline": _now() + JUDGE_TIMEOUT_SECONDS}

    def poll_judge(self, state: dict[str, Any]) -> dict[str, Any]:
        prefix = f"runs/{state['run_id']}/"
        report = _get_json(self.s3, self.bucket, prefix + "report.json")
        if report is not None:
            return {
                **state,
                "status": "judged",
                "goal_achieved": report.get("goal_achieved"),
                "findings": _product_findings(report.get("findings", [])),
            }
        error = _get_json(self.s3, self.bucket, prefix + "judge_error.json")
        if error is not None:
            return {**state, "status": "judge_failed", "error": str(error.get("error"))[:500]}
        if _now() > state["deadline"]:
            return {**state, "status": "judge_failed", "error": "judging did not finish in time"}
        return state

    def cleanup(self, state: dict[str, Any]) -> dict[str, Any]:
        if not state.get("run_id") or not self.janitor:
            return state
        event = {"run_id": state["run_id"], **(state.get("meta", {}).get("janitor_target") or {})}
        try:
            resp = self.lambda_.invoke(
                FunctionName=self.janitor, Payload=json.dumps(event).encode()
            )
            result = json.loads(resp["Payload"].read() or b"{}")
            if resp.get("FunctionError"):
                summary = f"janitor failed: {result.get('errorMessage', result)}"
            else:
                done = len(result.get("resources", []))
                left = len(result.get("leftovers", []))
                summary = f"{done} resource(s) deleted, {left} leftover(s)"
        except Exception as e:  # record it; the TTL sweep is the backstop
            summary = f"janitor failed: {type(e).__name__}: {e}"
        return {**state, "cleanup": summary[:500]}

    def record(self, state: dict[str, Any]) -> dict[str, Any]:
        if "error" in state and isinstance(state["error"], dict):  # a caught step failure
            cause = state["error"].get("Cause") or state["error"].get("Error")
            state = {**state, "status": "failed", "error": str(cause)[:500]}
        if not state.get("run_id"):
            return state
        entry = {
            k: state.get(k)
            for k in (
                "run_id",
                "status",
                "reason",
                "started_at",
                "goal_achieved",
                "findings",
                "error",
                "cleanup",
            )
            if state.get(k) is not None
        }
        entry["ended_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        _put_json(
            self.s3,
            self.bucket,
            f"schedules/{state['schedule']}/runs/{state['run_id']}.json",
            entry,
        )
        return state

    # -- helpers ----------------------------------------------------------------------

    def _running_executions(self, state: dict[str, Any]) -> int:
        arn = state.get("state_machine_arn")
        if not arn:
            return 0
        count = 0
        for page in self.sfn.get_paginator("list_executions").paginate(
            stateMachineArn=arn, statusFilter="RUNNING"
        ):
            count += len(page.get("executions", []))
        return count

    def _copy_inputs(self, name: str, run_id: str) -> int:
        src = f"schedules/{name}/inputs/"
        n = 0
        for page in self.s3.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=src
        ):
            for obj in page.get("Contents", []):
                rel = obj["Key"][len(src) :]
                if not rel or ".." in rel.split("/"):
                    continue
                self.s3.copy_object(
                    Bucket=self.bucket,
                    Key=f"runs/{run_id}/inputs/{rel}",
                    CopySource={"Bucket": self.bucket, "Key": obj["Key"]},
                )
                n += 1
        return n


ACTIONS = ("start", "poll_run", "judge", "poll_judge", "cleanup", "record")


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    action = event.get("action")
    if action not in ACTIONS:
        raise ScheduleError(f"unknown action {action!r}")
    orchestrator = Orchestrator(
        boto3.client("s3"),
        boto3.client("bedrock-agentcore"),
        boto3.client("lambda"),
        boto3.client("stepfunctions"),
        dict(os.environ),
    )
    return getattr(orchestrator, action)(dict(event.get("state") or {}))
