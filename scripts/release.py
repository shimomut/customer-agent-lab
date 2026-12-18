"""Release helpers (ADR 0025, docs/releasing.md).

    release.py check            # warn when this checkout is not a release (cdk-deploy)
    release.py cut 0.1.0        # bump the version on a clean main, commit, and tag

``cut`` never pushes: the operator pushes the commit and tag and creates the GitHub Release.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "src" / "customer_agent_lab" / "__init__.py"
VERSION_RE = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)
SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class ReleaseError(RuntimeError):
    pass


def git(*args: str) -> str:
    out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout.strip()


def parse(version: str) -> tuple[int, int, int]:
    m = SEMVER_RE.fullmatch(version)
    if not m:
        raise ReleaseError(f"not a MAJOR.MINOR.PATCH version: {version!r}")
    return int(m[1]), int(m[2]), int(m[3])


def current_version(text: str) -> str:
    m = VERSION_RE.search(text)
    if not m:
        raise ReleaseError(f"no __version__ in {INIT}")
    return m[1]


def bump(text: str, new: str) -> str:
    """``__init__.py`` text with ``__version__`` set to ``new``, which must be newer."""
    old = current_version(text)
    if parse(new) <= parse(old):
        raise ReleaseError(f"{new} is not newer than the current version {old}")
    return VERSION_RE.sub(f'__version__ = "{new}"', text, count=1)


def preflight(branch: str, status: str, head: str, upstream: str, tags: list[str], tag: str):
    """Errors that stop a release: not on an up-to-date, clean main, or the tag exists."""
    errors = []
    if branch != "main":
        errors.append(f"releases are cut on main, not {branch or 'a detached HEAD'}")
    if status:
        errors.append("the working tree has changes; commit or stash them first")
    if head != upstream:
        errors.append("main and origin/main differ; push or pull first (git fetch to check)")
    if tag in tags:
        errors.append(f"tag {tag} already exists")
    return errors


def check() -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from customer_agent_lab.version import deploy_warnings, full_version

    warnings = deploy_warnings()
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    if warnings:
        print(
            f"warning: deploying {full_version()}; fine for a development platform, "
            "not for a shared one (docs/releasing.md)",
            file=sys.stderr,
        )
    return 0


def cut(new: str) -> int:
    parse(new)
    tag = f"v{new}"
    try:
        upstream = git("rev-parse", "origin/main")
    except ReleaseError:
        upstream = ""
    errors = preflight(
        git("branch", "--show-current"),
        git("status", "--porcelain"),
        git("rev-parse", "HEAD"),
        upstream,
        git("tag", "--list").split(),
        tag,
    )
    if errors:
        raise ReleaseError("; ".join(errors))
    INIT.write_text(bump(INIT.read_text(encoding="utf-8"), new), encoding="utf-8")
    git("commit", "-q", "-m", f"Release {tag}", "--", str(INIT.relative_to(ROOT)))
    git("tag", "-a", tag, "-m", tag)
    print(f"Committed and tagged {tag} (not pushed). Next (docs/releasing.md):")
    print(f"  git push origin main {tag}")
    print(f"  gh release create {tag} --generate-notes   # then edit the summary at the top")
    print(f"  git checkout {tag} && make cdk-diff && make cdk-deploy")
    print(f"  tell test authors: uv tool install --force git+<repo-url>@{tag}")
    return 0


def main(argv: list[str]) -> int:
    try:
        if argv == ["check"]:
            return check()
        if len(argv) == 2 and argv[0] == "cut":
            return cut(argv[1])
        print(__doc__, file=sys.stderr)
        return 2
    except ReleaseError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
