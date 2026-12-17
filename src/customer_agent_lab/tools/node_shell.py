"""Run one command on many nodes through Session Manager shells (ADR 0017, #23).

This file runs where the agent's ``aws`` CLI runs: the AgentCore Code Interpreter sandbox,
or a subprocess on the operator's machine. It is a standalone script and uses the
standard library only. Usage::

    python3 node_shell.py '<spec json>'

The spec names the nodes (``targets``: instance or managed node IDs, single HyperPod
nodes, all nodes of a HyperPod cluster or instance group, or EC2 instances by tag), and
either a ``command`` or a ``script_file`` in the working directory. For each node it
opens a standard ``aws ssm start-session`` in a pseudo-terminal, as a customer would,
waits for the shell prompt, sends one line, and reads until a sentinel that the shell
prints after the command, with its exit code. Then it closes the session. Nothing carries
over between calls. It prints one JSON document with a result per node.

``deadline_seconds`` bounds the whole call (#51): a node whose command still runs then is
reported as ``timed_out`` with the output so far, and a node not started yet as
``not_run``. So the helper always prints its result before the backend gives up on it.

The approach follows hyperpod_run_on_multi_nodes in
github.com/shimomut/sagemaker-solutions: prompt patterns for Amazon Linux and Ubuntu, a
sentinel assembled at run time so the echo of the input line cannot match it, collapsed
PTY carriage returns, and a cap below the kernel's 4096-byte line buffer (MAX_CANON).
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import select
import struct
import subprocess
import sys
import termios
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

MAX_LINE_BYTES = 3500  # below MAX_CANON (4096) with room for the sentinel wrapper
MAX_SCRIPT_FILE_BYTES = 2500
MAX_OUTPUT_CHARS = 20000
MAX_NODES = 64
MAX_WORKERS = 8
PROMPT_SECONDS = 30
MIN_START_SECONDS = 5  # a node is not started with less time than this left
# A shell prompt at the end of the output: sh-4.2# (AL2), sh-5.2# (AL2023), bash, ...
PROMPT = re.compile(r"[#$]\s*$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]")
_CR = re.compile(r"\r+\n?")


class ShellError(Exception):
    pass


def clean(raw: str) -> str:
    """Terminal output as plain text: no escape sequences, one \\n per line end."""
    return _CR.sub("\n", _ANSI.sub("", raw))


def wrap(command: str, head: str, tail: str) -> str:
    return f'S="{head}"; T="{tail}"; {command}; echo "$S$T:$?"'


def script_command(data: bytes) -> str:
    b64 = base64.b64encode(data).decode("ascii")
    return f"echo {b64} | base64 -d | bash -s"


def extract(raw: str, sentinel: str) -> tuple[str, int | None]:
    """The command's output and exit code from what the terminal showed.

    The output starts after the last echo of our input line (shells may echo it twice,
    and long lines wrap) and ends at the sentinel the shell printed. Without a sentinel
    (the command still runs), it is the output so far, with no exit code.
    """
    text = clean(raw)
    code = None
    if matches := list(re.finditer(re.escape(sentinel) + r":(\d+)", text)):
        match = matches[-1]  # the shell's; the input's echo cannot contain it (see wrap)
        text, code = text[: match.start()], int(match.group(1))
    marker = 'echo "$S$T:$?"'
    cut = text.rfind(marker)
    if cut >= 0:
        text = text[cut + len(marker) :]
        if text.startswith("\n"):
            text = text[1:]
    return text.rstrip("\n"), code


class Session:
    """One ``aws ssm start-session`` in a pseudo-terminal."""

    def __init__(self, target: str, env: dict[str, str]) -> None:
        master, slave = os.openpty()
        # Wide lines, so the remote shell does not wrap long commands.
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))
        self.proc = subprocess.Popen(
            ["aws", "ssm", "start-session", "--target", target],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        os.close(slave)
        self.fd = master
        self.buffer = ""
        self.closed = False

    def read_until(self, pattern: re.Pattern[str], deadline: float) -> bool:
        while not pattern.search(clean(self.buffer)):
            left = deadline - time.monotonic()
            if left <= 0 or self.closed:
                return False
            ready, _, _ = select.select([self.fd], [], [], min(left, 1.0))
            if not ready:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:  # EIO: the session ended
                chunk = b""
            if not chunk:
                self.closed = True
                return bool(pattern.search(clean(self.buffer)))
            self.buffer += chunk.decode("utf-8", errors="replace")
        return True

    def send(self, line: str) -> None:
        os.write(self.fd, line.encode() + b"\n")

    def close(self) -> None:
        """End the session. Keep reading while it ends: a process that exits with
        unread terminal output waits for it to drain."""
        try:
            if not self.closed:
                self.send("exit")
        except OSError:
            pass
        deadline = time.monotonic() + 5
        while self.proc.poll() is None and time.monotonic() < deadline:
            ready, _, _ = select.select([self.fd], [], [], 0.2)
            if ready:
                try:
                    if not os.read(self.fd, 65536):
                        break
                except OSError:
                    break
        if self.proc.poll() is None:
            self.proc.kill()
        os.close(self.fd)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=5)


def run_on(
    target: str,
    command: str,
    timeout: float,
    env: dict[str, str],
    deadline: float = float("inf"),
) -> dict[str, Any]:
    """Run on one node. ``deadline`` (monotonic) ends the call for every node."""
    if deadline - time.monotonic() < MIN_START_SECONDS:
        return {
            "target": target,
            "status": "not_run",
            "error": "the call's time limit was reached before this node started",
        }
    sentinel = f"__cal_done_{secrets.token_hex(6)}__"
    head, tail = sentinel[: len(sentinel) // 2], sentinel[len(sentinel) // 2 :]
    line = wrap(command, head, tail)
    if len(line.encode()) > MAX_LINE_BYTES:
        return {"target": target, "status": "error", "error": "command is too long to send"}
    start = time.monotonic()
    try:
        session = Session(target, env)
    except OSError as e:
        return {"target": target, "status": "error", "error": f"could not start: {e}"}
    try:
        if not session.read_until(PROMPT, min(start + PROMPT_SECONDS, deadline)):
            if session.closed:
                return _failed(target, session, "the session ended before a prompt")
            session.send("")  # some banners end without a prompt
            if not session.read_until(PROMPT, min(time.monotonic() + 10, deadline)):
                return _failed(target, session, "no shell prompt")
        session.buffer = ""
        session.send(line)
        done = re.compile(re.escape(sentinel) + r":\d+")
        sent = time.monotonic()
        if not session.read_until(done, min(sent + timeout, deadline)):
            status = "error" if session.closed else "timed_out"
            output, _ = extract(session.buffer, sentinel)
            if session.closed:
                error = "the session ended"
            elif sent + timeout <= deadline:
                error = f"no result in {timeout:g}s"
            else:
                error = f"no result in {time.monotonic() - sent:.0f}s (the call's time limit)"
            return {
                "target": target,
                "status": status,
                "output": output[-MAX_OUTPUT_CHARS:],
                "error": error,
                "seconds": round(time.monotonic() - start, 1),
            }
        output, code = extract(session.buffer, sentinel)
        return {
            "target": target,
            "status": "completed",
            "exit_code": code,
            "output": output[-MAX_OUTPUT_CHARS:],
            "truncated": len(output) > MAX_OUTPUT_CHARS,
            "seconds": round(time.monotonic() - start, 1),
        }
    finally:
        session.close()


def _failed(target: str, session: Session, why: str) -> dict[str, Any]:
    # What the plugin printed (for example AccessDenied or TargetNotConnected).
    detail = clean(session.buffer).strip()[-2000:]
    return {"target": target, "status": "error", "error": why, "output": detail}


def _aws_json(args: list[str], env: dict[str, str], deadline: float = float("inf")) -> Any:
    try:
        proc = subprocess.run(
            ["aws", *args, "--output", "json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=max(1.0, min(120.0, deadline - time.monotonic())),
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise ShellError(f"aws {args[0]} {args[1]} did not answer in time") from e
    if proc.returncode != 0:
        raise ShellError(proc.stderr.strip()[-1000:] or f"aws {args[0]} {args[1]} failed")
    return json.loads(proc.stdout or "null")


def resolve(
    selector: dict[str, Any], env: dict[str, str], deadline: float = float("inf")
) -> tuple[list[dict], list[dict]]:
    """Nodes to run on, and nodes skipped (not running)."""
    kind = selector["kind"]
    if kind == "ids":
        return [{"target": t} for t in selector["targets"]], []
    if kind == "hyperpod":
        name = selector["cluster"]
        arn = _aws_json(["sagemaker", "describe-cluster", "--cluster-name", name], env, deadline)[
            "ClusterArn"
        ]
        cluster_id = arn.rsplit("/", 1)[-1]
        listed = _aws_json(
            ["sagemaker", "list-cluster-nodes", "--cluster-name", name], env, deadline
        )
        nodes, skipped = [], []
        for n in listed.get("ClusterNodeSummaries", []):
            group = n.get("InstanceGroupName", "")
            if selector.get("group") and group != selector["group"]:
                continue
            node = {
                "target": f"sagemaker-cluster:{cluster_id}_{group}-{n['InstanceId']}",
                "group": group,
            }
            status = (n.get("InstanceStatus") or {}).get("Status", "")
            if status == "Running":
                nodes.append(node)
            else:
                skipped.append({**node, "status": "skipped", "error": f"node is {status}"})
        return nodes, skipped
    if kind == "tag":
        ids = _aws_json(
            [
                "ec2",
                "describe-instances",
                "--filters",
                f"Name=tag:{selector['key']},Values={selector['value']}",
                "Name=instance-state-name,Values=running",
                "--query",
                "Reservations[].Instances[].InstanceId",
            ],
            env,
            deadline,
        )
        return [{"target": i} for i in sorted(ids or [])], []
    raise ShellError(f"unknown node selector {kind}")


def main(spec: dict[str, Any]) -> dict[str, Any]:
    deadline = time.monotonic() + float(spec.get("deadline_seconds", float("inf")))
    env = dict(os.environ, AWS_PAGER="", TERM="dumb")
    result: dict[str, Any] = {"nodes": []}
    if script_file := spec.get("script_file"):
        path = Path(script_file)
        if path.is_absolute() or ".." in path.parts or not path.is_file():
            raise ShellError("script_file must be a file in the working directory")
        data = path.read_bytes()
        if len(data) > MAX_SCRIPT_FILE_BYTES:
            raise ShellError(f"script_file is larger than {MAX_SCRIPT_FILE_BYTES} bytes")
        command = script_command(data)
        result["script"] = data.decode("utf-8", errors="replace")
    else:
        command = spec["command"]
    nodes, skipped = resolve(spec["selector"], env, deadline)
    if len(nodes) > MAX_NODES:
        raise ShellError(f"{len(nodes)} nodes match; select at most {MAX_NODES}")
    if not nodes:
        result["nodes"] = skipped
        result["note"] = "no running node matches"
        return result
    timeout = float(spec.get("timeout_seconds", 120))
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(nodes))) as pool:
        done = list(
            pool.map(lambda n: {**n, **run_on(n["target"], command, timeout, env, deadline)}, nodes)
        )
    result["nodes"] = done + skipped
    return result


if __name__ == "__main__":
    try:
        out = main(json.loads(sys.argv[1]))
    except (ShellError, KeyError, ValueError) as e:
        out = {"error": str(e)}
    print(json.dumps(out))
