"""Console sign-in tool (D11): sign the browser in to the AWS Management Console as the
customer role, without the login URL ever reaching the model or the evidence.

The login URL is a bearer secret (valid 15 minutes). It is produced by a
:class:`SigninProvider`, opened directly in the browser backend, and dropped. Anything
that might echo it (errors, page URLs) passes through the masker, which redacts
``SigninToken=`` values (and other presigned URL tokens and signatures).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Protocol

from strands import tool

from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.lambdas import signin_url


class SigninProvider(Protocol):
    def login_url(self, run_id: str, destination: str) -> str: ...


class LambdaSigninProvider:
    """Asks the platform's sign-in Lambda (it assumes the customer role)."""

    def __init__(self, function_name: str, region: str, client: Any = None) -> None:
        self.function_name = function_name
        if client is None:
            import boto3

            client = boto3.client("lambda", region_name=region)
        self.client = client

    def login_url(self, run_id: str, destination: str) -> str:
        resp = self.client.invoke(
            FunctionName=self.function_name,
            Payload=json.dumps({"run_id": run_id, "destination": destination}).encode(),
        )
        data = json.loads(resp["Payload"].read() or b"{}")
        if resp.get("FunctionError") or "login_url" not in data:
            # Never include the payload verbatim beyond the error field.
            raise RuntimeError(f"sign-in function failed: {data.get('error') or 'unknown error'}")
        return data["login_url"]


class CredentialsSigninProvider:
    """Builds the URL from temporary credentials the runner already holds (local backend)."""

    def __init__(self, credentials: Callable[[], dict[str, str]]) -> None:
        self.credentials = credentials

    def login_url(self, run_id: str, destination: str) -> str:
        run_id, destination = signin_url.validate(run_id, destination)
        env = self.credentials()
        if "AWS_SESSION_TOKEN" not in env:
            raise RuntimeError("console sign-in needs temporary credentials (a role session)")
        token = signin_url.get_signin_token(
            {
                "AccessKeyId": env["AWS_ACCESS_KEY_ID"],
                "SecretAccessKey": env["AWS_SECRET_ACCESS_KEY"],
                "SessionToken": env["AWS_SESSION_TOKEN"],
            }
        )
        return signin_url.login_url(token, destination)


def default_destination(region: str) -> str:
    return f"https://{region}.console.aws.amazon.com/console/home?region={region}"


def make_console_tool(
    provider: SigninProvider, browser: Any, store: EvidenceStore, run_id: str, region: str
) -> Any:
    masker = store.masker

    @tool
    def sign_in_to_console(destination: str = "") -> dict[str, Any]:
        """Sign the browser in to the AWS Management Console with your customer
        credentials. Afterwards, use_browser can work in the console. The session lasts
        about an hour; call this again if the console asks you to sign in.

        Args:
            destination: Optional console URL to land on (https://...console.aws.amazon.com/...).
                Defaults to the console home page in your region.
        """
        dest = destination or default_destination(region)
        try:
            state = browser.goto(provider.login_url(run_id, dest))
        except Exception as e:  # report, but never with the URL
            state = {"error": f"sign-in failed: {type(e).__name__}: {masker.mask(str(e))[:300]}"}
        state = json.loads(masker.mask(json.dumps(state, default=str)))
        shot = None
        if "error" not in state:
            try:
                shot = store.record(
                    "screenshot",
                    "after console sign-in",
                    binary=browser.screenshot(),
                    suffix=".png",
                ).path
            except Exception:
                shot = None
        status = "error" if "error" in state else "signed_in"
        item = store.record(
            "browser",
            f"console sign-in: {status}",
            json_data={"destination": dest, "status": status, "state": state, "screenshot": shot},
            data={"status": status, "final_url": state.get("url", "")},
        )
        return {
            "status": status,
            "url": state.get("url", ""),
            "title": state.get("title", ""),
            **({"error": state["error"]} if "error" in state else {}),
            "screenshot": shot,
            "evidence": item.path,
        }

    return sign_in_to_console
