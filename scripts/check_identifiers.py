#!/usr/bin/env python3
"""Flag real AWS account IDs and private identifiers before they reach the public repo.

Checks for:
- 12-digit numbers (account IDs, including inside ARNs), except documented placeholders.
- Optional private patterns, one regular expression per line, loaded from a gitignored file:
  ``.private-patterns`` in the repository root, or the path in ``$CAL_PRIVATE_PATTERNS``.
  The patterns themselves are never committed.

Usage:
    check_identifiers.py                  # all tracked files (working tree)
    check_identifiers.py PATH...          # the given files
    check_identifiers.py --staged         # staged content (pre-commit hook)
    check_identifiers.py --message FILE   # a commit message (commit-msg hook)
    check_identifiers.py --commits RANGE  # commit messages in a git range (CI)

Standard library only, so the git hooks run without a virtualenv.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Placeholder account IDs used in AWS documentation and in this repository.
ALLOWED_ACCOUNT_IDS = frozenset(
    {
        "000000000000",
        "111122223333",
        "123456789012",
        "444455556666",
        "777788889999",
    }
)

ACCOUNT_ID = re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])")
PATTERNS_FILE = ".private-patterns"
PATTERNS_ENV = "CAL_PRIVATE_PATTERNS"


@dataclass(frozen=True)
class Finding:
    source: str
    line: int
    kind: str
    value: str

    def __str__(self) -> str:
        return f"{self.source}:{self.line}: {self.kind}: {self.value}"


def mask(value: str) -> str:
    """Show enough to locate the value without repeating it in logs."""
    if len(value) <= 4:
        return "*" * len(value)
    return value[:2] + "*" * (len(value) - 4) + value[-2:]


def load_private_patterns(root: Path, env: dict[str, str] | None = None) -> list[re.Pattern]:
    env = os.environ if env is None else env
    path = Path(env[PATTERNS_ENV]) if env.get(PATTERNS_ENV) else root / PATTERNS_FILE
    if not path.is_file():
        return []
    patterns = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            patterns.append(re.compile(line, re.IGNORECASE))
        except re.error as exc:
            raise SystemExit(f"{path}:{number}: invalid pattern: {exc}") from exc
    return patterns


def scan_text(source: str, text: str, private: list[re.Pattern]) -> list[Finding]:
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        for match in ACCOUNT_ID.finditer(line):
            if match.group() not in ALLOWED_ACCOUNT_IDS:
                findings.append(Finding(source, number, "account ID", mask(match.group())))
        for pattern in private:
            for match in pattern.finditer(line):
                findings.append(Finding(source, number, "private pattern", mask(match.group())))
    return findings


def _decode(data: bytes) -> str | None:
    if b"\0" in data[:8192]:
        return None  # binary
    return data.decode("utf-8", errors="replace")


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True).stdout


def scan_paths(root: Path, paths: list[str], private: list[re.Pattern]) -> list[Finding]:
    findings = []
    for name in paths:
        path = root / name
        if not path.is_file():
            continue
        text = _decode(path.read_bytes())
        if text is not None:
            findings += scan_text(name, text, private)
    return findings


def scan_staged(root: Path, private: list[re.Pattern]) -> list[Finding]:
    names = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    findings = []
    for name in filter(None, names.decode().split("\0")):
        text = _decode(_git(root, "show", f":{name}"))
        if text is not None:
            findings += scan_text(name, text, private)
    return findings


def scan_commits(root: Path, revision_range: str, private: list[re.Pattern]) -> list[Finding]:
    log = _git(root, "log", "--format=%H%x00%B%x00", revision_range).decode()
    parts = log.split("\0")
    findings = []
    for sha, body in zip(parts[0::2], parts[1::2], strict=False):
        findings += scan_text(f"commit {sha.strip()[:12]}", body, private)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--staged", action="store_true", help="scan staged content")
    group.add_argument("--message", metavar="FILE", help="scan a commit message file")
    group.add_argument("--commits", metavar="RANGE", help="scan commit messages in a range")
    parser.add_argument("paths", nargs="*", help="files to scan (default: all tracked files)")
    args = parser.parse_args(argv)

    root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    private = load_private_patterns(root)

    if args.staged:
        findings = scan_staged(root, private)
    elif args.message:
        text = Path(args.message).read_text(encoding="utf-8", errors="replace")
        # Drop the comment lines git adds to the message template.
        text = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        findings = scan_text("commit message", text, private)
    elif args.commits:
        findings = scan_commits(root, args.commits, private)
    else:
        paths = args.paths or _git(root, "ls-files", "-z").decode().split("\0")
        findings = scan_paths(root, [p for p in paths if p], private)

    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        print(
            f"\n{len(findings)} identifier(s) found. Replace them with placeholders "
            f"(for example {', '.join(sorted(ALLOWED_ACCOUNT_IDS)[1:3])} or <test-account-id>).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
