"""Human review of findings: review.yaml (#57, ADR 0020). No model calls."""

import json

import pytest
import yaml
from test_aggregate import finding, write_run

from customer_agent_lab import aggregate, config, review, runlist
from customer_agent_lab.cli import main
from customer_agent_lab.report import render, write_report

RUN = "20261216T000001Z-aaaaa1"
JUDGED_AT = "2026-12-16T00:12:00Z"


@pytest.fixture
def run(tmp_path):
    return write_run(
        tmp_path,
        RUN,
        [
            finding("F-001", "Share link expires too soon", "high"),
            finding("F-002", "Timings match the guide", "info"),
            finding("F-003", "Error message is vague", "medium"),
        ],
    )


def _write_review(run_dir, text):
    (run_dir / "review.yaml").write_text(text)


HAND_WRITTEN = """\
reviewer: test-author
reviewed_at: 2026-12-16T09:00:00Z   # unquoted: YAML reads it as a timestamp
findings:
  - id: F-001
    severity: low
    note: Links last as long as the guide says.
  - id: F-002
    dismissed: true
    reason: Expected behavior, not a problem.
  - id: F-003
    confirmed: true
"""


def test_hand_written_review_validates_and_applies(run):
    _write_review(run, HAND_WRITTEN)
    data = review.load(run)
    assert data["reviewed_at"] == "2026-12-16T09:00:00Z"
    report = json.loads((run / "report.json").read_text())
    rv = review.apply(report, data)
    assert [(f["id"], f["severity"]) for f in rv.findings] == [
        ("F-003", "medium"),
        ("F-001", "low"),
    ]
    assert rv.findings[1]["judge_severity"] == "high"
    assert [f["id"] for f in rv.dismissed] == ["F-002"]
    assert rv.summary() == {
        "reviewer": "test-author",
        "reviewed_at": "2026-12-16T09:00:00Z",
        "severity_changed": 1,
        "dismissed": 1,
        "confirmed": 1,
        "not_applied": 0,
    }
    # report.json itself is not changed
    assert json.loads((run / "report.json").read_text()) == report


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"id": "F-001", "dismissed": True}, "reason"),
        ({"id": "F-001"}, "is not valid under any of the given schemas"),
        ({"id": "F-001", "dismissed": True, "reason": "x", "confirmed": True}, "should not be"),
        ({"id": "1", "note": "x"}, "does not match"),
        ({"id": "F-001", "severity": "huge"}, "is not one of"),
    ],
)
def test_review_schema_rejects_bad_entries(entry, message):
    doc = {"reviewer": "r", "reviewed_at": "t", "findings": [entry]}
    with pytest.raises(config.ValidationError, match=message):
        config.validate("review", doc)


def test_report_marks_changes_and_lists_dismissed(run):
    _write_review(run, HAND_WRITTEN)
    md = write_report(run).read_text()
    assert "| Findings (as reviewed) | 2 (critical: 0, high: 0, medium: 1, low: 1, info: 0) |" in md
    assert "| Human review | test-author, 2026-12-16T09:00:00Z: 1 severity change(s)" in md
    assert "| [F-001](#f-001) | low (reviewed; Judge: high) |" in md
    assert "- Review: reviewed by test-author (2026-12-16T09:00:00Z): Links last" in md
    assert "- Review: confirmed by test-author" in md
    dismissed = md[md.index("## Dismissed findings") :]
    assert "| F-002 | info | bug | Timings match the guide | Expected behavior" in dismissed
    assert "### F-002" not in md
    # F-001 was high but is now low: no longer needs confirmation
    assert "Needs human confirmation" not in md


def test_report_without_review_is_unchanged(run):
    manifest = json.loads((run / "manifest.json").read_text())
    report = json.loads((run / "report.json").read_text())
    md = render(manifest, report)
    assert "| Findings | 3 (" in md and "Dismissed findings" not in md and "Human review" not in md


def test_entries_that_no_longer_match_are_listed_not_applied(run):
    _write_review(
        run,
        yaml.safe_dump(
            {
                "reviewer": "r",
                "reviewed_at": "t",
                "findings": [
                    {"id": "F-001", "title": "Something else", "severity": "info"},
                    {
                        "id": "F-002",
                        "judged_at": "2026-01-01T00:00:00Z",
                        "dismissed": True,
                        "reason": "x",
                    },
                    {"id": "F-003", "title": "error message  is VAGUE", "severity": "low"},
                    {"id": "F-009", "note": "gone"},
                    {"id": "F-003", "severity": "high"},
                ],
            }
        ),
    )
    report = json.loads((run / "report.json").read_text())
    rv = review.apply(report, review.load(run))
    assert {f["id"]: f["severity"] for f in rv.findings} == {
        "F-001": "high",
        "F-002": "info",
        "F-003": "low",  # titles match after whitespace and case
    }
    assert [e["id"] for e in rv.not_applied] == ["F-001", "F-002", "F-009", "F-003"]
    assert "re-judged" in rv.not_applied[1]["why"]
    md = write_report(run).read_text()
    assert "**Review entries not applied**" in md and "- F-009: no finding" in md


