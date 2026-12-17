"""Print a run's journal as it grows: a local run's ``journal.jsonl``, or a cloud run's
copy in S3 (``cloud/client.py``, ADR 0019). Both use the same line format."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TimeFormat:
    """How entry times print (#48). ``recorded_at`` is UTC; the default is local time.

    - short local ``14:03:22``, short UTC ``05:03:22Z``
    - long local ``2026-12-16 14:03:22+09:00``, long UTC ``2026-12-16 05:03:22Z``
    """

    utc: bool = False
    long: bool = False

    @property
    def width(self) -> int:
        if self.long:
            return len("2026-12-16 05:03:22") + (1 if self.utc else len("+09:00"))
        return len("05:03:22") + (1 if self.utc else 0)

    def format(self, recorded_at: Any) -> str:
        """The time of an entry, or "" if ``recorded_at`` is missing or not a time."""
        if not isinstance(recorded_at, str):
            return ""
        try:
            t = datetime.fromisoformat(recorded_at)
        except ValueError:
            return ""
        if t.tzinfo is None:  # written as UTC
            t = t.replace(tzinfo=UTC)
        t = t.astimezone(UTC) if self.utc else t.astimezone()
        if not self.long:
            return t.strftime("%H:%M:%S") + ("Z" if self.utc else "")
        text = t.isoformat(sep=" ", timespec="seconds")
        return text.replace("+00:00", "Z") if self.utc else text


LOCAL_TIME = TimeFormat()  # the default: short, local time


def format_entry(item: dict[str, Any], fmt: TimeFormat = LOCAL_TIME) -> str:
    """One journal entry as a line: time, sequence number, kind, summary."""
    at = fmt.format(item.get("recorded_at"))
    seq, kind = item.get("seq", "?"), item.get("kind", "")
    return f"{at:<{fmt.width}} #{seq:>4} {kind:<10} {item.get('summary', '')}"


def indent(fmt: TimeFormat = LOCAL_TIME) -> str:
    """Padding for a follow-up line (a screenshot path): under the entry's kind column."""
    return " " * (fmt.width + len(" #1234 "))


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
    fmt: TimeFormat = LOCAL_TIME,
) -> int:
    """Print ``lines[seen:]``; returns the new count. ``screenshot`` maps an evidence path
    to where it can be opened (local path or S3 URI)."""
    for line in lines[seen:]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        out(format_entry(item, fmt))
        if (path := item.get("path")) and str(path).endswith(".png"):
            out(indent(fmt) + screenshot(path))
    return max(seen, len(lines))


def tail_local(
    run_dir: Path,
    follow: bool = True,
    out: Callable[[str], None] = print,
    poll_seconds: int = 5,
    fmt: TimeFormat = LOCAL_TIME,
) -> None:
    """Print a local run's journal; with ``follow``, until its manifest is written."""
    journal = run_dir / "journal.jsonl"
    seen = 0
    while True:
        text = journal.read_text(encoding="utf-8") if journal.is_file() else ""
        seen = print_new(complete_lines(text), seen, out, lambda p: str(run_dir / p), fmt)
        if (run_dir / "manifest.json").exists():
            out("-- run finished (manifest.json written)")
            return
        if not follow:
            return
        time.sleep(poll_seconds)
