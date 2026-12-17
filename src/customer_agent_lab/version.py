"""This package's version, with the git commit when it runs from a source checkout (#59).

The platform stack records the same string at synth as its ``PlatformVersion`` output, so
``customer-agent-lab version`` can show which code the deployed platform runs.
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
