"""Sign the browser in as an IAM Identity Center user (ADR 0030).

Some product UIs accept only IAM Identity Center (IdC) users, not the IAM role that
``sign_in_to_console`` (D11) uses: SageMaker Unified Studio, Amazon Managed Grafana, and
others. A test user's user name, password, and TOTP secret are kept in Secrets Manager in
the test account (outside the repo, D13). The harness reads them when the run starts,
registers the password and secret with the masker at once (so no command output, page,
or screenshot can show them), and fills the sign-in form itself: user name, password, and
a TOTP code it computes. The model sees only the page reached at the end.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from strands import tool

from customer_agent_lab.domains import host_allowed
from customer_agent_lab.evidence import EvidenceStore

DEFAULT_SIGN_IN_HOSTS = ("signin.aws", "awsapps.com")
MAX_STEPS = 8
TOTP_PERIOD = 30
# Enter a code only with this much of its period left, so it is still valid on arrival.
MIN_CODE_SECONDS_LEFT = 5

_MFA_RE = re.compile(r"mfa|otp|totp|one[- ]?time|verification|authenticat|\bcode\b", re.I)
_USER_RE = re.compile(r"user|email|login|name", re.I)


def totp(secret_b32: str, at: float, digits: int = 6, period: int = TOTP_PERIOD) -> str:
    """RFC 6238 TOTP (HMAC-SHA1), the codes authenticator apps show."""
    key = base64.b32decode(_normalize_secret(secret_b32), casefold=True)
    counter = struct.pack(">Q", int(at // period))
    mac = hmac.new(key, counter, hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def _normalize_secret(secret: str) -> str:
    s = re.sub(r"[\s-]", "", secret).upper()
    return s + "=" * (-len(s) % 8)


@dataclass(frozen=True)
class IdcUser:
    username: str
    password: str
    totp_secret: str

    @classmethod
    def from_secret(cls, secret_string: str) -> IdcUser:
        try:
            data = json.loads(secret_string)
            user = cls(data["username"], data["password"], data["totp_secret"])
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(
                "the secret must be JSON with username, password, and totp_secret"
            ) from e
        try:
            totp(user.totp_secret, 0)
        except Exception as e:
            raise ValueError("totp_secret is not a base32 TOTP secret") from e
        return user


def load_user(session: Any, secret_id: str, region: str) -> IdcUser:
    """Read the test user from Secrets Manager with the harness's test-account session."""
    client = session.client("secretsmanager", region_name=region)
    return IdcUser.from_secret(client.get_secret_value(SecretId=secret_id)["SecretString"])


def classify(inputs: list[dict[str, Any]], text: str) -> list[tuple[str, int]]:
    """Which fields to fill on this page: [(what, input index)], in order."""
    password = [i for i in inputs if i["type"] == "password"]
    others = [i for i in inputs if i["type"] != "password"]

    def describes(i: dict[str, Any], pattern: re.Pattern[str]) -> bool:
        return bool(pattern.search(" ".join(str(i.get(k, "")) for k in ("name", "id", "label"))))

    if password:
        steps = [
            ("username", i["index"])
            for i in others
            if not i.get("filled") and describes(i, _USER_RE) and not describes(i, _MFA_RE)
        ][:1]
        return [*steps, ("password", password[0]["index"])]
    mfa = [
        i
        for i in others
        if i.get("autocomplete") == "one-time-code"
        or i.get("inputmode") == "numeric"
        or describes(i, _MFA_RE)
    ]
    if mfa or (others and len(others) == 1 and _MFA_RE.search(text)):
        return [("mfa", (mfa or others)[0]["index"])]
    users = [i for i in others if describes(i, _USER_RE)] or others[:1]
    return [("username", users[0]["index"])] if users else []


