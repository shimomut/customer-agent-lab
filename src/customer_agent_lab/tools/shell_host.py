"""Keep an interactive program running between tool calls (ADR 0028, #68, #73).

This file runs where the agent's commands run: the AgentCore Code Interpreter sandbox, or
the run's working directory on the operator's machine. Standard library only. Two modes:

    python3 shell_host.py host <dir> <max_seconds> -- <program> [args...]
    python3 shell_host.py io <dir> <offset> <timeout_seconds> <wait_for_b64> [<input_b64>]
    python3 shell_host.py close <dir>

``host`` starts the program in a pseudo-terminal and stays in the background (started
with an asynchronous command on AgentCore, a detached subprocess locally). It appends
everything the terminal prints to ``<dir>/out``, writes input files ``<dir>/in.*`` to the
terminal in order, and stops when the program exits, ``<dir>/close`` appears, or
``max_seconds`` pass. It then writes the exit code to ``<dir>/exit``.

``io`` is one exchange, run as an ordinary short command: it drops the input (if any)
into ``<dir>``, then waits until the new output matches ``wait_for`` (a regular
expression; empty: until the output is quiet for a moment), the program exits, or the
timeout passes. It prints one JSON document: the new output from ``offset``, the next
offset, and whether the program exited.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time
from pathlib import Path

QUIET_SECONDS = 1.5  # with no wait_for: the output has settled
ANSWER_SECONDS = 5
POLL_SECONDS = 0.1
MAX_READ_BYTES = 200_000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]")
_CR = re.compile(r"\r+\n?")


def clean(raw: str) -> str:
    """Terminal output as plain text: no escape sequences, one \\n per line end."""
    return _CR.sub("\n", _ANSI.sub("", raw))


def host(d: Path, max_seconds: float, argv: list[str]) -> int:
    d.mkdir(parents=True, exist_ok=True)
    pid, fd = pty.fork()
    if pid == 0:  # the program, in the terminal
        try:
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
    (d / "pid").write_text(str(os.getpid()))
    deadline = time.monotonic() + max_seconds
    code: int | None = None
    with (d / "out").open("ab") as out:
        while True:
            for name in sorted(p.name for p in d.glob("in.*")):
                path = d / name
                with contextlib.suppress(OSError):
                    os.write(fd, path.read_bytes())
                    path.unlink()
            ready, _, _ = select.select([fd], [], [], POLL_SECONDS)
            if ready:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if data:
                    out.write(data)
                    out.flush()
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                code = os.waitstatus_to_exitcode(status)
                break
            if (d / "close").exists() or time.monotonic() > deadline:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGHUP)
                time.sleep(1)
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
                _, status = os.waitpid(pid, 0)
                code = os.waitstatus_to_exitcode(status)
                break
        # Drain what the program printed last.
        with contextlib.suppress(OSError):
            while select.select([fd], [], [], 0.2)[0]:
                data = os.read(fd, 65536)
                if not data:
                    break
                out.write(data)
    (d / "exit").write_text(str(code if code is not None else -1))
    return 0


def _after_echo(text: str, data: bytes | None) -> int:
    """Where the program's answer starts: after the terminal's echo of the input's first
    line, so wait_for does not match the input itself."""
    if not data:
        return 0
    first = clean(data.decode("utf-8", "replace")).split("\n")[0].strip()
    i = text.find(first) if first else -1
    return i + len(first) if i >= 0 else 0


def io(d: Path, offset: int, timeout: float, wait_for: str, data: bytes | None) -> dict:
    if data:
        name = f"in.{time.time_ns():020d}"
        (d / f".{name}").write_bytes(data)
        (d / f".{name}").rename(d / name)  # appears whole to the host
    pattern = re.compile(wait_for) if wait_for else None
    started = time.monotonic()
    deadline = started + timeout
    last_size, last_change = -1, started
    matched = False
    while True:
        out = d / "out"
        size = out.stat().st_size if out.exists() else 0
        if size != last_size:
            last_size, last_change = size, time.monotonic()
        exited = (d / "exit").exists()
        new = b""
        if size > offset:
            with out.open("rb") as f:
                f.seek(offset)
                new = f.read(MAX_READ_BYTES)
        text = clean(new.decode("utf-8", "replace"))
        if pattern is not None and pattern.search(text, _after_echo(text, data)):
            matched = True
            break
        if exited or time.monotonic() > deadline:
            break
        quiet = time.monotonic() - last_change > QUIET_SECONDS
        # No wait_for: stop when the output settles; after input, give the program a few
        # seconds to start answering first.
        answered = size > offset or not data or time.monotonic() - started > ANSWER_SECONDS
        if pattern is None and quiet and answered:
            break
        time.sleep(POLL_SECONDS)
    exit_code = None
    if exited:
        with contextlib.suppress(ValueError, OSError):
            exit_code = int((d / "exit").read_text().strip())
    return {
        "output": text,
        "offset": offset + len(new),
        "matched": matched,
        "exited": exited,
        "exit_code": exit_code,
        "more": size > offset + len(new),
    }


def main(argv: list[str]) -> int:
    if len(argv) >= 5 and argv[0] == "host" and argv[3] == "--":
        return host(Path(argv[1]), float(argv[2]), argv[4:])
    if len(argv) == 2 and argv[0] == "close":
        d = Path(argv[1])
        if d.is_dir():
            (d / "close").write_text("")
        print(json.dumps({"closed": d.is_dir()}))
        return 0
    if len(argv) in (5, 6) and argv[0] == "io":
        wait_for = base64.b64decode(argv[4]).decode() if argv[4] != "-" else ""
        data = base64.b64decode(argv[5]) if len(argv) == 6 else None
        print(json.dumps(io(Path(argv[1]), int(argv[2]), float(argv[3]), wait_for, data)))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
