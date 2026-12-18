"""API/CLI execution tool.

The Customer Agent runs AWS CLI commands (and the CLI tools the product lists;
ADR 0007, ADR 0010) the way a customer would. The local backend
uses a subprocess; the AgentCore backend (M3) will use Code Interpreter. Both sit
behind :class:`CommandRunner`.

Credential handling (local backend):
- Credentials are resolved in-process from a named profile and passed to the child
  process as environment variables. ``HOME`` points at the run workspace and the AWS
  config/credentials files are disabled, so ``--profile`` cannot reach other profiles.
- Commands that print credentials are rejected, and all output is masked before it is
  saved or returned. The model never sees keys or tokens.
- Local file arguments (``file://``, ``fileb://``, local paths in ``aws s3 cp/mv/sync``)
  must stay inside the run workspace.

This is defense in depth for a local prototype, not a sandbox. Real isolation comes
from the AgentCore runtime (M3) and test-account isolation (M4).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.sandbox_tools import (
    COMMON_DENIED_OPTIONS,
    CliTool,
    ToolPolicy,
    resolve_tools,
)

ALLOWED_EXECUTABLES = frozenset({"aws"})

# (service, operation) pairs whose output is credentials.
DENIED_OPERATIONS = frozenset(
    {
        ("configure", "*"),
        ("sts", "get-session-token"),
        ("sts", "get-federation-token"),
        ("sts", "assume-role"),
        ("sts", "assume-role-with-saml"),
        ("sts", "assume-role-with-web-identity"),
        ("sso", "get-role-credentials"),
        ("ecr", "get-login-password"),
        ("ecr-public", "get-login-password"),
        ("codeartifact", "get-authorization-token"),
        ("iam", "create-access-key"),
        ("iam", "create-login-profile"),
    }
)
# Interactive sessions would wait for a terminal until the timeout (#23). Commands on a
# nodes go through run_on_nodes when the product sets target.node_commands (ADR 0017).
INTERACTIVE_OPERATIONS = frozenset({("ssm", "start-session"), ("ecs", "execute-command")})
DENIED_OPTIONS = frozenset({"--profile", "--debug"})
LOCAL_PATH_S3_COMMANDS = frozenset({"cp", "mv", "sync"})
MAX_OUTPUT_TO_MODEL = 6000


class CommandRejected(ValueError):
    pass


@dataclass(frozen=True)
class CommandResult:
    argv: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False


class CommandRunner(Protocol):
    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult: ...


# Kept free below a backend's own limit for one command (``max_call_seconds``), so the
# command's own timeout ends it and its output comes back first (ADR 0022).
BACKEND_MARGIN_SECONDS = 15


def command_limit(runner: Any) -> int | None:
    """How long one command may run on ``runner``: its ``max_call_seconds`` less a margin.

    None if the backend has no limit of its own (local). On AgentCore the Code
    Interpreter client gives up on a response after its read timeout, so ``run_cli`` and
    ``run_script`` stop their commands before that (#58, ADR 0022).
    """
    max_call = getattr(runner, "max_call_seconds", None)
    if not isinstance(max_call, int | float) or isinstance(max_call, bool) or max_call <= 0:
        return None
    return max(int(max_call) - BACKEND_MARGIN_SECONDS, 1)


def run_command(
    runner: CommandRunner, argv: list[str], timeout_seconds: int
) -> tuple[CommandResult | None, str | None, float]:
    """Run a command and return (result, error, duration). A backend call that raises
    (for example a read timeout of the Code Interpreter client) becomes an error instead,
    so the call is still recorded (#51, #58). It is not retried: the command may have run,
    in part."""
    start = time.monotonic()
    try:
        result = runner.run(argv, timeout_seconds)
    except Exception as e:  # the backend (Code Interpreter, subprocess) failed
        error = (
            f"the command did not return: {type(e).__name__}: {str(e)[:500]}. It was not "
            "retried; it may have run, in part."
        )
        return None, error, round(time.monotonic() - start, 2)
    return result, None, round(result.duration_seconds, 2)


def _inside(path_text: str, workspace: Path) -> bool:
    if path_text.startswith("~"):
        return False
    path = Path(path_text)
    resolved = (path if path.is_absolute() else workspace / path).resolve()
    return resolved == workspace.resolve() or workspace.resolve() in resolved.parents


# Global options that take a value and may appear before the service name.
GLOBAL_VALUE_OPTIONS = frozenset(
    {
        "--region",
        "--output",
        "--query",
        "--endpoint-url",
        "--color",
        "--ca-bundle",
        "--cli-read-timeout",
        "--cli-connect-timeout",
        "--cli-binary-format",
        "--profile",
    }
)


def _find_service_index(argv: list[str]) -> int | None:
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("-"):
            i += 2 if arg in GLOBAL_VALUE_OPTIONS else 1
            continue
        return i
    return None


def _check_tool_command(argv: list[str], workspace: Path, policy: ToolPolicy) -> None:
    """Policy for a CLI tool other than aws (ADR 0010)."""
    sub = next((a for a in argv[1:] if not a.startswith("-")), "")
    if policy.allowed_subcommands is not None and sub not in policy.allowed_subcommands:
        allowed = ", ".join(sorted(policy.allowed_subcommands)) or "(none)"
        raise CommandRejected(f"'{argv[0]} {sub}' is not available; subcommands: {allowed}")
    if sub in policy.denied_subcommands:
        raise CommandRejected(f"'{argv[0]} {sub}' is not available")
    for i, arg in enumerate(argv[1:], start=1):
        name, _, inline = arg.partition("=")
        if name in COMMON_DENIED_OPTIONS or name in policy.denied_options:
            raise CommandRejected(f"option {name} is not available")
        if name in policy.file_options:
            value = inline or (argv[i + 1] if i + 1 < len(argv) else "")
            if name == "--set-file":
                value = value.partition("=")[2]
            if value in ("", "-"):
                raise CommandRejected(f"{name} needs a file in the working directory")
            if not value.startswith("https://") and not _inside(value, workspace):
                raise CommandRejected(f"{name} paths must be inside the working directory")


def _policies(tools: Any) -> dict[str, ToolPolicy]:
    return {t.name: t.policy for t in resolve_tools(tools)}


def parse_and_check(command: str, workspace: Path, tools: Any = ()) -> list[str]:
    """Split a command line and enforce the command policy. Returns argv.

    ``tools`` are the CLI tools this product's customer has: preset names, product
    definitions, or :class:`CliTool` objects.
    """
    policies = tools if isinstance(tools, dict) else _policies(tools)
    try:
        argv = shlex.split(command)
    except ValueError as e:
        raise CommandRejected(f"could not parse command: {e}") from e
    if not argv:
        raise CommandRejected("empty command")
    allowed = ALLOWED_EXECUTABLES | set(policies)
    if argv[0] not in allowed:
        raise CommandRejected(
            f"only these executables are available: {', '.join(sorted(allowed))}. "
            "Shell features (pipes, redirection, &&) are not supported."
        )
    if argv[0] != "aws":
        _check_tool_command(argv, workspace, policies[argv[0]])
        return argv

    service_idx = _find_service_index(argv)
    service = argv[service_idx] if service_idx is not None else ""
    op_idx = service_idx + 1 if service_idx is not None else None
    operation = argv[op_idx] if op_idx is not None and op_idx < len(argv) else ""
    if (service, "*") in DENIED_OPERATIONS or (service, operation) in DENIED_OPERATIONS:
        raise CommandRejected(
            f"'aws {service} {operation}' returns credentials and is not available"
        )

    if (service, operation) in INTERACTIVE_OPERATIONS:
        raise CommandRejected(
            f"'aws {service} {operation}' opens an interactive session, which run_cli cannot "
            "drive; use open_shell (or run_on_nodes) if it is available"
        )

    for arg in argv[1:]:
        if arg.split("=", 1)[0] in DENIED_OPTIONS:
            raise CommandRejected(f"option {arg.split('=', 1)[0]} is not available")
        value = arg.split("=", 1)[1] if arg.startswith("--") and "=" in arg else arg
        for prefix in ("file://", "fileb://"):
            if value.startswith(prefix) and not _inside(value[len(prefix) :], workspace):
                raise CommandRejected(f"{prefix} paths must be inside the working directory")

    if service == "s3" and operation in LOCAL_PATH_S3_COMMANDS and op_idx is not None:
        # Syntax: aws s3 cp <src> <dst> [options]
        for p in [a for a in argv[op_idx + 1 : op_idx + 3] if not a.startswith("-")]:
            if not p.startswith("s3://") and not _inside(p, workspace):
                raise CommandRejected("local paths must be inside the working directory")
    return argv


class LocalSubprocessRunner:
    """Runs commands in a subprocess with credentials from a callable (refreshed per call)."""

    def __init__(
        self,
        workspace: Path,
        credentials: Callable[[], dict[str, str]],
        region: str,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.workspace = workspace
        self._credentials = credentials
        self.region = region
        self.extra_env = extra_env or {}

    def _env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.workspace),
            "LANG": "C.UTF-8",
            "AWS_CONFIG_FILE": str(self.workspace / ".aws-config-disabled"),
            "AWS_SHARED_CREDENTIALS_FILE": str(self.workspace / ".aws-credentials-disabled"),
            "AWS_REGION": self.region,
            "AWS_DEFAULT_REGION": self.region,
            "AWS_PAGER": "",
            "AWS_CLI_AUTO_PROMPT": "off",
        }
        env.update(self.extra_env)
        env.update(self._credentials())
        return env

    def start_background(self, argv: list[str], max_seconds: int) -> subprocess.Popen:
        """Start a long-running helper (ADR 0028) in its own process group."""
        return subprocess.Popen(  # argv is built by the shell tool, not the model
            ["timeout", str(max_seconds), *argv] if shutil.which("timeout") else argv,
            cwd=self.workspace,
            env=self._env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def stop_background(self, proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult:
        start = time.monotonic()
        try:
            proc = subprocess.run(  # argv is validated by parse_and_check
                argv,
                cwd=self.workspace,
                env=self._env(),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            return CommandResult(
                argv, proc.returncode, proc.stdout, proc.stderr, time.monotonic() - start
            )
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
            return CommandResult(argv, -1, out, err, time.monotonic() - start, timed_out=True)


_REDACTED_URL = re.compile(r"https?://\S*=<redacted>")


def redacted_url_hint(stdout: str) -> str | None:
    """A pointer to open_presigned_url when output had a URL's token redacted (ADR 0026)."""
    if _REDACTED_URL.search(stdout):
        return (
            "A URL in this output had its token redacted, so it cannot be opened from "
            "here. To open a sign-in or presigned URL that a command prints, call "
            "open_presigned_url with the same command."
        )
    return None


def _truncate(text: str, limit: int = MAX_OUTPUT_TO_MODEL) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = text[: limit * 2 // 3]
    tail = text[-limit // 3 :]
    return f"{head}\n... [{len(text) - len(head) - len(tail)} characters omitted] ...\n{tail}", True


RUN_CLI_DOC = """Run one command in the test account, as a customer would: {tools}.

        The command runs in your working directory with your customer credentials and
        default region already configured. Shell features (pipes, redirection, &&, $VAR)
        are not supported: pass a single command. To pass JSON or manifests, write them
        with write_file and refer to the file (file://, -f). Placeholders such as
        <account-id> in your command are filled in automatically.

        Time limit: a command is stopped after {limit} seconds and reported as
        timed_out with the output so far.{split}

        Args:
            command: The full command line, starting with one of: {tools}.
            purpose: One sentence on what you expect this command to do and why.
        """


def make_api_tool(
    runner: CommandRunner,
    store: EvidenceStore,
    timeout_seconds: int = 300,
    tools: list[str | dict[str, Any] | CliTool] | None = None,
) -> Any:
    masker = store.masker
    extra = _policies(tools)
    backend_limit = command_limit(runner)
    limit = min(timeout_seconds, backend_limit) if backend_limit else timeout_seconds

    def run_cli(command: str, purpose: str) -> dict[str, Any]:
        try:
            argv = parse_and_check(masker.unmask(command), store.workspace_dir, extra)
        except CommandRejected as e:
            store.record(
                "command",
                f"rejected: {command}",
                data={"command": command, "purpose": purpose, "rejected": str(e)},
            )
            return {"status": "rejected", "reason": str(e)}

        result, error, duration = run_command(runner, argv, limit)
        if result is None:
            error = masker.mask(error or "")
            item = store.record(
                "command",
                f"error: {command}",
                json_data={
                    "command": command,
                    "purpose": purpose,
                    "timeout_seconds": limit,
                    "duration_seconds": duration,
                    "error": error,
                },
                data={"purpose": purpose, "error": error[:300]},
            )
            return {"status": "error", "reason": error, "evidence": item.path}
        stdout = masker.mask(result.stdout)
        stderr = masker.mask(result.stderr)
        item = store.record(
            "command",
            f"exit {result.exit_code}: {command}",
            json_data={
                "command": command,
                "purpose": purpose,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "timeout_seconds": limit,
                "duration_seconds": duration,
                "stdout": stdout,
                "stderr": stderr,
            },
            data={"exit_code": result.exit_code, "purpose": purpose},
        )
        out, out_cut = _truncate(stdout)
        err, err_cut = _truncate(stderr, 3000)
        reply = {
            "status": "timed_out" if result.timed_out else "completed",
            "exit_code": result.exit_code,
            "stdout": out,
            "stderr": err,
            "truncated": out_cut or err_cut,
            "evidence": item.path,
        }
        if hint := redacted_url_hint(stdout):
            reply["hint"] = hint
        return reply

    names = ["aws", *sorted(extra)]
    run_cli.__doc__ = RUN_CLI_DOC.format(
        tools=", ".join(f"`{n}`" for n in names),
        limit=limit,
        split=" Split longer waits (polling, `wait` commands) into several calls."
        if backend_limit
        else "",
    )
    return tool(run_cli)


MAX_WRITE_BYTES = 1_000_000


def _local_writer(store: EvidenceStore) -> Callable[[str, bytes], None]:
    def write(path: str, data: bytes) -> None:
        target = store.workspace_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    return write


def make_file_tool(store: EvidenceStore, writer: Callable[[str, bytes], None] | None = None) -> Any:
    """``writer(path, data)`` stores the file where run_cli runs (local or remote)."""
    write_bytes = writer or _local_writer(store)

    @tool
    def write_file(path: str, content: str) -> dict[str, Any]:
        """Create or overwrite a text file in your working directory, e.g. a file to
        upload or a JSON document to pass with file://. Paths are relative to the
        working directory that run_cli uses.

        Args:
            path: Relative file path, e.g. "hello.txt" or "policies/bucket.json".
            content: Text content of the file.
        """
        workspace = store.workspace_dir
        if Path(path).is_absolute() or not _inside(path, workspace):
            return {"status": "rejected", "reason": "path must be inside the working directory"}
        data = store.masker.unmask(content).encode()
        if len(data) > MAX_WRITE_BYTES:
            return {"status": "rejected", "reason": f"content exceeds {MAX_WRITE_BYTES} bytes"}
        try:
            write_bytes(path, data)
        except OSError as e:
            return {"status": "error", "reason": str(e)}
        store.record(
            "command",
            f"write_file {path} ({len(data)} bytes)",
            text=content,
            data={"tool": "write_file", "path": path, "bytes": len(data)},
        )
        return {"status": "written", "path": path, "bytes": len(data)}

    return write_file