def test_cli_review_writes_entries_and_rerenders(run, monkeypatch, capsys):
    monkeypatch.setenv(review.REVIEWER_ENV, "test-author")
    assert main(["review", str(run), "F-002", "--dismiss", "Expected behavior"]) == 0
    assert main(["review", str(run), "F-001", "--severity", "medium", "--note", "n"]) == 0
    assert main(["review", str(run), "F-001", "--confirm", "--reviewer", "second"]) == 0
    data = review.load(run)
    assert data["reviewer"] == "test-author"
    by_id = {e["id"]: e for e in data["findings"]}
    assert by_id["F-002"]["dismissed"] is True and by_id["F-002"]["title"] == (
        "Timings match the guide"
    )
    assert by_id["F-001"] == {
        "id": "F-001",
        "title": "Share link expires too soon",
        "judged_at": JUDGED_AT,
        "confirmed": True,
        "reviewer": "second",
        "reviewed_at": by_id["F-001"]["reviewed_at"],
    }  # a later entry for the same finding replaces the earlier one
    assert "Dismissed findings" in (run / "report.md").read_text()
    assert main(["review", str(run), "F-404", "--note", "x"]) == 1
    assert main(["review", str(run), "F-003"]) == 1
    assert main(["review", str(run), "F-003", "--dismiss", "x", "--confirm"]) == 1
    assert "nothing to record" in capsys.readouterr().err


def test_runs_json_uses_reviewed_severities(run):
    before = runlist.summarize(run)
    assert before["severities"] == "judge" and before["needs_human_confirmation"] == 0
    assert "review" not in before
    _write_review(run, HAND_WRITTEN)
    after = runlist.summarize(run)
    assert after["severities"] == "reviewed"
    assert after["findings"] == {"critical": 0, "high": 0, "medium": 1, "low": 1, "info": 0}
    assert after["findings_judge"]["high"] == 1 and after["findings_judge"]["info"] == 1
    assert after["review"]["dismissed"] == 1
    assert "(reviewed)" in runlist.line(after)
    _write_review(run, "reviewer: r\n")
    broken = runlist.summarize(run)
    assert "error" in broken["review"] and broken["severities"] == "judge"
    assert broken["findings"]["high"] == 1


def test_aggregate_uses_reviewed_severities_and_confirmations(tmp_path):
    r1 = write_run(
        tmp_path,
        "20261216T000001Z-aaaaa1",
        [finding("F-001", "Share link expires too soon", "high"), finding("F-002", "Typo")],
    )
    r2 = write_run(tmp_path, "20261216T000002Z-aaaaa2", [finding("F-001", "Error is vague")])
    _write_review(
        r1,
        "reviewer: r\nreviewed_at: t\nfindings:\n"
        "  - {id: F-001, severity: low}\n  - {id: F-002, dismissed: true, reason: fine}\n",
    )
    _write_review(r2, "reviewer: r\nreviewed_at: t\nfindings:\n  - {id: F-001, confirmed: true}\n")
    agg = aggregate.aggregate(
        aggregate.load_runs([r1, r2]), aggregate.group_by_title, {"method": "title"}
    )
    assert agg["severities"] == "reviewed"
    assert [r["findings"] for r in agg["runs"]] == [1, 1]
    assert agg["runs"][0]["review"]["dismissed"] == 1
    groups = {g["title"]: g for g in agg["groups"]}
    assert "Typo" not in groups
    share = groups["Share link expires too soon"]
    assert share["severity"] == "low" and share["findings"][0]["judge_severity"] == "high"
    assert share["confidence"] == "medium"
    vague = groups["Error is vague"]
    assert vague["confidence"] == "high" and vague["findings"][0]["confirmed"] is True
    md = aggregate.render(agg)
    assert "Severities are as reviewed by a person for 2 of 2 run(s)" in md
    assert "(Judge: high)" in md and "(confirmed)" in md


def test_aggregate_without_reviews_says_judge(tmp_path):
    r1 = write_run(tmp_path, "20261216T000001Z-aaaaa1", [finding("F-001", "A")])
    agg = aggregate.aggregate(
        aggregate.load_runs([r1]), aggregate.group_by_title, {"method": "title"}
    )
    assert agg["severities"] == "judge" and "review" not in agg["runs"][0]
    assert "reviewed by a person" not in aggregate.render(agg)
