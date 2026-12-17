"""AgentCore Runtime entrypoint. One code bundle serves both runtimes; ``CAL_ROLE`` selects:

- ``customer``: starts a run in the background (async task, /ping reports HealthyBusy) and
  returns its run_id at once. The client uploads the run's inputs bundle (merged lab.yaml
  and the files it names, ADR 0013) to ``s3://$CAL_BUCKET/runs/<run_id>/inputs/`` first;
  evidence is uploaded to ``s3://$CAL_BUCKET/runs/<run_id>/`` when the run ends. While it
  runs, the (masked) journal is copied to ``runs/<run_id>/progress/`` and new evidence files
  to ``runs/<run_id>/evidence/`` every minute, so operators can follow it
  (``customer-agent-lab tail``, ``fetch``).
- ``judge``: judges ``runs/<run_id>`` and uploads report.json / report.md. Synchronous by
  default (``run`` on the agentcore backend). With ``"async": true`` (scheduled runs,
  ADR 0014) it returns at once and judges in the background; failures go to
  ``runs/<run_id>/judge_error.json``.

Payloads:
  customer: {"run_id": "...", "model"?: "...",
             "approval"?: "<operator's standing approval for require_approval actions>"}
  judge:    {"run_id": "...", "model"?: "...", "async"?: true}
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import traceback
from pathlib import Path
from typing import Any

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp

from customer_agent_lab import categories
from customer_agent_lab.cloud.s3sync import download_dir, upload_dir
from customer_agent_lab.evidence import TRANSCRIPT_FILE, utcnow

log = logging.getLogger("customer_agent_lab.cloud")

# Native libraries shipped in the bundle (scripts/build_runtime_bundle.py), for child
# processes such as Playwright's Node.js driver.
_NATIVE_LIB = Path(__file__).resolve().parents[2] / "native" / "lib"
if _NATIVE_LIB.is_dir():
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(
        p for p in (str(_NATIVE_LIB), os.environ.get("LD_LIBRARY_PATH", "")) if p
    )
app = BedrockAgentCoreApp()

WORK = Path(os.environ.get("CAL_WORK_DIR", "/tmp/cal"))
RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"environment variable {name} is not set")
    return value


def _require(payload: dict[str, Any], key: str, pattern: re.Pattern[str]) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not pattern.match(value):
        raise ValueError(f"invalid or missing '{key}'")
    return value


def _put_json(s3: Any, bucket: str, key: str, data: Any) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(data, indent=2).encode(),
        ContentType="application/json",
    )


PROGRESS_SECONDS = 60


def _upload_new_evidence(
    s3: Any, bucket: str, run_dir: Path, journal: bytes, uploaded: set[str]
) -> list[str]:
    """Upload evidence files the journal refers to that are not in S3 yet (#16).

    The store writes each file before its journal line, and files are never changed
    afterwards, so a path in the journal is complete. Text is masked when written and
    screenshots when captured, so nothing here is less masked than the final upload.
    A failed upload is retried next cycle. Returns the paths uploaded now.
    """
    done = []
    for line in journal.decode("utf-8", errors="replace").splitlines():
        try:
            rel = json.loads(line).get("path")
        except (json.JSONDecodeError, AttributeError):
            continue  # a line still being written
        if not isinstance(rel, str) or not rel.startswith("evidence/") or rel in uploaded:
            continue
        if ".." in Path(rel).parts or not (run_dir / rel).is_file():
            continue
        try:
            s3.upload_file(str(run_dir / rel), bucket, f"runs/{run_dir.name}/{rel}")
        except Exception:
            log.warning("evidence upload failed: %s", rel, exc_info=True)
            continue
        uploaded.add(rel)
        done.append(rel)
    return done


def _progress_once(s3: Any, bucket: str, run_dir: Path, state: dict[str, Any]) -> None:
    """One progress cycle: journal copy, new evidence, heartbeat."""
    journal = run_dir / "journal.jsonl"
    size = journal.stat().st_size if journal.exists() else -1
    if size != state["last_size"] and size >= 0:
        body = journal.read_bytes()
        s3.put_object(Bucket=bucket, Key=f"runs/{run_dir.name}/progress/journal.jsonl", Body=body)
        state["last_size"] = size
        _upload_new_evidence(s3, bucket, run_dir, body, state["uploaded"])
    # The Customer Agent's conversation (ADR 0023), so it survives a lost session. Its
    # final key; the upload at the end overwrites it. The Judge never reads it (D3).
    transcript = run_dir / TRANSCRIPT_FILE
    t_size = transcript.stat().st_size if transcript.exists() else -1
    if t_size != state.get("transcript_size", -1) and t_size >= 0:
        s3.upload_file(str(transcript), bucket, f"runs/{run_dir.name}/{TRANSCRIPT_FILE}")
        state["transcript_size"] = t_size
    _put_json(
        s3,
        bucket,
        f"runs/{run_dir.name}/progress/heartbeat.json",
        {"at": utcnow(), "journal_bytes": size, "evidence_uploaded": len(state["uploaded"])},
    )


def _progress_loop(s3: Any, bucket: str, run_dir: Path, stop: threading.Event) -> None:
    """Copy the (masked) journal and new evidence to S3 periodically, so a long run is
    visible while it is in progress. The final upload at the end still copies everything."""
    state: dict[str, Any] = {"last_size": -1, "uploaded": set()}
    while not stop.wait(PROGRESS_SECONDS):
        try:
            _progress_once(s3, bucket, run_dir, state)
        except Exception:  # progress is best effort; never disturb the run
            log.warning("progress upload failed", exc_info=True)


def _customer_run(
    run_id: str, model: str | None, task_id: int, approval: str | None = None
) -> None:
    from customer_agent_lab import lab
    from customer_agent_lab.runner import RunOptions, run_test
    from customer_agent_lab.tools.journal import DenyAll, StandingApproval

    bucket = _env("CAL_BUCKET")
    s3 = boto3.client("s3")
    work = WORK / run_id
    run_dir = work / "runs" / run_id
    stop = threading.Event()
    threading.Thread(
        target=_progress_loop,
        args=(s3, bucket, run_dir, stop),
        name="progress",
        daemon=True,
    ).start()
    try:
        inputs = run_dir / "inputs"
        download_dir(s3, bucket, f"runs/{run_id}/inputs", inputs)
        if not lab.is_bundle(inputs):
            raise RuntimeError(f"no inputs bundle at runs/{run_id}/inputs/")
        opts = RunOptions(
            test_dir=inputs,
            runs_root=work / "runs",
            model_override=model,
            repeat=1,
            run_id=run_id,
            judge=False,
            backend="agentcore",
            code_interpreter_id=_env("CAL_CODE_INTERPRETER_ID"),
            browser_id=os.environ.get("CAL_BROWSER_ID") or None,
            signin_function=os.environ.get("CAL_SIGNIN_FUNCTION") or None,
            cleanup=False,  # the client invokes the Janitor after judging
            agentcore_region=os.environ.get("AWS_REGION"),
            bedrock_region=os.environ.get("AWS_REGION"),
            callback_handler=None,
            approvals=StandingApproval(approval) if approval else DenyAll(),
        )
        run_test(opts)
    except Exception as e:
        log.exception("run %s failed", run_id)
        _put_json(
            s3,
            bucket,
            f"runs/{run_id}/error.json",
            {
                "run_id": run_id,
                "error": f"{type(e).__name__}: {e}",
                "traceback": traceback.format_exc()[-4000:],
                "at": utcnow(),
            },
        )
    finally:
        stop.set()
        if run_dir.exists():
            upload_dir(s3, run_dir, bucket, f"runs/{run_id}")
        shutil.rmtree(work, ignore_errors=True)
        app.complete_async_task(task_id)


def _start_customer(payload: dict[str, Any]) -> dict[str, Any]:
    run_id = _require(payload, "run_id", RUN_ID_RE)
    model = payload.get("model")
    approval = payload.get("approval")
    if approval is not None and (not isinstance(approval, str) or not 0 < len(approval) <= 1000):
        raise ValueError("invalid 'approval' (1 to 1000 characters)")
    bucket = _env("CAL_BUCKET")
    _put_json(
        boto3.client("s3"),
        bucket,
        f"runs/{run_id}/status.json",
        {"run_id": run_id, "status": "started", "approval": approval, "at": utcnow()},
    )
    task_id = app.add_async_task("customer-run", {"run_id": run_id})
    threading.Thread(
        target=_customer_run,
        args=(run_id, model, task_id, approval),
        name=f"run-{run_id}",
        daemon=True,
    ).start()
    return {"run_id": run_id, "status": "started"}


def _judge(payload: dict[str, Any]) -> dict[str, Any]:
    from customer_agent_lab import config
    from customer_agent_lab.models import bedrock_model
    from customer_agent_lab.runner import judge_and_report

    run_id = _require(payload, "run_id", RUN_ID_RE)
    bucket = _env("CAL_BUCKET")
    s3 = boto3.client("s3")
    work = WORK / f"judge-{run_id}"
    run_dir = work / run_id
    try:
        if download_dir(s3, bucket, f"runs/{run_id}", run_dir) == 0:
            raise RuntimeError(f"run '{run_id}' not found")
        manifest = config.load("manifest", run_dir / "manifest.json")
        model_id = payload.get("model") or manifest["conditions"]["models"]["judge"]
        model = bedrock_model(model_id, region_name=os.environ.get("AWS_REGION"))
        judge_and_report(run_dir, model, model_id)
        for name in ("report.json", "report.md"):
            s3.upload_file(str(run_dir / name), bucket, f"runs/{run_id}/{name}")
        report = json.loads((run_dir / "report.json").read_text())
        return {
            "run_id": run_id,
            "status": "judged",
            "goal_achieved": report["goal_achieved"],
            "findings": categories.product_count(report["findings"]),  # ADR 0024
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _judge_in_background(payload: dict[str, Any], task_id: int) -> None:
    run_id = payload["run_id"]
    try:
        _judge(payload)
    except Exception as e:
        log.exception("judging %s failed", run_id)
        _put_json(
            boto3.client("s3"),
            _env("CAL_BUCKET"),
            f"runs/{run_id}/judge_error.json",
            {"run_id": run_id, "error": f"{type(e).__name__}: {e}", "at": utcnow()},
        )
    finally:
        app.complete_async_task(task_id)


def _start_judge(payload: dict[str, Any]) -> dict[str, Any]:
    run_id = _require(payload, "run_id", RUN_ID_RE)
    task_id = app.add_async_task("judge", {"run_id": run_id})
    threading.Thread(
        target=_judge_in_background,
        args=({**payload, "run_id": run_id}, task_id),
        name=f"judge-{run_id}",
        daemon=True,
    ).start()
    return {"run_id": run_id, "status": "judging"}


@app.entrypoint
def invoke(payload: dict[str, Any]) -> dict[str, Any]:
    role = _env("CAL_ROLE")
    try:
        if role == "customer":
            return _start_customer(payload)
        if role == "judge":
            return _start_judge(payload) if payload.get("async") is True else _judge(payload)
        return {"status": "error", "error": f"unknown CAL_ROLE {role}"}
    except ValueError as e:
        return {"status": "error", "error": str(e)}


def main() -> None:
    app.run()


if __name__ == "__main__":
    main()
