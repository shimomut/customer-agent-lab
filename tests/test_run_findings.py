"""test-setup, agent, and harness findings: about the run, not the product (#47, ADR 0024)."""

import copy
import json

import pytest
from pydantic import ValidationError
from test_aggregate import R1, R2, finding, write_run
from test_judge import _finding, _report, fake_judge, run_dir  # noqa: F401 (fixture)
from test_schemas import SAMPLE_FINDING

from customer_agent_lab import aggregate, categories, config, runlist
from customer_agent_lab.agents.judge import judge
from customer_agent_lab.agents.judge.judge import build_judge_prompt, load_rubric, to_findings
from customer_agent_lab.agents.judge.models import JudgeVerdict, SuggestedFix
from customer_agent_lab.agents.judge.tools import RunEvidence
from customer_agent_lab.lambdas import scheduled_run
from customer_agent_lab.report import render, write_report

FIX = {"where": "lab_yaml", "key": "allowed_domains", "change": "Add docs.example.com."}


def setup_finding(fid="F-002", **kw):
    return {
        **finding(fid, "Docs site not in the allowed sites", "high", "test-setup"),
        "suggested_fix": FIX,
        **kw,
    }


# --- schemas ------------------------------------------------------------------------


def test_finding_schema_categories_and_suggested_fix():
    config.validate("finding", {**SAMPLE_FINDING, "category": "test-setup", "suggested_fix": FIX})
    for category in ("agent", "harness"):
        config.validate("finding", {**SAMPLE_FINDING, "category": category})
    with pytest.raises(config.ValidationError):  # test-setup needs a suggested fix
        config.validate("finding", {**SAMPLE_FINDING, "category": "test-setup"})
    with pytest.raises(config.ValidationError):  # only test-setup has one
        config.validate("finding", {**SAMPLE_FINDING, "suggested_fix": FIX})
    with pytest.raises(config.ValidationError):  # the legacy name is not written any more
        config.validate("finding", {**SAMPLE_FINDING, "category": "agent-failure"})
    with pytest.raises(config.ValidationError):
        config.validate(
            "finding",
            {
                **SAMPLE_FINDING,
                "category": "test-setup",
                "suggested_fix": {**FIX, "where": "somewhere"},
            },
        )


def test_report_schema_accepts_blocked():
    report = {**_report([]), "goal_achieved": "blocked"}
    config.validate("report", report)


# --- Judge --------------------------------------------------------------------------


def test_test_setup_finding_needs_a_suggested_fix():
    with pytest.raises(ValidationError, match="suggested_fix"):
        _finding("high", category="test-setup")
    kept = _finding("high", category="test-setup", suggested_fix=FIX)
    assert kept.suggested_fix == SuggestedFix(**FIX)
    dropped = _finding("low", category="bug", suggested_fix=FIX)
    assert dropped.suggested_fix is None  # only test-setup findings carry one


def test_blocked_needs_a_test_setup_finding():
    with pytest.raises(ValidationError, match="test-setup"):
        JudgeVerdict(goal_achieved="blocked", goal_assessment="x", findings=[_finding("high")])
    JudgeVerdict(
        goal_achieved="blocked",
        goal_assessment="Reached step 2 (#2), then the docs site was blocked.",
        findings=[_finding("high", category="test-setup", suggested_fix=FIX)],
    )


def test_prompt_and_rubrics_name_the_run_categories(run_dir):  # noqa: F811
    from customer_agent_lab.agents.judge.judge import load_charter_for_run

    manifest = json.loads((run_dir / "manifest.json").read_text())
    prompt = build_judge_prompt(load_charter_for_run(run_dir, manifest), load_rubric("test"))
    for word in ("test-setup", "harness", "suggested_fix", '"blocked"'):
        assert word in prompt
    assert "agent-failure" not in prompt
    for purpose in ("test", "doc-review", "reproduce", "workshop", "permission"):
        text = load_rubric(purpose)
        assert "| test-setup |" in text and "| agent |" in text and "| harness |" in text
        assert "agent-failure" not in text


def test_to_findings_keeps_the_suggested_fix(run_dir):  # noqa: F811
    ev = RunEvidence(run_dir, json.loads((run_dir / "manifest.json").read_text()))
    verdict = JudgeVerdict(
        goal_achieved="blocked",
        goal_assessment="x",
        findings=[
            _finding("high", category="test-setup", suggested_fix=FIX),
            _finding("low"),
        ],
    )
    setup, doc = to_findings(verdict, ev)
    assert setup["suggested_fix"] == FIX
    assert "suggested_fix" not in doc


def test_judge_run_writes_blocked(run_dir, monkeypatch):  # noqa: F811
    verdict = JudgeVerdict(
        goal_achieved="blocked",
        goal_assessment="Created the bucket (#2); the docs site was blocked.",
        findings=[_finding("high", category="test-setup", suggested_fix=FIX)],
    )
    fake_judge(monkeypatch, verdict)
    report = judge.judge_run(run_dir, model=None, model_id="judge-model")
    assert report["goal_achieved"] == "blocked"
    md = write_report(run_dir).read_text()
    assert "**blocked** (a gap in the test setup kept the goal" in md


# --- report.md ----------------------------------------------------------------------


