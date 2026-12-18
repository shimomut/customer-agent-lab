"""This package's version, with the git commit when it runs from a source checkout (#59).

The platform stack records the same string at synth as its ``PlatformVersion`` output, so
``customer-agent-lab version`` can show which code the deployed platform runs.

Versions follow SemVer 0.x (ADR 0025): until 1.0 a breaking change bumps MINOR, so a CLI
and a platform at different MAJOR.MINOR may not work together.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from customer_agent_lab import __version__

ROOT = Path(__file__).resolve().parents[2]
# What goes into the platform (bundles and stack): changes elsewhere (docs, tests) are not
# "dirty" for the version.
CODE_PATHS = ("src", "schemas", "infra", "scripts", "pyproject.toml", "uv.lock")


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def source_commit() -> tuple[str, bool] | None:
    """(commit, dirty) of the source checkout this package runs from, else None (an
    installed package or the runtime bundle). Dirty: uncommitted changes to the code."""
    if not (ROOT / ".git").exists() or not (ROOT / "pyproject.toml").is_file():
        return None
    commit = _git("rev-parse", "--short=12", "HEAD")
    if not commit:
        return None
    status = _git("status", "--porcelain", "--", *CODE_PATHS)
    return commit, bool(status)


def full_version() -> str:
    """``0.0.1``, or ``0.0.1+g<commit>`` (``.dirty`` with uncommitted code) in a checkout."""
    found = source_commit()
    if found is None:
        return __version__
    commit, dirty = found
    return f"{__version__}+g{commit}{'.dirty' if dirty else ''}"


def release(version: str) -> str:
    """``0.1.2`` from ``0.1.2+gabc.dirty``."""
    return version.split("+", 1)[0]


def major_minor(version: str) -> tuple[int, ...] | None:
    """(MAJOR, MINOR) of a version, or None if it does not start with two numbers."""
    parts = release(version).split(".")
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return None


def mismatch_warning(cli_version: str, platform_version: str | None) -> str | None:
    """A warning when this CLI and the platform differ in MAJOR.MINOR (ADR 0025): their
    payloads may not match. None when they agree or the platform's version is unknown."""
    if not platform_version:
        return None
    cli_mm, platform_mm = major_minor(cli_version), major_minor(platform_version)
    if cli_mm is None or platform_mm is None or cli_mm == platform_mm:
        return None
    return (
        f"this CLI ({release(cli_version)}) and the platform ({release(platform_version)}) "
        "are different MINOR releases and may not work together; install the CLI at the "
        f"platform's release (v{release(platform_version)})"
    )


def release_tag() -> str:
    """The tag a release of this version gets: ``v0.1.0``."""
    return f"v{__version__}"


def deploy_warnings() -> list[str]:
    """Why deploying from this checkout is not a release deploy (ADR 0025): HEAD is not
    the release tag, or the code has uncommitted changes. Empty for a release deploy."""
    found = source_commit()
    if found is None:
        return []
    _, dirty = found
    warnings = []
    tags = (_git("tag", "--points-at", "HEAD") or "").split()
    if release_tag() not in tags:
        warnings.append(
            f"HEAD is not the release tag {release_tag()}; shared platforms are deployed "
            "from a release tag"
        )
    if dirty:
        warnings.append("the code has uncommitted changes")
    return warnings
