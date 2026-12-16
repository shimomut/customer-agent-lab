"""Endpoint overrides for the service under test (``target.endpoint_overrides``, #26).

Tests of features before launch may point a service at a non-public endpoint. The
override applies only to clients that act in the test account: the agent's CLI and
fault scripts get ``AWS_ENDPOINT_URL_<SERVICE>`` variables, and the harness's boto3
clients (fixtures, Janitor) get ``endpoint_url``. Platform clients (Bedrock, S3 for run
data) are never affected, so the overrides are not set in the process environment.

Endpoint URLs are not recorded in reports or manifests, only the service names.

Standard library and boto3 only (ADR 0006): the Janitor Lambda imports this module.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

_SERVICE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class EndpointError(ValueError):
    pass


def check(overrides: dict[str, Any] | None) -> dict[str, str]:
    """Validated overrides: service name -> https URL. ``None`` and ``{}`` mean none."""
    out: dict[str, str] = {}
    for service, url in (overrides or {}).items():
        if not isinstance(service, str) or not _SERVICE.match(service):
            raise EndpointError(f"endpoint_overrides: invalid service name {service!r}")
        if not isinstance(url, str) or not url.startswith("https://") or len(url) <= 8:
            raise EndpointError(f"endpoint_overrides.{service}: the endpoint must be an https URL")
        out[service] = url
    return out


def env_var(service: str, service_id: str | None = None) -> str:
    """The SDK/CLI service-specific variable, e.g. ``AWS_ENDPOINT_URL_CLOUDWATCH_LOGS`` for
    ``logs``. It is named after the model's serviceId, not the CLI name: pass
    ``service_id`` for a model the SDK does not ship (#28); otherwise botocore's own
    name mapping is used."""
    if service_id:
        return "AWS_ENDPOINT_URL_" + service_id.replace(" ", "_").replace("-", "_").upper()
    try:
        from botocore import utils
    except ImportError:  # pragma: no cover - boto3 is always present where this runs
        hyphenized = service
    else:
        name = utils.SERVICE_NAME_ALIASES.get(service, service)
        hyphenized = utils.CLIENT_NAME_TO_HYPHENIZED_SERVICE_ID_OVERRIDES.get(name, name)
    return "AWS_ENDPOINT_URL_" + hyphenized.replace("-", "_").upper()


def env_vars(
    overrides: dict[str, str], service_ids: dict[str, str] | None = None
) -> dict[str, str]:
    ids = service_ids or {}
    return {env_var(service, ids.get(service)): url for service, url in overrides.items()}


def mask_pairs(overrides: dict[str, str]) -> list[tuple[str, str]]:
    """(value, placeholder) pairs that hide each endpoint's URL and host, URL first."""
    pairs = []
    for service, url in overrides.items():
        pairs.append((url.rstrip("/"), f"<endpoint:{service}>"))
        if host := urlsplit(url).hostname:
            pairs.append((host, f"<endpoint-host:{service}>"))
    return pairs


def redact(data: Any, overrides: dict[str, str] | None) -> Any:
    """``data`` (JSON-serializable, e.g. a Janitor result) with endpoint URLs and hosts masked."""
    if not overrides:
        return data
    text = json.dumps(data, default=str)
    for value, placeholder in mask_pairs(overrides):
        text = text.replace(value, placeholder)
    return json.loads(text)


class EndpointSession:
    """A boto3 session whose clients for overridden services use the override endpoint."""

    def __init__(self, session: Any, overrides: dict[str, str]) -> None:
        self._session = session
        self._overrides = overrides

    def client(self, service_name: str, *args: Any, **kwargs: Any) -> Any:
        if service_name in self._overrides and not kwargs.get("endpoint_url"):
            kwargs["endpoint_url"] = self._overrides[service_name]
        return self._session.client(service_name, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def wrap(session: Any, overrides: dict[str, str]) -> Any:
    return EndpointSession(session, overrides) if overrides else session
