"""Fault injection by the harness (ADR 0011).

A test defines named faults (a script plus a description only the Judge sees) and when
they happen: after a number of minutes, or when the Customer Agent triggers one by name.
In the run's inputs bundle the scripts are under ``faults/`` (ADR 0013). The harness
runs the script with the test account's customer credentials and records each injection
as ``fault`` evidence. The agent never sees the script, its description, or its output.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from strands import tool

from customer_agent_lab.evidence import EvidenceStore

FAULTS_DIR = "faults"
DEFAULT_TIMEOUT_MINUTES = 10
MAX_OUTPUT = 20_000


class FaultError(ValueError):
    pass


def charter_faults(charter: dict[str, Any]) -> list[dict[str, Any]]:
    return list(charter.get("faults", []))


def check(product_dir: Path, product: dict[str, Any], charter: dict[str, Any]) -> None:
    """The faults a test uses must be defined, with a script inside the bundle's faults/."""
    defined = product.get("faults", {})
    seen = set()
    for use in charter_faults(charter):
        name = use["name"]
        if name in seen:
            raise FaultError(f"fault {name} is listed twice")
        seen.add(name)
        if name not in defined:
            raise FaultError(f"fault not defined: {name}")
        script_path(product_dir, defined[name])


def script_path(product_dir: Path, spec: dict[str, Any]) -> Path:
    root = (product_dir / FAULTS_DIR).resolve()
    path = (product_dir / spec["script"]).resolve()
    if root not in path.parents:
        raise FaultError(f"fault script must be inside {FAULTS_DIR}/: {spec['script']}")
    if not path.is_file():
        raise FaultError(f"fault script not found: {spec['script']}")
    if path.suffix not in (".py", ".sh"):
        raise FaultError(f"fault script must be .py or .sh: {spec['script']}")
    return path


def _command(path: Path) -> list[str]:
    return [sys.executable, str(path)] if path.suffix == ".py" else ["bash", str(path)]


def _cut(text: str) -> str:
    return (
        text
        if len(text) <= MAX_OUTPUT
        else text[: MAX_OUTPUT // 2] + "\n...\n" + text[-MAX_OUTPUT // 2 :]
    )


class FaultController:
    """Schedules and runs one run's faults. Thread-safe; each fault runs at most once."""

    def __init__(
        self,
        product_dir: Path,
        product: dict[str, Any],
        charter: dict[str, Any],
        store: EvidenceStore,
        credentials: Callable[[], dict[str, str]] | None,
        context: dict[str, str],
        approvals: Any,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.product_dir = product_dir
        self.specs = product.get("faults", {})
        self.uses = {u["name"]: u for u in charter_faults(charter)}
        self.store = store
        self.credentials = credentials
        self.context = context
        self.approvals = approvals
        self.runner = runner
        self._lock = threading.Lock()
        self._fired: set[str] = set()
        self._timers: list[threading.Timer] = []
        self._threads: list[threading.Thread] = []

    @property
    def agent_triggerable(self) -> list[str]:
        return sorted(n for n, u in self.uses.items() if u.get("agent_can_trigger"))

    def start(self) -> None:
        """Start the timers for timed faults (call when the agent's session starts)."""
        for name, use in self.uses.items():
            if (minutes := use.get("after_minutes")) is not None:
                timer = threading.Timer(minutes * 60, self._fire_async, args=(name, "timer"))
                timer.daemon = True
                timer.start()
                self._timers.append(timer)

    def stop(self, wait_seconds: float = 60) -> None:
        """Cancel pending timers and give running injections a moment to finish."""
        for timer in self._timers:
            timer.cancel()
        deadline = time.monotonic() + wait_seconds
        for thread in list(self._threads):
            thread.join(max(0.0, deadline - time.monotonic()))

    def _fire_async(self, name: str, trigger: str) -> None:
        thread = threading.Thread(target=self.fire, args=(name, trigger), daemon=True)
        self._threads.append(thread)
        thread.start()

    def fire(self, name: str, trigger: str, reason: str = "") -> str:
        """Run a fault once. Returns accepted, already_triggered, denied, or failed."""
        with self._lock:
            if name in self._fired:
                return "already_triggered"
            self._fired.add(name)
        spec = self.specs[name]
        base = {"fault": name, "trigger": trigger, "description": spec.get("description", "")}
        if reason:
            base["agent_reason"] = reason
        if spec.get("high_impact"):
            approved, detail = self.approvals.request(
                f"inject fault '{name}' ({trigger})", spec.get("description", "")
            )
            if not approved:
                self.store.record(
                    "fault",
                    f"fault {name}: denied",
                    data={**base, "status": "denied"},
                    json_data={**base, "status": "denied", "detail": detail},
                )
                return "denied"
        status = self._run(name, spec, base)
        return "accepted" if status == "injected" else "failed"

    def _run(self, name: str, spec: dict[str, Any], base: dict[str, Any]) -> str:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **self.context, "CAL_FAULT": name}
        if self.credentials is not None:
            env.update(self.credentials())
        timeout = int(spec.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES)) * 60
        started = time.monotonic()
        try:
            path = script_path(self.product_dir, spec)
            proc = self.runner(
                _command(path),
                cwd=self.product_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
            status = "injected" if exit_code == 0 else "failed"
        except subprocess.TimeoutExpired as e:
            exit_code, stdout, stderr = None, str(e.stdout or ""), "timed out"
            status = "failed"
        except (OSError, FaultError) as e:
            exit_code, stdout, stderr, status = None, "", f"{type(e).__name__}: {e}", "failed"
        result = {
            **base,
            "status": status,
            "exit_code": exit_code,
            "duration_seconds": round(time.monotonic() - started, 1),
            "stdout": _cut(stdout),
            "stderr": _cut(stderr),
        }
        self.store.record(
            "fault",
            f"fault {name}: {status} ({base['trigger']})",
            json_data=result,
            data={**base, "status": status, "exit_code": exit_code},
        )
        return status

    def make_tool(self) -> Any:
        """trigger_fault for the Customer Agent: names only, no details back."""
        names = self.agent_triggerable

        def trigger_fault(name: str, reason: str) -> dict[str, Any]:
            if name not in names:
                return {"status": "unknown", "available": names}
            return {"status": self.fire(name, "agent", reason)}

        trigger_fault.__doc__ = f"""Trigger one of the test conditions your charter allows:
        {", ".join(f"`{n}`" for n in names)}. The condition is created for you; observe the
        product to see its effect. Each can be triggered once.

        Args:
            name: The condition to trigger.
            reason: One sentence on why you trigger it now.
        """
        return tool(trigger_fault)


def context_env(
    run_id: str, region: str, tags: dict[str, str], environment: list[dict[str, Any]]
) -> dict[str, str]:
    """Environment variables every fault script gets (besides credentials)."""
    from customer_agent_lab.fixtures import short_id

    return {
        "CAL_RUN_ID": run_id,
        "CAL_RUN_ID_SHORT": short_id(run_id),
        "CAL_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "AWS_REGION": region,
        "CAL_TAGS": json.dumps(tags),
        "CAL_FIXTURES": json.dumps(environment, default=str),
    }
