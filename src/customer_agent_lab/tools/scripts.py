"""Script tool (ADR 0007): the Customer Agent writes and runs its own bash/python scripts,
as customers do (polling loops, aggregating output). AgentCore backend only: scripts run
in the Code Interpreter microVM, never on the operator's machine.

Arbitrary code cannot be policy-checked like single commands. Containment is the sandbox,
the dedicated test account, and short-lived credentials. Every script is recorded in full
as evidence, and its output is masked like any command output.

On AgentCore one call is limited by the Code Interpreter client's read timeout
(:func:`~customer_agent_lab.tools.api_exec.command_limit`). A longer ``timeout_minutes``
is clamped to that limit, the result says so, and the agent splits longer polling into
several calls (#58, ADR 0022). A call whose backend call fails is still recorded.
"""

from __future__ import annotations

import itertools
from typing import Any, Literal, Protocol

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.api_exec import CommandResult, _truncate, command_limit, run_command

MAX_SCRIPT_BYTES = 200_000
MAX_TIMEOUT_MINUTES = 30
DEFAULT_TIMEOUT_MINUTES = 10
INTERPRETERS = {"bash": ["bash"], "python": ["python3", "-u"]}
SUFFIX = {"bash": "sh", "python": "py"}


class ScriptRunner(Protocol):
    def write_file(self, path: str, data: bytes) -> None: ...
    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult: ...


RUN_SCRIPT_DOC = """Write and run a script in your working directory, with the same
        credentials, region, and tools as run_cli (python has boto3). Use it for what a
        customer would script: polling a status over time, looping over resources,
        summarizing long output. Prefer run_cli for single commands. Print what you need
        to see; output is truncated if long.{limit}

        Args:
            language: "bash" or "python".
            code: The full script.
            purpose: One sentence on what the script does and why.
            timeout_minutes: Stop the script after this long ({range}).
        """
LIMIT_DOC = """

        Time limit: one call runs for at most {seconds} seconds (about {minutes}
        minutes), whatever timeout_minutes says; a script still running then is stopped
        and reported as timed_out with the output so far. Split longer polling into
        several calls, each checking the status a few times."""


def make_script_tool(runner: ScriptRunner, store: EvidenceStore) -> Any:
    masker = store.masker
    counter = itertools.count(1)
    backend_limit = command_limit(runner)
    default_minutes = DEFAULT_TIMEOUT_MINUTES
    if backend_limit:
        default_minutes = max(1, min(DEFAULT_TIMEOUT_MINUTES, backend_limit // 60))

    def run_script(
        language: Literal["bash", "python"],
        code: str,
        purpose: str,
        timeout_minutes: int = default_minutes,
    ) -> dict[str, Any]:
        data = masker.unmask(code).encode()
        if len(data) > MAX_SCRIPT_BYTES:
            return {"status": "rejected", "reason": f"script exceeds {MAX_SCRIPT_BYTES} bytes"}
        requested = max(1, min(int(timeout_minutes), MAX_TIMEOUT_MINUTES)) * 60
        timeout = min(requested, backend_limit) if backend_limit else requested
        note = (
            f"timeout_minutes={timeout_minutes} was clamped to {timeout} seconds, the "
            "limit for one call; split longer polling into several calls"
            if timeout < requested
            else None
        )
        path = f"scripts/script-{next(counter):03d}.{SUFFIX[language]}"
        try:
            runner.write_file(path, data)
        except OSError as e:
            return {"status": "error", "reason": str(e)}
        base = {
            "tool": "run_script",
            "language": language,
            "path": path,
            "purpose": purpose,
            "code": masker.mask(code),
            "timeout_seconds": timeout,
            **({"note": note} if note else {}),
        }
        result, error, duration = run_command(runner, [*INTERPRETERS[language], path], timeout)
        if result is None:
            error = masker.mask(error or "")
            item = store.record(
                "command",
                f"script error: {purpose[:100]}",
                json_data={**base, "duration_seconds": duration, "error": error},
                data={"tool": "run_script", "purpose": purpose, "error": error[:300]},
            )
            return {
                "status": "error",
                "reason": error,
                **({"note": note} if note else {}),
                "evidence": item.path,
            }
        stdout, stderr = masker.mask(result.stdout), masker.mask(result.stderr)
        item = store.record(
            "command",
            f"script exit {result.exit_code}: {purpose[:100]}",
            json_data={
                **base,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "duration_seconds": duration,
                "stdout": stdout,
                "stderr": stderr,
            },
            data={"tool": "run_script", "exit_code": result.exit_code, "purpose": purpose},
        )
        out, out_cut = _truncate(stdout)
        err, err_cut = _truncate(stderr, 3000)
        return {
            "status": "timed_out" if result.timed_out else "completed",
            "exit_code": result.exit_code,
            "stdout": out,
            "stderr": err,
            "truncated": out_cut or err_cut,
            **({"note": note} if note else {}),
            "evidence": item.path,
        }

    if backend_limit:
        limit_doc = LIMIT_DOC.format(seconds=backend_limit, minutes=backend_limit // 60)
        range_doc = (
            f"1 to {MAX_TIMEOUT_MINUTES} minutes; at most {backend_limit} seconds apply, "
            f"default {default_minutes}"
        )
    else:
        limit_doc = ""
        range_doc = f"1 to {MAX_TIMEOUT_MINUTES} minutes, default {default_minutes}"
    run_script.__doc__ = RUN_SCRIPT_DOC.format(limit=limit_doc, range=range_doc)
    return tool(run_script)
