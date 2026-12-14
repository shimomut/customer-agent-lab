"""Script tool (ADR 0007): the Customer Agent writes and runs its own bash/python scripts,
as customers do (polling loops, aggregating output). AgentCore backend only: scripts run
in the Code Interpreter microVM, never on the operator's machine.

Arbitrary code cannot be policy-checked like single commands. Containment is the sandbox,
the dedicated test account, and short-lived credentials. Every script is recorded in full
as evidence, and its output is masked like any command output.
"""

from __future__ import annotations

import itertools
from typing import Any, Literal, Protocol

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.api_exec import CommandResult, _truncate

MAX_SCRIPT_BYTES = 200_000
MAX_TIMEOUT_MINUTES = 30
INTERPRETERS = {"bash": ["bash"], "python": ["python3", "-u"]}
SUFFIX = {"bash": "sh", "python": "py"}


class ScriptRunner(Protocol):
    def write_file(self, path: str, data: bytes) -> None: ...
    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult: ...


def make_script_tool(runner: ScriptRunner, store: EvidenceStore) -> Any:
    masker = store.masker
    counter = itertools.count(1)

    @tool
    def run_script(
        language: Literal["bash", "python"],
        code: str,
        purpose: str,
        timeout_minutes: int = 10,
    ) -> dict[str, Any]:
        """Write and run a script in your working directory, with the same credentials,
        region, and tools as run_cli (python has boto3). Use it for what a customer would
        script: polling a status over time, looping over resources, summarizing long
        output. Prefer run_cli for single commands. Print what you need to see; output
        is truncated if long.

        Args:
            language: "bash" or "python".
            code: The full script.
            purpose: One sentence on what the script does and why.
            timeout_minutes: Stop the script after this long (1 to 30).
        """
        data = masker.unmask(code).encode()
        if len(data) > MAX_SCRIPT_BYTES:
            return {"status": "rejected", "reason": f"script exceeds {MAX_SCRIPT_BYTES} bytes"}
        timeout = max(1, min(int(timeout_minutes), MAX_TIMEOUT_MINUTES)) * 60
        path = f"scripts/script-{next(counter):03d}.{SUFFIX[language]}"
        try:
            runner.write_file(path, data)
        except OSError as e:
            return {"status": "error", "reason": str(e)}
        result = runner.run([*INTERPRETERS[language], path], timeout)
        stdout, stderr = masker.mask(result.stdout), masker.mask(result.stderr)
        item = store.record(
            "command",
            f"script exit {result.exit_code}: {purpose[:100]}",
            json_data={
                "tool": "run_script",
                "language": language,
                "path": path,
                "purpose": purpose,
                "code": masker.mask(code),
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "duration_seconds": round(result.duration_seconds, 2),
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
            "evidence": item.path,
        }

    return run_script
