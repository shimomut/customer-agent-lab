"""Open CLI-generated sign-in URLs in the browser without exposing them (ADR 0026).

Customers often get a bearer URL from the CLI and open it: ``aws sagemaker
create-presigned-domain-url`` (Studio) and similar. The masker redacts these URLs' tokens
(#71), so the agent cannot copy them from ``run_cli`` output. ``open_presigned_url`` runs
the command itself, reads the URL from its JSON output, opens it in the browser backend,
and returns only the page it reached. Like ``sign_in_to_console`` (D11), the URL never
reaches the model or the evidence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from strands import tool

from customer_agent_lab.domains import host_allowed
from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.api_exec import (
    GLOBAL_VALUE_OPTIONS,
    CommandRejected,
    CommandRunner,
    command_limit,
    parse_and_check,
    run_command,
)


@dataclass(frozen=True)
class PresignCommand:
    """A command that prints a URL: its leading words and where the URL is in its JSON."""

    words: tuple[str, ...]
    url_field: str

    @property
    def command(self) -> str:
        return " ".join(self.words)


BUILT_IN = (
    PresignCommand(("aws", "sagemaker", "create-presigned-domain-url"), "AuthorizedUrl"),
    PresignCommand(("aws", "sagemaker", "create-presigned-mlflow-app-url"), "AuthorizedUrl"),
    PresignCommand(
        ("aws", "sagemaker", "create-presigned-mlflow-tracking-server-url"), "AuthorizedUrl"
    ),
    PresignCommand(("aws", "sagemaker", "create-presigned-notebook-instance-url"), "AuthorizedUrl"),
    PresignCommand(("aws", "sagemaker", "create-partner-app-presigned-url"), "Url"),
)

# Options that would change the JSON output the harness reads the URL from.
_OUTPUT_OPTIONS = ("--query", "--output")
URL_PLACEHOLDER = "<presigned-url>"


def presign_commands(specs: list[dict[str, str]] | None) -> list[PresignCommand]:
    """The built-in commands plus a product's ``target.presigned_url_commands``."""
    extra = [PresignCommand(tuple(s["command"].split()), s["url_field"]) for s in specs or []]
    return [*extra, *BUILT_IN]


def match(argv: list[str], commands: list[PresignCommand]) -> PresignCommand | None:
    """The command whose words start ``argv``. In the AWS CLI, global options (``--region
    us-east-1``) may come between ``aws`` and the service; they are skipped."""
    words = [argv[0]]
    i = 1
    while i < len(argv) and len(words) < max((len(c.words) for c in commands), default=0):
        arg = argv[i]
        if arg.startswith("-"):
            i += 2 if arg in GLOBAL_VALUE_OPTIONS and "=" not in arg else 1
            continue
        words.append(arg)
        i += 1
    for c in commands:
        if tuple(words[: len(c.words)]) == c.words:
            return c
    return None


def extract_url(stdout: str, url_field: str) -> str:
    """The URL at ``url_field`` (dot-separated keys) in the command's JSON output."""
    try:
        value: Any = json.loads(stdout)
    except ValueError as e:
        raise ValueError("the command's output is not JSON") from e
    for key in url_field.split("."):
        if not isinstance(value, dict) or key not in value:
            raise ValueError(f"the command's output has no {url_field}")
        value = value[key]
    if not isinstance(value, str) or not value.startswith("https://"):
        raise ValueError(f"{url_field} in the command's output is not an https:// URL")
    return value


def make_presigned_url_tool(
    runner: CommandRunner,
    browser: Any,
    store: EvidenceStore,
    allowed_domains: list[str],
    commands: list[PresignCommand],
    cli_tools: Any = (),
    timeout_seconds: int = 120,
) -> Any:
    masker = store.masker
    backend_limit = command_limit(runner)
    limit = min(timeout_seconds, backend_limit) if backend_limit else timeout_seconds

    def record(command: str, purpose: str, status: str, **details: Any) -> Any:
        return store.record(
            "browser",
            f"open presigned URL: {status}: {command}",
            json_data={"command": command, "purpose": purpose, "status": status, **details},
            data={"status": status, "purpose": purpose},
        )

    def fail(command: str, purpose: str, status: str, reason: str, **details: Any) -> dict:
        item = record(command, purpose, status, reason=reason, **details)
        return {"status": status, "reason": reason, "evidence": item.path}

    def open_presigned_url(command: str, purpose: str) -> dict[str, Any]:
        try:
            argv = parse_and_check(masker.unmask(command), store.workspace_dir, cli_tools)
        except CommandRejected as e:
            return fail(command, purpose, "rejected", str(e))
        found = match(argv, commands)
        if found is None:
            known = ", ".join(c.command for c in commands)
            return fail(
                command,
                purpose,
                "rejected",
                f"not a known sign-in URL command (known: {known}). A test can add commands "
                "in target.presigned_url_commands.",
            )
        if any(a.split("=", 1)[0] in _OUTPUT_OPTIONS for a in argv):
            return fail(command, purpose, "rejected", "leave out --query and --output")
        if argv[0] == "aws":
            argv = [*argv, "--output", "json"]
        result, error, duration = run_command(runner, argv, limit)
        if result is None or result.exit_code != 0 or result.timed_out:
            stderr = masker.mask(error or (result.stderr if result else ""))[-2000:]
            status = "timed_out" if result is not None and result.timed_out else "error"
            exit_code = result.exit_code if result is not None else None
            return fail(
                command,
                purpose,
                status,
                stderr or "the command failed",
                exit_code=exit_code,
                duration_seconds=duration,
            )
        try:
            url = extract_url(result.stdout, found.url_field)
        except ValueError as e:
            return fail(command, purpose, "error", str(e), exit_code=0)
        host = urlsplit(url).hostname or ""
        if not host_allowed(host, allowed_domains):
            return fail(
                command,
                purpose,
                "rejected",
                f"the URL's host {host} is not in allowed_domains; the test must allow it",
                host=host,
            )
        try:
            state = browser.goto(url)
        except Exception as e:  # report, but never with the URL
            state = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
        # The URL reached the browser only; scrub it from anything the page returned.
        state = json.loads(
            masker.mask(json.dumps(state, default=str).replace(url, URL_PLACEHOLDER))
        )
        if "error" in state:
            return fail(command, purpose, "error", f"opening the URL failed: {state['error']}")
        shot = None
        try:
            shot = store.record(
                "screenshot",
                f"after opening {found.command}",
                binary=browser.screenshot(),
                suffix=".png",
            ).path
        except Exception:
            shot = None
        item = record(
            command,
            purpose,
            "opened",
            host=host,
            final_url=state.get("url", ""),
            title=state.get("title", ""),
            screenshot=shot,
            duration_seconds=duration,
        )
        return {
            "status": "opened",
            "url": state.get("url", ""),
            "title": state.get("title", ""),
            "screenshot": shot,
            "evidence": item.path,
        }

    open_presigned_url.__doc__ = f"""Run a command that prints a sign-in or presigned URL and
        open that URL in the browser, as a customer who runs the command and pastes the URL
        would. You never see the URL itself (it is a secret); afterwards, use_browser
        works on the page it opened.

        Known commands: {", ".join(c.command for c in commands)}.
        The command runs like run_cli (same rules and credentials); leave out --query and
        --output.

        Args:
            command: The full command line, as the guide gives it.
            purpose: One sentence on what you expect to open and why.
        """
    return tool(open_presigned_url)
