"""Allowed-domain checks shared by the guide reader and the browser."""

from __future__ import annotations

from urllib.parse import urlsplit


def host_allowed(host: str, allowed_domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in (d.lower() for d in allowed_domains))


def url_allowed(url: str, allowed_domains: list[str]) -> bool:
    """True if ``url`` is https and its host is an allowed domain or a subdomain of one."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return False
    return host_allowed(parts.hostname, allowed_domains)
