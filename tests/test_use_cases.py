"""Purposes beyond product testing (M7, ADR 0016). No model calls: the Judge agent is faked."""

import json
from types import SimpleNamespace

import pytest
from test_judge import run_dir  # noqa: F401  (fixture)
from test_lab import BASE, CHARTER

from customer_agent_lab import config, lab
from customer_agent_lab.agents.customer_agent.prompt import purpose_prompt
from customer_agent_lab.agents.judge import judge
from customer_agent_lab.agents.judge.models import JudgeVerdict, verdict_model
from customer_agent_lab.report import render

PURPOSES = ("test", "doc-review", "reproduce", "workshop", "permission", "demo")


@pytest.mark.parametrize("purpose", PURPOSES)
def test_every_purpose_has_a_rubric_and_a_verdict(purpose):
    assert lab.has_builtin_rubric(purpose)
    assert "## Categories" in judge.load_rubric(purpose)
    model = verdict_model(purpose)
    assert issubclass(model, JudgeVerdict)
    assert ("assessment" in model.model_fields) == (purpose != "test")


def test_a_demo_rehearsal_is_a_valid_test(tmp_path):
    """ADR 0031: purpose demo is a rehearsal with its own rubric."""
    tmp_path = tmp_path / "demo-test"
    tmp_path.mkdir()
    (tmp_path / "guide.md").write_text("# Guide\n")
    text = BASE.replace("docs/guide.md", "guide.md") + CHARTER.replace(
        "charter: {", "charter: {purpose: demo, "
    )
    (tmp_path / "lab.yaml").write_text(text)
    dest = tmp_path / "inputs"
    lab.bundle(lab.load(tmp_path), dest)
    lab.check_bundle(dest, lab.read_bundle(dest))
    opening, extra = purpose_prompt("demo", "Demo")
    assert "rehearsing a recorded demo" in opening and 'kind="section"' in extra


def test_customer_prompts_per_purpose():
    opening, extra = purpose_prompt("workshop", "Demo")
    assert "attending a workshop" in opening and 'kind="section"' in extra
    opening, extra = purpose_prompt("permission", "Demo")
    assert "--dry-run" in extra and "did not create" in extra
    assert 'kind="doc_gap"' in purpose_prompt("doc-review", "Demo")[1]
    assert purpose_prompt("test", "Demo") == ("You are a customer trying out Demo.", "")
    assert purpose_prompt("reproduce", "Demo")[1] == ""


def _charter_purpose(run_dir, purpose):  # noqa: F811
    path = run_dir / "inputs" / "lab.yaml"
    path.write_text(path.read_text().replace("purpose: test", f"purpose: {purpose}"))
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["test"]["sha256"] = lab.bundle_sha256(run_dir / "inputs")
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


def _add_sections(run_dir):  # noqa: F811
    manifest = json.loads((run_dir / "manifest.json").read_text())
    for seq, (name, at) in enumerate(
        (("Module 1: Setup", "2026-12-09T00:00:00Z"), ("Module 2: Deploy", "2026-12-09T00:00:30Z")),
        start=5,
    ):
        manifest["items"].append(
            {
                "seq": seq,
                "kind": "note",
                "summary": f"section: {name}",
                "recorded_at": at,
                "path": None,
                "data": {"kind": "section", "detail": name},
            }
        )
    (run_dir / "manifest.json").write_text(json.dumps(manifest))


def _fake_agent(monkeypatch, verdict):
    class FakeAgent:
        def __init__(self, **kw):
            pass

        def __call__(self, prompt, structured_output_model, limits):
            assert isinstance(verdict, structured_output_model)
            usage = {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}
            return SimpleNamespace(
                structured_output=verdict,
                stop_reason="end_turn",
                metrics=SimpleNamespace(accumulated_usage=usage),
            )

    monkeypatch.setattr(judge, "Agent", FakeAgent)


def test_workshop_minutes_come_from_section_notes(run_dir, monkeypatch):  # noqa: F811
    _charter_purpose(run_dir, "workshop")
    _add_sections(run_dir)
    model = verdict_model("workshop")
    verdict = model(
        goal_achieved="partially",
        goal_assessment="Module 2 failed (#2).",
        assessment={
            "workshop": {
                "sections": [
                    {"name": "Module 1: Setup", "outcome": "completed", "evidence": [2, 99]},
                    {"name": "module 2 - deploy", "outcome": "not_completed"},
                    {"name": "Module 3: Clean up", "outcome": "not_reached"},
                ]
            }
        },
    )
    _fake_agent(monkeypatch, verdict)
    report = judge.judge_run(run_dir, model=None, model_id="judge-model")
    sections = report["assessment"]["workshop"]["sections"]
    assert [s.get("minutes") for s in sections] == [0.5, 0.5, None]
    assert sections[0]["evidence"] == [2]  # unknown evidence numbers are dropped
    assert report["assessment"]["workshop"]["total_minutes"] == 1.0
    config.validate("report", report)
    text = (run_dir / "report.json").read_text()
    md = render(json.loads((run_dir / "manifest.json").read_text()), json.loads(text))
    assert "## Workshop" in md and "| Module 3: Clean up | not_reached |" in md


ASSESSMENTS = {
    "doc-review": {
        "doc_coverage": [
            {"step": "Create a bucket", "status": "covered", "evidence": [2]},
            {"step": "Set tags", "status": "missing"},
        ]
    },
    "reproduce": {
        "reproduction": {
            "reproduced": "yes",
            "conditions": "us-west-2",
            "steps": ["aws s3 ls"],
            "evidence": [2],
        }
    },
    "demo": {
        "demo_plan": [
            {"step": "Module 1: Setup", "filmable": "yes", "end_screen": "list", "evidence": [2]},
            {"step": "Deploy", "filmable": "route_around", "reason": "a 20-minute wait"},
        ]
    },
    "permission": {
        "permission_checks": [
            {
                "action": "Delete other buckets is denied",
                "expected": "denied",
                "observed": "allowed",
            },
            {"action": "List buckets is allowed", "expected": "allowed", "observed": "allowed"},
        ]
    },
}


@pytest.mark.parametrize("purpose", sorted(ASSESSMENTS))
def test_assessments_validate_and_render(run_dir, monkeypatch, purpose):  # noqa: F811
    _charter_purpose(run_dir, purpose)
    model = verdict_model(purpose)
    verdict = model(goal_achieved="yes", goal_assessment="ok", assessment=ASSESSMENTS[purpose])
    _fake_agent(monkeypatch, verdict)
    report = judge.judge_run(run_dir, model=None, model_id="judge-model")
    assert report["assessment"]["purpose"] == purpose
    md = render(json.loads((run_dir / "manifest.json").read_text()), report)
    expected = {
        "doc-review": "The guide covered 1 of 2 step(s)",
        "reproduce": "- Reproduced: **yes** (#2)",
        "permission": "**1 action(s) expected to be denied were allowed.**",
        "demo": "1 of 2 step(s) can be filmed as rehearsed",
    }[purpose]
    assert expected in md


def test_report_schema_rejects_a_mismatched_assessment():
    report = {
        "run_id": "r",
        "judged_at": "t",
        "judge": {"model": "m", "rubric": "test"},
        "goal_achieved": "yes",
        "goal_assessment": "",
        "findings": [],
        "needs_human_confirmation": [],
        "assessment": {"purpose": "workshop", "doc_coverage": []},
    }
    with pytest.raises(config.ValidationError):
        config.validate("report", report)
