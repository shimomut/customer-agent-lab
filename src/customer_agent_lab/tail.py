"""Print a run's journal as it grows: a local run's ``journal.jsonl``, or a cloud run's
copy in S3 (``cloud/client.py``, ADR 0019). Both use the same line format."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def format_entry(item: dict[str, Any]) -> str:
    """One journal entry as a line: time, sequence number, kind, summary."""
    at = str(item.get("recorded_at", ""))[11:19]
    seq, kind = item.get("seq", "?"), item.get("kind", "")
    return f"{at:<{TIME_WIDTH}} #{seq:>4} {kind:<10} {item.get('summary', '')}"


TIME_WIDTH = 8  # HH:MM:SS


def indent() -> str:
    """Padding for a follow-up line (a screenshot path): under the entry's kind column."""
    return " " * (TIME_WIDTH + len(" #1234 "))


def complete_lines(text: str) -> list[str]:
    """The lines of a journal that are completely written. A writer may be mid-line: an
    unterminated last line counts only if it already parses."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        try:
            json.loads(lines[-1])
        except json.JSONDecodeError:
            lines.pop()
    return [line.rstrip("\n") for line in lines]


def print_new(
    lines: list[str],
    seen: int,
    out: Callable[[str], None],
    screenshot: Callable[[str], str],
) -> int:
    """Print ``lines[seen:]``; returns the new count. ``screenshot`` maps an evidence path
    to where it can be opened (local path or S3 URI)."""
    for line in lines[seen:]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        out(format_entry(item))
        if (path := item.get("path")) and str(path).endswith(".png"):
            out(indent() + screenshot(path))
    return max(seen, len(lines))


def tail_local(
    run_dir: Path,
    follow: bool = True,
    out: Callable[[str], None] = print,
    poll_seconds: int = 5,
) -> None:
    """Print a local run's journal; with ``follow``, until its manifest is written."""
    journal = run_dir / "journal.jsonl"
    seen = 0
    while True:
        text = journal.read_text(encoding="utf-8") if journal.is_file() else ""
        seen = print_new(complete_lines(text), seen, out, lambda p: str(run_dir / p))
        if (run_dir / "manifest.json").exists():
            out("-- run finished (manifest.json written)")
            return
        if not follow:
            return
        time.sleep(poll_seconds)