def make_idc_signin_tool(
    browser: Any,
    store: EvidenceStore,
    user: IdcUser,
    sign_in_hosts: list[str] | tuple[str, ...] = DEFAULT_SIGN_IN_HOSTS,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    masker = store.masker
    # From now on nothing can show them: command output, pages, screenshots, evidence.
    masker.add(user.password, "<idc-password>")
    masker.add(user.totp_secret, "<idc-totp-secret>")
    last_code: list[str] = []

    def code() -> str:
        now = clock()
        left = TOTP_PERIOD - now % TOTP_PERIOD
        if left < MIN_CODE_SECONDS_LEFT:
            sleep(left + 0.5)
            now = clock()
        c = totp(user.totp_secret, now)
        if last_code and last_code[-1] == c:  # a code is accepted once: wait for the next
            sleep(TOTP_PERIOD - now % TOTP_PERIOD + 0.5)
            c = totp(user.totp_secret, clock())
        last_code.append(c)
        return c

    def on_sign_in_page(url: str) -> bool:
        return host_allowed(urlsplit(url).hostname or "", list(sign_in_hosts))

    def safe(state: dict[str, Any]) -> dict[str, Any]:
        text = masker.mask(json.dumps(state, default=str))
        for c in last_code:  # only here: six digits are too common to mask everywhere
            text = text.replace(c, "<totp-code>")
        return json.loads(text)

    def finish(
        status: str,
        start_url: str,
        purpose: str,
        state: dict[str, Any],
        steps: list[str],
        reason: str = "",
    ) -> dict[str, Any]:
        state = safe(state)
        shot = None
        if status == "signed_in":
            try:
                shot = store.record(
                    "screenshot",
                    "after Identity Center sign-in",
                    binary=browser.screenshot(),
                    suffix=".png",
                ).path
            except Exception:
                shot = None
        item = store.record(
            "browser",
            f"Identity Center sign-in: {status}",
            json_data={
                "start_url": start_url,
                "purpose": purpose,
                "status": status,
                "steps": steps,
                "final_url": state.get("url", ""),
                "title": state.get("title", ""),
                **({"reason": reason} if reason else {}),
                "screenshot": shot,
            },
            data={"status": status, "final_url": state.get("url", "")},
        )
        out = {
            "status": status,
            "url": state.get("url", ""),
            "title": state.get("title", ""),
            "steps": steps,
            "screenshot": shot,
            "evidence": item.path,
        }
        if reason:
            out["reason"] = masker.mask(reason)
        return out

    @tool
    def sign_in_as_identity_center_user(start_url: str, purpose: str) -> dict[str, Any]:
        """Open a product page that asks for an IAM Identity Center sign-in (for example a
        SageMaker Unified Studio or Amazon Managed Grafana URL, or the AWS access portal)
        and sign in as the test's Identity Center user. The harness enters the user name,
        password, and MFA code; you never see them. Afterwards, use_browser works on the
        page it reached. Call it again if the product asks you to sign in again.

        Args:
            start_url: The https URL the guide has the user open.
            purpose: One sentence on what you will do after signing in.
        """
        state = browser.goto(start_url)
        steps: list[str] = []
        if "error" in state:
            return finish("error", start_url, purpose, state, steps, state["error"])
        for _ in range(MAX_STEPS):
            form = browser.form_inputs()
            if "error" in form:
                return finish("error", start_url, purpose, form, steps, form["error"])
            if not on_sign_in_page(form.get("url", "")):
                # Off the sign-in pages: on the product (or already signed in). Never type
                # into the product's own forms.
                return finish("signed_in", start_url, purpose, form, steps)
            todo = classify(form.get("inputs", []), form.get("text", ""))
            if not todo:
                return finish(
                    "needs_attention",
                    start_url,
                    purpose,
                    form,
                    steps,
                    "the sign-in page asks for something the harness cannot enter "
                    "(for example a new password or MFA registration): "
                    + form.get("text", "")[:300],
                )
            kinds = [k for k, _ in todo]
            if steps[-len(kinds) :] == kinds and steps.count(kinds[-1]) >= 2:
                return finish(
                    "failed",
                    start_url,
                    purpose,
                    form,
                    steps,
                    f"the {kinds[-1]} step repeated; the page says: " + form.get("text", "")[:300],
                )
            for n, (what, index) in enumerate(todo):
                value = {"username": user.username, "password": user.password}.get(what) or code()
                state = browser.fill_input(index, value, submit=n == len(todo) - 1)
                steps.append(what)
                if "error" in state:
                    return finish("error", start_url, purpose, state, steps, state["error"])
        return finish(
            "failed", start_url, purpose, browser.form_inputs(), steps, "too many sign-in steps"
        )

    return sign_in_as_identity_center_user
