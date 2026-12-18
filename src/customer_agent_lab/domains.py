"""Allowed-domain checks shared by the guide reader and the browser."""

from __future__ import annotations

from urllib.parse import urlsplit


def host_allowed(host: str, allowed_domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in (d.lower() for d in allowed_domains))


LOCAL_HOSTS = ("localhost", "127.0.0.1")


def url_allowed(url: str, allowed_domains: list[str]) -> bool:
    """True if ``url`` is https and its host is an allowed domain or a subdomain of one.
    Plain http is allowed only to localhost, when the test lists it: a port forward to a
    web UI on a node (ADR 0028)."""
    parts = urlsplit(url)
    if not parts.hostname:
        return False
    if parts.scheme == "http":
        host = parts.hostname.lower()
        return host in LOCAL_HOSTS and host in (d.lower() for d in allowed_domains)
    if parts.scheme != "https":
        return False
    return host_allowed(parts.hostname, allowed_domains)
