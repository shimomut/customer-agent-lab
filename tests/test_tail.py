"""tail: entry times in local time by default, --utc, --long (#48)."""

import json
import time

import pytest

from customer_agent_lab import tail
from customer_agent_lab.cli import main

ENTRY = {"seq": 7, "kind": "note", "summary": "hello", "recorded_at": "2026-12-16T05:03:22Z"}


@pytest.fixture
def tokyo(monkeypatch):
    """A fixed local time zone (UTC+9, no daylight saving time)."""
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("utc", "long", "expected"),
    [
        (False, False, "14:03:22"),
        (True, False, "05:03:22Z"),
        (False, True, "2026-12-16 14:03:22+09:00"),
        (True, True, "2026-12-16 05:03:22Z"),
    ],
)
def test_time_formats(tokyo, utc, long, expected):
    fmt = tail.TimeFormat(utc=utc, long=long)
    assert fmt.format(ENTRY["recorded_at"]) == expected
    assert len(expected) == fmt.width
    line = tail.format_entry(ENTRY, fmt)
    assert line == f"{expected} #   7 note       hello"


def test_local_time_crosses_midnight_in_long_format(tokyo):
    fmt = tail.TimeFormat(long=True)
    assert fmt.format("2026-12-16T20:00:00Z") == "2026-12-17 05:00:00+09:00"
    assert fmt.format("2026-12-16T20:00:00") == "2026-12-17 05:00:00+09:00"  # naive = UTC


@pytest.mark.parametrize("recorded_at", [None, "", "yesterday", 12, "2026-13-40T00:00:00Z"])
@pytest.mark.parametrize("long", [False, True])
def test_missing_or_invalid_time_prints_an_empty_column(recorded_at, long):
    fmt = tail.TimeFormat(long=long)
    item = {k: v for k, v in ENTRY.items() if k != "recorded_at"}
    if recorded_at is not None:
        item["recorded_at"] = recorded_at
    line = tail.format_entry(item, fmt)
    assert line == " " * fmt.width + " #   7 note       hello"


@pytest.mark.parametrize("utc", [False, True])
@pytest.mark.parametrize("long", [False, True])
def test_screenshot_lines_stay_under_the_kind_column(tokyo, utc, long):
    fmt = tail.TimeFormat(utc=utc, long=long)
    shot = {**ENTRY, "kind": "screenshot", "path": "evidence/7.png"}
    out: list[str] = []
    tail.print_new([json.dumps(shot)], 0, out.append, lambda p: f"<{p}>", fmt)
    entry, follow = out
    assert follow == tail.indent(fmt) + "<evidence/7.png>"
    assert follow.index("<") == entry.index("screenshot")


def test_tail_options(tmp_path, tokyo, capsys, monkeypatch):
    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "journal.jsonl").write_text(json.dumps(ENTRY) + "\n")
    monkeypatch.chdir(tmp_path)
    for options, expected in (
        ([], "14:03:22 #"),
        (["--utc"], "05:03:22Z #"),
        (["--long"], "2026-12-16 14:03:22+09:00 #"),
        (["--utc", "--long"], "2026-12-16 05:03:22Z #"),
    ):
        assert main(["tail", "r1", "--once", *options]) == 0
        assert capsys.readouterr().out.startswith(expected)


def test_help_describes_the_time_options(capsys):
    with pytest.raises(SystemExit):
        main(["tail", "--help"])
    out = capsys.readouterr().out
    assert "--utc" in out and "--long" in out and "local time" in out
