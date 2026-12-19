"""Interactive shells and other long-running programs for the Customer Agent (ADR 0028).

``open_shell`` starts a program in a pseudo-terminal that stays alive between tool calls:
a bash shell, ``aws ssm start-session`` to a node (then ``srun --pty``, ``salloc``, a
REPL inside it), ``kubectl exec -it``, or a port forward. ``shell_send`` types into it and
returns what it printed; ``close_shell`` ends it. State carries over between calls, as in
a customer's terminal.

What a shell can do is bounded by the credentials it runs with (the customer role, or a
node's own role on a node), the same as for a customer, so the harness checks only the
program that starts it, not what is typed. Every exchange is masked and recorded.

The program runs under :mod:`customer_agent_lab.tools.shell_host` where the agent's
commands run: an asynchronous command of the AgentCore Code Interpreter session, or a
detached subprocess in the run's working directory. On the local backend that is the
operator's machine, so shells are off unless the test allows them (``target.shells.local``).
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools import shell_host
from customer_agent_lab.tools.api_exec import (
    BACKEND_MARGIN_SECONDS,
    DENIED_OPERATIONS,
    DENIED_OPTIONS,
    CommandRunner,
    _find_service_index,
    _policies,
    command_limit,
)
from customer_agent_lab.tools.sandbox_tools import COMMON_DENIED_OPTIONS

HELPER_FILE = ".cal-shell-host.py"  # in the sandbox's working directory
SHELLS_DIR = ".cal-shells"
MAX_SHELLS = 4
# A shell lives at most this long: about the lifetime of the run's credentials.
MAX_SHELL_SECONDS = 3300
OPEN_WAIT_SECONDS = 8
MAX_WAIT_SECONDS = 240
MAX_OUTPUT_TO_MODEL = 6000
SHELL_PROGRAMS = frozenset({"bash", "sh"})
KEYS = {"": b"", "enter": b"\n", "ctrl-c": b"\x03", "ctrl-d": b"\x04", "ctrl-z": b"\x1a"}
AGENTCORE_SHELL_NOTE = """
        In this sandbox, port 8080 is already in use. If a guide starts a server on 8080,
        use another port and record an observation that you did. The browser cannot reach
        this sandbox's ports: check them with curl here, and record a step that needs the
        browser with record_not_tested (reason no_tool).
        """
_PORT_FORWARD = re.compile(r"PortForwardingSession|\bport-forward\b")

Key = Literal["", "enter", "ctrl-c", "ctrl-d", "ctrl-z"]


class ShellRejected(ValueError):
    pass


@dataclass
class Shell:
    shell_id: str
    command: str
    directory: str
    handle: Any
    offset: int = 0
    exited: bool = False


def check_program(command: str, tools: Any = ()) -> list[str]:
    """The argv of a program a shell may start: bash/sh, aws, or a product CLI tool.
    Options that switch credentials and commands that print credentials stay denied."""
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise ShellRejected(f"could not parse command: {e}") from e
    if not argv:
        raise ShellRejected("empty command")
    policies = _policies(tools)
    allowed = SHELL_PROGRAMS | {"aws"} | set(policies)
    if argv[0] not in allowed:
        raise ShellRejected(f"a shell can start: {', '.join(sorted(allowed))}")
    denied = DENIED_OPTIONS if argv[0] == "aws" else COMMON_DENIED_OPTIONS
    for arg in argv[1:]:
        if arg.split("=", 1)[0] in denied:
            raise ShellRejected(f"option {arg.split('=', 1)[0]} is not available")
    if argv[0] == "aws" and (i := _find_service_index(argv)) is not None:
        service, op = argv[i], argv[i + 1] if i + 1 < len(argv) else ""
        if (service, "*") in DENIED_OPERATIONS or (service, op) in DENIED_OPERATIONS:
            raise ShellRejected(f"'aws {service} {op}' returns credentials and is not available")
    return argv


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii") if data else "-"


def make_shell_tools(
    runner: CommandRunner, store: EvidenceStore, backend: str, cli_tools: Any = ()
) -> tuple[list[Any], Any]:
    """The shell tools, and a function that closes every open shell (call at run end)."""
    masker = store.masker
    shells: dict[str, Shell] = {}
    counter = [0]
    helper_ready = [backend != "agentcore"]
    limit = command_limit(runner)
    max_wait = min(MAX_WAIT_SECONDS, (limit - BACKEND_MARGIN_SECONDS) if limit else 10**6)

    def helper(*args: str) -> list[str]:
        if backend == "agentcore":
            if not helper_ready[0]:
                data = Path(shell_host.__file__).read_bytes()
                runner.write_file(HELPER_FILE, data)  # type: ignore[attr-defined]
                helper_ready[0] = True
            return ["python3", "-I", HELPER_FILE, *args]
        return [sys.executable, "-I", shell_host.__file__, *args]

    def exchange(shell: Shell, data: bytes, wait_for: str, timeout: float) -> dict[str, Any]:
        argv = helper(
            "io",
            shell.directory,
            str(shell.offset),
            str(timeout),
            _b64(wait_for.encode()),
            *([_b64(data)] if data else []),
        )
        result = runner.run(argv, int(timeout) + BACKEND_MARGIN_SECONDS)
        try:
            out = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(masker.mask(result.stderr or result.stdout)[-500:]) from None
        shell.offset = out["offset"]
        shell.exited = out["exited"]
        return out

    def reply(shell: Shell, out: dict[str, Any], status: str) -> dict[str, Any]:
        text = masker.mask(out.get("output", ""))
        cut = len(text) > MAX_OUTPUT_TO_MODEL
        if cut:  # keep the end: the latest prompt and answer
            text = "... [earlier output omitted] ...\n" + text[-MAX_OUTPUT_TO_MODEL:]
        r: dict[str, Any] = {
            "shell_id": shell.shell_id,
            "status": status,
            "output": text,
            "matched": out.get("matched", False),
            "exited": out.get("exited", False),
        }
        if out.get("exit_code") is not None:
            r["exit_code"] = out["exit_code"]
        if out.get("more"):
            r["more_output"] = "call shell_send with empty input to read the rest"
        return r

    def record(shell: Shell, action: str, sent: str, r: dict[str, Any], purpose: str = "") -> str:
        item = store.record(
            "command",
            f"shell {shell.shell_id} {action}: {masker.mask(sent)[:120] or shell.command}",
            json_data={
                "shell_id": shell.shell_id,
                "command": shell.command,
                "action": action,
                "input": masker.mask(sent),
                "purpose": purpose,
                **r,
            },
            data={"shell_id": shell.shell_id, "action": action, "purpose": purpose},
        )
        return item.path or ""

    def open_shell(command: str, purpose: str) -> dict[str, Any]:
        """Start an interactive program that stays running between calls, as in a
        customer's terminal: bash, aws ssm start-session (a shell on a node), kubectl exec
        -it, a REPL, or a port forward. Then type into it with shell_send.

        Args:
            command: The program and its arguments, for example "bash" or
                "aws ssm start-session --target i-0123456789abcdef0".
            purpose: One sentence on what you will do in it.
        """
        try:
            argv = check_program(masker.unmask(command), cli_tools)
        except ShellRejected as e:
            store.record(
                "command",
                f"rejected shell: {command}",
                data={"command": command, "purpose": purpose, "rejected": str(e)},
            )
            return {"status": "rejected", "reason": str(e)}
        if sum(not s.exited for s in shells.values()) >= MAX_SHELLS:
            return {"status": "rejected", "reason": f"at most {MAX_SHELLS} open shells; close one"}
        counter[0] += 1
        shell_id = f"s{counter[0]}"
        directory = f"{SHELLS_DIR}/{shell_id}"
        try:
            handle = runner.start_background(  # type: ignore[attr-defined]
                helper("host", directory, str(MAX_SHELL_SECONDS), "--", *argv),
                MAX_SHELL_SECONDS + 60,
            )
        except Exception as e:
            reason = masker.mask(f"{type(e).__name__}: {e}")[:500]
            store.record(
                "command",
                f"shell failed: {command}",
                data={"command": command, "purpose": purpose, "error": reason},
            )
            return {"status": "error", "reason": reason}
        shell = Shell(shell_id, command, directory, handle)
        shells[shell_id] = shell
        try:
            out = exchange(shell, b"", "", OPEN_WAIT_SECONDS)
        except Exception as e:
            out = {"output": "", "error": str(e)}
        r = reply(shell, out, "exited" if shell.exited else "open")
        if _PORT_FORWARD.search(command):
            r["note"] = (
                "The AgentCore Browser cannot reach ports forwarded in this sandbox. Check the "
                "service from another shell here (for example curl http://localhost:<port>); "
                "if the guide's step needs the browser, call record_not_tested."
                if backend == "agentcore"
                else "Open http://localhost:<port> with use_browser; localhost must be in the "
                "test's allowed domains."
            )
        r["evidence"] = record(shell, "open", "", r, purpose)
        return r

    if backend == "agentcore":
        open_shell.__doc__ = (open_shell.__doc__ or "") + AGENTCORE_SHELL_NOTE

    def shell_send(
        shell_id: str,
        input: str = "",
        key: Key = "enter",
        wait_for: str = "",
        timeout_seconds: int = 30,
    ) -> dict[str, Any]:
        """Type into an open shell and return what it printed since the last call.

        Args:
            shell_id: From open_shell.
            input: Text to type; empty to only read new output.
            key: Key pressed after the text: enter (default), "" (none), ctrl-c, ctrl-d,
                or ctrl-z.
            wait_for: A regular expression to wait for in the new output, for example a
                prompt ("\\\\$ $") or a word the program prints when done. Empty: wait until
                the output settles.
            timeout_seconds: How long to wait at most.
        """
        shell = shells.get(shell_id)
        if shell is None:
            return {"status": "rejected", "reason": f"no shell {shell_id}"}
        if shell.exited:
            return {"shell_id": shell_id, "status": "exited", "output": "", "exited": True}
        try:
            re.compile(wait_for)
        except re.error as e:
            return {"status": "rejected", "reason": f"wait_for is not a regular expression: {e}"}
        data = masker.unmask(input).encode() + KEYS.get(key, b"\n") if input or key else b""
        if not input and key == "enter":
            data = b""  # an empty call only reads
        timeout = max(1, min(int(timeout_seconds), int(max_wait)))
        try:
            out = exchange(shell, data, wait_for, timeout)
        except Exception as e:
            return {"shell_id": shell_id, "status": "error", "reason": masker.mask(str(e))[:500]}
        r = reply(shell, out, "exited" if shell.exited else "open")
        if timeout < timeout_seconds:
            r["note"] = f"waited at most {timeout} seconds per call; call again to keep waiting"
        sent = input + (f" <{key}>" if key not in ("", "enter") else "")
        r["evidence"] = record(shell, "send", sent, r)
        return r

    def close_shell(shell_id: str) -> dict[str, Any]:
        """End an open shell (the program is stopped) and return its last output.

        Args:
            shell_id: From open_shell.
        """
        shell = shells.get(shell_id)
        if shell is None:
            return {"status": "rejected", "reason": f"no shell {shell_id}"}
        r: dict[str, Any] = {"shell_id": shell_id, "status": "closed"}
        if not shell.exited:
            try:
                runner.run(helper("close", shell.directory), 30)
                out = exchange(shell, b"", "", 5)
                r = {**reply(shell, out, "closed"), "status": "closed"}
            except Exception:
                pass
        runner.stop_background(shell.handle)  # type: ignore[attr-defined]
        shell.exited = True
        r["evidence"] = record(shell, "close", "", r)
        return r

    def close_all() -> None:
        for shell in shells.values():
            if not shell.exited:
                with contextlib.suppress(Exception):
                    runner.run(helper("close", shell.directory), 30)
                runner.stop_background(shell.handle)  # type: ignore[attr-defined]
                shell.exited = True

    return [tool(open_shell), tool(shell_send), tool(close_shell)], close_all
