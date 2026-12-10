"""Console sign-in URL (D11): assume the customer role and build a federation login URL.

The returned URL is a bearer secret valid for 15 minutes. This handler never logs it. The
role is fixed by the CAL_CUSTOMER_ROLE_ARN environment variable (callers cannot choose it).

Lambda event: {"run_id": "...", "destination"?: "https://<region>.console.aws.amazon.com/..."}
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from typing import Any

FEDERATION_URL = "https://signin.aws.amazon.com/federation"
ISSUER = "customer-agent-lab"
RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")
DESTINATION_RE = re.compile(r"^https://([a-z0-9-]+\.)*console\.aws\.amazon\.com(/[^\s]*)?$")
LOGIN_URL_TTL_SECONDS = 900


def validate(run_id: Any, destination: Any) -> tuple[str, str]:
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
        raise ValueError("invalid run_id")
    if destination is None:
        destination = "https://console.aws.amazon.com/"
    if not isinstance(destination, str) or not DESTINATION_RE.match(destination):
        raise ValueError("destination must be an https://*.console.aws.amazon.com URL")
    return run_id, destination


def get_signin_token(credentials: dict[str, str], opener: Any = urllib.request.urlopen) -> str:
    """Exchange temporary credentials for a sign-in token (POST keeps them out of URLs).

    No SessionDuration: our credentials come from role chaining (ADR 0006).
    """
    session = json.dumps(
        {
            "sessionId": credentials["AccessKeyId"],
            "sessionKey": credentials["SecretAccessKey"],
            "sessionToken": credentials["SessionToken"],
        }
    )
    body = urllib.parse.urlencode({"Action": "getSigninToken", "Session": session}).encode()
    req = urllib.request.Request(FEDERATION_URL, data=body, method="POST")
    with opener(req, timeout=15) as resp:
        return json.loads(resp.read())["SigninToken"]


def login_url(token: str, destination: str) -> str:
    query = urllib.parse.urlencode(
        {"Action": "login", "Issuer": ISSUER, "Destination": destination, "SigninToken": token}
    )
    return f"{FEDERATION_URL}?{query}"


def build(sts: Any, role_arn: str, run_id: str, destination: str, opener: Any = None) -> dict:
    creds = sts.assume_role(RoleArn=role_arn, RoleSessionName=f"cal-{run_id}")["Credentials"]
    token = get_signin_token(creds, opener or urllib.request.urlopen)
    return {"login_url": login_url(token, destination), "expires_in_seconds": LOGIN_URL_TTL_SECONDS}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    try:
        run_id, destination = validate(event.get("run_id"), event.get("destination"))
    except ValueError as e:
        return {"error": str(e)}
    return build(boto3.client("sts"), os.environ["CAL_CUSTOMER_ROLE_ARN"], run_id, destination)
