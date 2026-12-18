"""AgentCore backends for the Customer Agent's tools (M3).

- :class:`CodeInterpreterRunner` runs policy-checked CLI commands in an AgentCore Code
  Interpreter session. By default they run with the custom code interpreter's execution
  role (same-account customer role). With ``credentials`` (cross-account, ADR 0007) the
  runner passes temporary credentials as environment variables of each command; they
  never reach the model or evidence.
- :class:`AgentCoreBrowser` drives an AgentCore Browser session with Playwright over CDP.
  The domain allowlist (route interception) and masking work exactly as in the local backend.
"""

from __future__ import annotations

import contextlib
import shlex
import time
from collections.abc import Callable
from typing import Any

from customer_agent_lab.tools.api_exec import CommandResult
from customer_agent_lab.tools.browser import ACTION_TIMEOUT_MS, PlaywrightBrowser
from customer_agent_lab.tools.sandbox_tools import (
    TOOLS_DIR,
    AwsCli,
    CliTool,
    aws_cli_install_script,
    install_script,
    resolve_tools,
)

DEFAULT_BROWSER_ID = "aws.browser.v1"
# How long the data-plane client waits for an InvokeCodeInterpreter response (the SDK,
# bedrock-agentcore 1.30, sets read_timeout=300). A command that runs longer fails the
# call with a read timeout. The SDK's client leaves botocore's standard retries on, which
# sent the command again and ran it again (#51, #58), so the runner sends the agent's
# commands through a client that makes one attempt (:func:`single_attempt_client`,
# ADR 0022). Everything else (session start/stop, writeFiles, installs) keeps the SDK's.
SDK_READ_TIMEOUT_SECONDS = 300
# Where target.service_models go in the sandbox, relative to its working directory (#28).
SERVICE_MODELS_DIR = ".cal-service-models"


def build_shell_command(
    argv: list[str],
    region: str,
    timeout_seconds: int,
    extra_env: dict[str, str] | None = None,
    path_prefix: str | None = None,
) -> str:
    """Quote a validated argv into one shell command with region/pager settings.

    Every element is quoted, so the shell sees exactly argv: no expansion, no chaining.
    The result may contain credentials (``extra_env``): never log or record it.
    """
    env = ["env", f"AWS_REGION={region}", f"AWS_DEFAULT_REGION={region}", "AWS_PAGER="]
    if path_prefix:
        env.append(f"PATH={path_prefix}:/usr/local/bin:/usr/bin:/bin")
    env += [f"{k}={v}" for k, v in (extra_env or {}).items()]
    return shlex.join([*env, "timeout", str(timeout_seconds), *argv])


# NAT gateways drop idle TCP connections after 350 seconds. A pooled connection reused
# after that fails with ConnectionClosedError, and the command is not retried (#58), so
# the client is rebuilt (new connections) after a shorter idle gap (#62).
IDLE_RECONNECT_SECONDS = 300


def single_attempt_client(sdk_client: Any, session: Any) -> Any:
    """A data-plane client like the SDK's, from the same boto3 session, region, endpoint,
    and user agent, but with one attempt per call (#58).

    ``executeCommand`` is not idempotent: a retry after a read timeout runs the command
    again. botocore's ``max_attempts`` counts retries, so ``total_max_attempts=1`` is the
    setting for "no retries".
    """
    from botocore.config import Config

    meta = sdk_client.meta
    config = Config(
        read_timeout=SDK_READ_TIMEOUT_SECONDS,
        retries={"total_max_attempts": 1, "mode": "standard"},
        user_agent_extra=getattr(meta.config, "user_agent_extra", None),
    )
    return session.client(
        "bedrock-agentcore",
        region_name=meta.region_name,
        endpoint_url=meta.endpoint_url,
        config=config,
    )


def task_of(response: dict[str, Any]) -> str | None:
    """The task ID in a startCommandExecution response stream (``taskId``)."""
    for event in response.get("stream", []):
        structured = (event.get("result") or {}).get("structuredContent") or {}
        if structured.get("taskId"):
            return str(structured["taskId"])
    return None


def parse_command_result(response: dict[str, Any]) -> tuple[str, str, int | None]:
    """Extract (stdout, stderr, exit_code) from an InvokeCodeInterpreter response stream."""
    stdout, stderr, exit_code = [], [], None
    for event in response.get("stream", []):
        result = event.get("result")
        if not result:
            continue
        structured = result.get("structuredContent") or {}
        if structured:
            stdout.append(structured.get("stdout", "") or "")
            stderr.append(structured.get("stderr", "") or "")
            if structured.get("exitCode") is not None:
                exit_code = int(structured["exitCode"])
        else:
            text = "".join(c.get("text", "") for c in result.get("content", []))
            (stderr if result.get("isError") else stdout).append(text)
            if result.get("isError") and exit_code is None:
                exit_code = 1
    return "".join(stdout), "".join(stderr), exit_code