def test_report_lists_run_findings_apart(run_dir):  # noqa: F811
    manifest = json.loads((run_dir / "manifest.json").read_text())
    findings = [
        finding("F-001", "Upload fails", "medium", "bug"),
        setup_finding(),
        finding("F-003", "Guide parser dropped a table", "low", "harness"),
    ]
    md = render(manifest, _report(findings))
    assert "| Findings | 1 (critical: 0, high: 0, medium: 1, low: 0, info: 0) |" in md
    assert "| Test setup, agent, harness | 2 (test-setup: 1, agent: 0, harness: 1)" in md
    product = md[md.index("## 3. Findings") : md.index("## 5. Test setup")]
    assert "Upload fails" in product and "Docs site" not in product
    section = md[md.index("## 5. Test setup") : md.index("## 6. Confirmed behavior")]
    assert "| [F-002](#f-002) | high | test-setup | Docs site not in the allowed sites |" in section
    assert "| F-002 | lab.yaml | `allowed_domains` | Add docs.example.com. |" in section
    assert "- Suggested fix (lab.yaml): `allowed_domains`: Add docs.example.com." in section
    assert "### F-003" in section


def test_legacy_agent_failure_is_read_as_agent(run_dir):  # noqa: F811
    manifest = json.loads((run_dir / "manifest.json").read_text())
    old = finding("F-001", "Clicked the wrong button", "low", "agent-failure")
    report = _report([old])
    config.validate("report", report)  # old reports still load
    md = render(manifest, report)
    assert "No findings." in md  # not a product finding
    assert "| agent (judged as agent-failure) |" in md
    assert "Re-judge the run" in md
    assert report["findings"][0]["category"] == "agent-failure"  # report.json unchanged


# --- runs --json --------------------------------------------------------------------


def test_runs_json_counts_run_findings_and_lists_fixes(tmp_path):
    d = write_run(
        tmp_path,
        R1,
        [
            finding("F-001", "Upload fails"),
            setup_finding(),
            finding("F-003", "Old", "low", "agent-failure"),
        ],
    )
    run = runlist.summarize(d)
    assert run["findings"] == {"critical": 0, "high": 0, "medium": 1, "low": 0, "info": 0}
    assert run["run_findings"] == {"test-setup": 1, "agent": 1, "harness": 0}
    assert run["suggested_fixes"] == [
        {
            "finding": "F-002",
            "title": "Docs site not in the allowed sites",
            **FIX,
            "evidence": ["evidence/0001-command.json"],
        }
    ]
    assert "run:test-setup:1,agent:1" in runlist.line(run)


def test_scheduled_run_counts_product_findings_only():
    findings = [{"category": "bug"}, {"category": "harness"}, {"category": "agent-failure"}]
    assert scheduled_run._product_findings(findings) == 1
    assert categories.product_count(findings) == 1


# --- aggregate ----------------------------------------------------------------------


def test_aggregate_groups_run_findings_apart(tmp_path):
    runs = [
        write_run(
            tmp_path,
            R1,
            [finding("F-001", "Upload fails"), finding("F-002", "Tool crashed", "low", "harness")],
        ),
        write_run(tmp_path, R2, [finding("F-001", "Tool crashed", "low", "harness")]),
    ]
    seen = []

    def everything_together(items, baseline):  # a grouper that would mix them
        seen.append({i.finding["category"] for i in items})
        return [aggregate.Proposal("All", [i.key for i in items])]

    agg = aggregate.aggregate(
        aggregate.load_runs(runs), everything_together, {"method": "model", "model": "m"}
    )
    assert seen == [{"bug"}, {"harness"}]  # never one call with both
    assert [(g["category"], len(g["runs"])) for g in agg["groups"]] == [("bug", 1), ("harness", 2)]
    assert [r["findings"] for r in agg["runs"]] == [1, 0]
    assert agg["runs"][1]["run_findings"] == {"test-setup": 0, "agent": 0, "harness": 1}
    text = aggregate.render(agg)
    problems = text[text.index("## Problems") : text.index("## Test setup, agent, and harness")]
    assert "bug" in problems and "harness" not in problems
    assert "| G-002 | low | harness | All | 2/2 | high |" in text


def test_baseline_with_legacy_agent_failure(tmp_path):
    runs = aggregate.load_runs(
        [write_run(tmp_path, R1, [finding("F-001", "Misread step 2", "low", "agent")])]
    )
    old = {
        "test": runs.test,
        "aggregated_at": "2026-12-01T00:00:00Z",
        "grouping": {"method": "title"},
        "runs": [{"run_id": "old", "goal_achieved": "no", "findings": 1}],
        "groups": [
            {
                "id": "G-001",
                "title": "Misread step 2",
                "category": "agent-failure",
                "severity": "low",
                "confidence": "medium",
                "runs": ["old"],
                "findings": [{"run_id": "old", "id": "F-001"}],
            }
        ],
    }
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old))
    with pytest.raises(config.ValidationError):
        config.validate("aggregate", copy.deepcopy(old))
    baseline = aggregate.load_baseline(path)
    assert baseline["groups"][0]["category"] == "agent"
    agg = aggregate.aggregate(runs, aggregate.group_by_title, {"method": "title"}, baseline)
    assert agg["groups"][0]["status"] == "still_open"


def test_categories_match_the_schemas_and_the_judge():
    from typing import get_args

    from customer_agent_lab.agents.judge.models import Category

    expected = [*categories.PRODUCT, *categories.RUN]
    assert list(get_args(Category)) == expected
    assert config.load_schema("finding")["properties"]["category"]["enum"] == expected
    group = config.load_schema("aggregate")["properties"]["groups"]["items"]
    assert group["properties"]["category"]["enum"] == expected
