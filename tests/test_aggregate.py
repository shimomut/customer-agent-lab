"""Aggregating repeated runs (M6, ADR 0015). No model calls: groupers are fakes."""

import json

import pytest

from customer_agent_lab import aggregate, config
from customer_agent_lab.cli import main


def finding(fid, title, severity="medium", category="bug", confidence="medium"):
    return {
        "id": fid,
        "severity": severity,
        "category": category,
        "title": title,
        "goal_impact": "slowed the goal",
        "actual": f"{title} happened",
        "evidence": ["evidence/0001-command.json"],
        "confidence": confidence,
    }


def write_run(root, run_id, findings, test="share", product="demo", sha="a" * 64):
    d = root / run_id
    d.mkdir(parents=True)
    manifest = {
        "run_id": run_id,
        "test": {"name": test, "product": product, "sha256": sha},
        "guide": [],
        "conditions": {
            "models": {"customer_agent": "m", "judge": "judge-model"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "local",
        },
        "started_at": "2026-12-16T00:00:00Z",
        "ended_at": "2026-12-16T00:10:00Z",
        "outcome": {"status": "achieved", "summary": ""},
        "items": [],
    }
    report = {
        "run_id": run_id,
        "judged_at": "2026-12-16T00:12:00Z",
        "judge": {"model": "judge-model", "rubric": "test"},
        "goal_achieved": "yes",
        "goal_assessment": "done",
        "findings": findings,
        "needs_human_confirmation": [],
    }
    (d / "manifest.json").write_text(json.dumps(manifest))
    (d / "report.json").write_text(json.dumps(report))
    return d


R1, R2, R3 = (f"20261216T00000{i}Z-aaaaa{i}" for i in (1, 2, 3))


@pytest.fixture
def three_runs(tmp_path):
    return [
        write_run(
            tmp_path,
            R1,
            [finding("F-001", "Share link expires too soon"), finding("F-002", "Typo in guide")],
        ),
        write_run(tmp_path, R2, [finding("F-001", "Share link expires too soon!", "high")]),
        write_run(tmp_path, R3, [], sha="b" * 64),
    ]


def test_title_grouping_counts_recurrence_and_confidence(three_runs):
    agg = aggregate.aggregate(
        aggregate.load_runs(three_runs), aggregate.group_by_title, {"method": "title"}
    )
    first, second = agg["groups"]
    assert first["title"].startswith("Share link")
    assert first["runs"] == [R1, R2] and first["confidence"] == "high"
    assert first["severity"] == "high"  # the highest among the group's findings
    assert first["findings"] == [{"run_id": R1, "id": "F-001"}, {"run_id": R2, "id": "F-001"}]
    assert second["runs"] == [R1] and second["confidence"] == "medium"
    assert [g["id"] for g in agg["groups"]] == ["G-001", "G-002"]
    assert "baseline" not in agg and "status" not in first
    text = aggregate.render(agg)
    assert "| G-001 | high | bug | Share link expires too soon | 2/3 | high |" in text
    assert "different settings" in text


def test_single_run_confidence_is_capped_at_medium(tmp_path):
    runs = [write_run(tmp_path, R1, [finding("F-001", "x", confidence="medium")])]
    low = [write_run(tmp_path / "b", R2, [finding("F-001", "y", confidence="low")])]
    agg = aggregate.aggregate(
        aggregate.load_runs(runs), aggregate.group_by_title, {"method": "title"}
    )
    assert agg["groups"][0]["confidence"] == "medium"
    agg = aggregate.aggregate(
        aggregate.load_runs(low), aggregate.group_by_title, {"method": "title"}
    )
    assert agg["groups"][0]["confidence"] == "low"


def test_model_proposals_are_settled(three_runs):
    """Unknown and repeated keys are dropped; findings left out get their own group."""

    def sloppy(items, baseline):
        return [
            aggregate.Proposal("Short share links", ["R1:F-001", "R2:F-001", "R9:F-999"]),
            aggregate.Proposal("Again", ["R1:F-001"]),
            aggregate.Proposal("Empty", []),
        ]

    agg = aggregate.aggregate(
        aggregate.load_runs(three_runs), sloppy, {"method": "model", "model": "m"}
    )
    assert [(g["title"], len(g["findings"])) for g in agg["groups"]] == [
        ("Short share links", 2),
        ("Typo in guide", 1),
    ]


def test_baseline_diff(three_runs, tmp_path):
    runs = aggregate.load_runs(three_runs)
    baseline = {
        "test": runs.test,
        "aggregated_at": "2026-12-01T00:00:00Z",
        "grouping": {"method": "title"},
        "runs": [{"run_id": "old", "goal_achieved": "no", "findings": 2}],
        "groups": [
            {
                "id": "G-001",
                "title": "Share link expires too soon",
                "category": "bug",
                "severity": "medium",
                "confidence": "medium",
                "runs": ["old"],
                "findings": [{"run_id": "old", "id": "F-001"}],
            },
            {
                "id": "G-002",
                "title": "Console error on delete",
                "category": "ux",
                "severity": "low",
                "confidence": "medium",
                "runs": ["old"],
                "findings": [{"run_id": "old", "id": "F-002"}],
            },
        ],
    }
    agg = aggregate.aggregate(runs, aggregate.group_by_title, {"method": "title"}, baseline)
    status = {g["title"]: (g["status"], g.get("baseline_group")) for g in agg["groups"]}
    assert status == {
        "Share link expires too soon": ("still_open", "G-001"),
        "Typo in guide": ("new", None),
    }
    assert agg["not_seen"] == [
        {"id": "G-002", "title": "Console error on delete", "category": "ux", "severity": "low"}
    ]
    assert "does not prove it is fixed" in aggregate.render(agg)

    def greedy(items, base):  # two groups claim the same baseline group; one keeps it
        return [
            aggregate.Proposal("a", ["R1:F-001"], "G-001"),
            aggregate.Proposal("b", ["R2:F-001"], "G-001"),
            aggregate.Proposal("c", ["R1:F-002"], "G-404"),
        ]

    agg = aggregate.aggregate(runs, greedy, {"method": "model", "model": "m"}, baseline)
    assert sorted(g.get("baseline_group", "-") for g in agg["groups"]) == ["-", "-", "G-001"]
    with pytest.raises(aggregate.AggregateError, match="different test"):
        aggregate.aggregate(
            runs, aggregate.group_by_title, {"method": "title"}, {**baseline, "test": {}}
        )


def test_load_runs_rejects_mixed_tests_unjudged_and_duplicates(tmp_path):
    a = write_run(tmp_path, R1, [])
    other = write_run(tmp_path, R2, [], test="other")
    with pytest.raises(aggregate.AggregateError, match="not demo/share"):
        aggregate.load_runs([a, other])
    with pytest.raises(aggregate.AggregateError, match="twice"):
        aggregate.load_runs([a, a])
    (other / "report.json").unlink()
    with pytest.raises(aggregate.AggregateError, match="not been judged"):
        aggregate.load_runs([other])


def test_grouper_sees_findings_only(three_runs):
    """D3: the grouper gets report findings, not evidence or transcripts."""
    seen = []

    def spy(items, baseline):
        seen.extend(i.brief() for i in items)
        return []

    aggregate.aggregate(aggregate.load_runs(three_runs), spy, {"method": "model", "model": "m"})
    assert set(seen[0]) == {
        "key",
        "severity",
        "category",
        "title",
        "actual",
        "expected",
        "guide_reference",
    }


def test_cli_writes_aggregate_without_a_model(three_runs, tmp_path, capsys):
    out = tmp_path / "agg"
    assert main(["aggregate", *map(str, three_runs), "--no-model", "--out", str(out)]) == 0
    agg = config.load("aggregate", out / "aggregate.json")
    assert agg["grouping"] == {"method": "title"} and len(agg["runs"]) == 3
    assert (out / "aggregate.md").is_file()
    again = tmp_path / "agg2"
    assert (
        main(
            [
                "aggregate",
                str(three_runs[0]),
                "--no-model",
                "--baseline",
                str(out / "aggregate.json"),
                "--out",
                str(again),
            ]
        )
        == 0
    )
    assert config.load("aggregate", again / "aggregate.json")["groups"][0]["status"] == (
        "still_open"
    )


def test_not_tested_steps_are_grouped_across_runs(tmp_path):
    """#76: counted by code, apart from the findings."""
    dirs = [write_run(tmp_path, r, []) for r in (R1, R2, R3)]
    steps = {
        R1: [{"step": "Open the Ray dashboard", "reason": "no_tool", "evidence": [1]}],
        R2: [
            {"step": "Open the Ray  dashboard!", "reason": "out_of_time"},
            {"step": "Build the image", "reason": "no_tool"},
        ],
    }
    for d in dirs:
        report = json.loads((d / "report.json").read_text())
        report["not_tested"] = steps.get(d.name, [])
        (d / "report.json").write_text(json.dumps(report))
    agg = aggregate.aggregate(
        aggregate.load_runs(dirs), aggregate.group_by_title, {"method": "title"}
    )
    config.validate("aggregate", agg)
    assert agg["groups"] == []
    assert agg["not_tested"] == [
        {"step": "Open the Ray dashboard", "reasons": ["no_tool", "out_of_time"], "runs": [R1, R2]},
        {"step": "Build the image", "reasons": ["no_tool"], "runs": [R2]},
    ]
    md = aggregate.render(agg)
    assert "## Not tested" in md
    assert "| Open the Ray dashboard | no_tool, out_of_time | 2 of 3 |" in md


def test_no_not_tested_key_without_steps(three_runs):
    agg = aggregate.aggregate(
        aggregate.load_runs(three_runs), aggregate.group_by_title, {"method": "title"}
    )
    assert "not_tested" not in agg and "## Not tested" not in aggregate.render(agg)
