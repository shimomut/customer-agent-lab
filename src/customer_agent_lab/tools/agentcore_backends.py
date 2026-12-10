"""AgentCore backends for the Customer Agent's tools (M3).

- :class:`CodeInterpreterRunner` runs policy-checked AWS CLI commands in an AgentCore
  Code Interpreter session. Commands run with the custom code interpreter's execution role
  (the customer-equivalent role); no credentials pass through this process or the model.
- :class:`AgentCoreBrowser` drives an AgentCore Browser session with Playwright over CDP.
  The domain allowlist (route interception) and masking work exactly as in the local backend.
"""

from __future__ import annotations

import shlex
import time
from typing import Any

from customer_agent_lab.tools.api_exec import CommandResult
from customer_agent_lab.tools.browser import ACTION_TIMEOUT_MS, PlaywrightBrowser

DEFAULT_BROWSER_ID = "aws.browser.v1"


def build_shell_command(argv: list[str], region: str, timeout_seconds: int) -> str:
    """Quote a validated argv into one shell command with region/pager settings.

    Every element is quoted, so the shell sees exactly argv: no expansion, no chaining.
    """
    env = ["env", f"AWS_REGION={region}", f"AWS_DEFAULT_REGION={region}", "AWS_PAGER="]
    return shlex.join([*env, "timeout", str(timeout_seconds), *argv])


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
    ) -> None:
        if client is None:
            from bedrock_agentcore.tools.code_interpreter_client import CodeInterpreter

            client = CodeInterpreter(region)
        self.client = client
        self.identifier = identifier
        self.command_region = command_region
        self.session_timeout_seconds = session_timeout_seconds
        self._started = False

    def _ensure(self) -> None:
        if not self._started:
            self.client.start(
                identifier=self.identifier,
                name="customer-agent-lab",
                session_timeout_seconds=self.session_timeout_seconds,
            )
            self._started = True

    def run(self, argv: list[str], timeout_seconds: int) -> CommandResult:
        self._ensure()
        command = build_shell_command(argv, self.command_region, timeout_seconds)
        start = time.monotonic()
        response = self.client.invoke("executeCommand", {"command": command})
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

    def write_file(self, path: str, data: bytes) -> None:
        self._ensure()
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

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._client is not None:
                self._client.stop()
                self._client = None