class CodeInterpreterRunner:
    """CommandRunner and file writer backed by one Code Interpreter session per run."""

    def __init__(
        self,
        identifier: str,
        region: str,
        command_region: str,
        session_timeout_seconds: int = 3600,
        client: Any = None,
        credentials: Callable[[], dict[str, str]] | None = None,
        cli_tools: list[str | CliTool] | None = None,
        extra_env: dict[str, str] | None = None,
        service_models: dict[str, bytes] | None = None,
        files: dict[str, bytes] | None = None,
        aws_cli: AwsCli | None = None,
        command_client: Any = None,
        command_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        if client is None:
            import boto3
            from bedrock_agentcore.tools.code_interpreter_client import CodeInterpreter

            session = boto3.Session()
            client = CodeInterpreter(region, session=session)
            if command_client is None:
                sdk = client.data_plane_client
                command_client_factory = lambda: single_attempt_client(sdk, session)  # noqa: E731
                command_client = command_client_factory()
        self.client = client
        # Data-plane client for run()'s executeCommand calls, one attempt each (#58). None
        # (a test's fake client): commands go through client.invoke like everything else.
        self.command_client = command_client
        # Rebuilds command_client after a long idle gap, so a pooled connection that the
        # network dropped meanwhile is not reused (#62). None: never rebuilt.
        self.command_client_factory = command_client_factory
        self._last_command_at: float | None = None
        self.identifier = identifier
        self.command_region = command_region
        self.session_timeout_seconds = session_timeout_seconds
        self.credentials = credentials
        self.extra_env = dict(extra_env or {})
        self.service_models = service_models or {}
        self.files = files or {}  # written into the working directory at start
        self.cli_tools = resolve_tools(cli_tools)
        self.aws_cli = aws_cli  # target.aws_cli (ADR 0021); None: the sandbox's own CLI
        self._started = False

    def _ensure(self) -> None:
        if not self._started:
            self.client.start(
                identifier=self.identifier,
                name="customer-agent-lab",
                session_timeout_seconds=self.session_timeout_seconds,
            )
            self._started = True
            if self.aws_cli:
                self._install_aws_cli()
            if self.cli_tools:
                self._install_tools()
            if self.service_models:
                self._install_service_models()
            for path, data in self.files.items():
                self._write(path, data)

    def _install_tools(self) -> None:
        script = install_script(self.cli_tools)
        response = self.client.invoke(
            "executeCommand", {"command": shlex.join(["bash", "-c", script])}
        )
        _, stderr, exit_code = parse_command_result(response)
        if exit_code != 0:
            names = ", ".join(t.name for t in self.cli_tools)
            raise RuntimeError(f"installing {names} failed: {stderr[-300:]}")

    def _install_aws_cli(self) -> None:
        assert self.aws_cli is not None
        script = aws_cli_install_script(self.aws_cli)
        response = self.client.invoke(
            "executeCommand", {"command": shlex.join(["bash", "-c", script])}
        )
        _, stderr, exit_code = parse_command_result(response)
        if exit_code != 0:
            raise RuntimeError(f"installing AWS CLI {self.aws_cli.version} failed: {stderr[-300:]}")

    @property
    def _path_prefix(self) -> str | None:
        return TOOLS_DIR if self.cli_tools or self.aws_cli else None

    def _install_service_models(self) -> None:
        """Write target.service_models into the sandbox and point AWS_DATA_PATH at them
        (#28). writeFiles paths are relative to the session's working directory."""
        for rel, data in self.service_models.items():
            self._write(f"{SERVICE_MODELS_DIR}/{rel}", data)
        response = self.client.invoke("executeCommand", {"command": "pwd"})
        stdout, stderr, exit_code = parse_command_result(response)
        cwd = stdout.strip()
        if exit_code != 0 or not cwd.startswith("/"):
            raise RuntimeError(f"could not locate the service models: {stderr[-300:]}")
        self.extra_env["AWS_DATA_PATH"] = f"{cwd}/{SERVICE_MODELS_DIR}"

    @property
    def max_call_seconds(self) -> float:
        """How long one command may run before the client gives up on its response: the
        data-plane client's read timeout. ``run_cli``, ``run_script``, and
        ``run_on_nodes`` keep their commands below it (#51, #58)."""
        dp = self.command_client or getattr(self.client, "data_plane_client", None)
        config = getattr(getattr(dp, "meta", None), "config", None)
        read_timeout = getattr(config, "read_timeout", None)
        if isinstance(read_timeout, int | float) and not isinstance(read_timeout, bool):
            return float(read_timeout)
        return float(SDK_READ_TIMEOUT_SECONDS)

    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult:
        self._ensure()
        command = build_shell_command(
            argv,
            self.command_region,
            timeout_seconds,
            extra_env={**self.extra_env, **(self.credentials() if self.credentials else {})}
            or None,
            path_prefix=self._path_prefix,
        )
        start = time.monotonic()
        response = self._execute(command)
        stdout, stderr, exit_code = parse_command_result(response)
        timed_out = exit_code == 124  # exit status of `timeout` on expiry
        return CommandResult(
            argv,
            exit_code if exit_code is not None else -1,
            stdout,
            stderr,
            time.monotonic() - start,
            timed_out=timed_out,
        )

    def _execute(self, command: str) -> dict[str, Any]:
        """executeCommand for the agent's commands: the request the SDK's ``invoke``
        builds, sent through the single-attempt client, so a read timeout raises instead
        of running the command again."""
        if self.command_client is None:
            return self.client.invoke("executeCommand", {"command": command})
        now = time.monotonic()
        idle = None if self._last_command_at is None else now - self._last_command_at
        self._last_command_at = now
        if self.command_client_factory and idle is not None and idle > IDLE_RECONNECT_SECONDS:
            self.command_client = self.command_client_factory()
        return self.command_client.invoke_code_interpreter(
            codeInterpreterIdentifier=self.client.identifier,
            sessionId=self.client.session_id,
            name="executeCommand",
            arguments={"command": command},
        )

    def start_background(self, argv: list[str], max_seconds: int) -> str:
        """Start a long-running command as an asynchronous task of the session
        (``startCommandExecution``; ADR 0028). Returns the task ID."""
        self._ensure()
        command = build_shell_command(
            argv,
            self.command_region,
            max_seconds,
            extra_env={**self.extra_env, **(self.credentials() if self.credentials else {})}
            or None,
            path_prefix=self._path_prefix,
        )
        response = self.client.invoke("startCommandExecution", {"command": command})
        task_id = task_of(response)
        if not task_id:
            _, stderr, _ = parse_command_result(response)
            raise RuntimeError(f"the sandbox did not start the command: {stderr[-300:]}")
        return task_id

    def stop_background(self, task_id: str) -> None:
        with contextlib.suppress(Exception):  # the task may have ended already
            self.client.invoke("stopTask", {"taskId": task_id})

    def write_file(self, path: str, data: bytes) -> None:
        self._ensure()
        self._write(path, data)

    def _write(self, path: str, data: bytes) -> None:
        try:
            content: dict[str, Any] = {"path": path, "text": data.decode("utf-8")}
        except UnicodeDecodeError:
            content = {"path": path, "blob": data}
        response = self.client.invoke("writeFiles", {"content": [content]})
        for event in response.get("stream", []):
            if event.get("result", {}).get("isError"):
                raise OSError(f"writeFiles failed for {path}: {event['result']}")

    def close(self) -> None:
        if self._started:
            self.client.stop()
            self._started = False


class AgentCoreBrowser(PlaywrightBrowser):
    """PlaywrightBrowser whose page lives in an AgentCore Browser session (CDP)."""

    def __init__(
        self,
        allowed_domains: list[str],
        region: str,
        identifier: str = DEFAULT_BROWSER_ID,
        session_timeout_seconds: int = 3600,
        **kwargs: Any,
    ) -> None:
        super().__init__(allowed_domains, headless=True, video_dir=None, **kwargs)
        self.region = region
        self.identifier = identifier
        self.session_timeout_seconds = session_timeout_seconds
        self._client: Any = None

    def _ensure(self) -> Any:
        if self._page is None:
            from bedrock_agentcore.tools.browser_client import BrowserClient
            from playwright.sync_api import sync_playwright

            self._client = BrowserClient(self.region)
            self._client.start(
                identifier=self.identifier,
                name="customer-agent-lab",
                session_timeout_seconds=self.session_timeout_seconds,
                viewport={"width": 1280, "height": 800},
            )
            ws_url, headers = self._client.generate_ws_headers()
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(ws_url, headers=headers)
            self._context = (
                self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
            )
            self._context.set_default_timeout(ACTION_TIMEOUT_MS)
            self._context.route("**/*", self._route)
            pages = self._context.pages
            self._page = pages[0] if pages else self._context.new_page()
        return self._page

    def _discard(self) -> None:
        super()._discard()
        if self._client is not None:  # end the dead AgentCore Browser session too (#64)
            with contextlib.suppress(Exception):
                self._client.stop()
            self._client = None

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._client is not None:
                self._client.stop()
                self._client = None
