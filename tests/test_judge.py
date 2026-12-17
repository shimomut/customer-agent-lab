import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from customer_agent_lab import config, lab
from customer_agent_lab.agents.judge import judge
from customer_agent_lab.agents.judge.judge import (
    JudgeError,
    build_judge_prompt,
    load_charter_for_run,
    load_rubric,
    rubric_label,
    to_findings,
)
from customer_agent_lab.agents.judge.models import JudgedFinding, JudgeVerdict
from customer_agent_lab.agents.judge.tools import RunEvidence, make_judge_tools
from customer_agent_lab.report import render, write_report

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = REPO_ROOT / "products/example"
PNG = b"\x89PNG\r\n\x1a\nfake"


@pytest.fixture
def run_dir(tmp_path):
    d = tmp_path / "20261209T000000Z-abcdef"
    (d / "evidence").mkdir(parents=True)
    lab.bundle(lab.load(EXAMPLE / "first-time-setup"), d / "inputs")
    (d / "evidence/0001-guide.md").write_text(
        "# Getting started\nIntro\n## Step 1: Create a bucket\nUse create-bucket.\n"
    )
    (d / "evidence/0002-command.json").write_text(json.dumps({"stdout": "ok", "exit_code": 0}))
    (d / "evidence/0003-screenshot.png").write_bytes(PNG)
    manifest = {
        "run_id": d.name,
        "test": {
            "name": "first-time-setup",
            "product": "example",
            "sha256": lab.bundle_sha256(d / "inputs"),
        },
        "guide": [
            {
                "type": "url",
                "value": "https://docs.example.com/start",
                "sha256": "2" * 64,
                "path": "evidence/0001-guide.md",
            }
        ],
        "conditions": {
            "models": {"customer_agent": "m1"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "local",
            "repeat_index": 1,
        },
        "started_at": "2026-12-09T00:00:00Z",
        "ended_at": "2026-12-09T00:01:00Z",
        "elapsed_seconds": 60,
        "outcome": {"status": "achieved", "reported_by": "agent", "summary": "done"},
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        "items": [
            {
                "seq": 1,
                "kind": "guide",
                "summary": "guide page",
                "recorded_at": "t",
                "path": "evidence/0001-guide.md",
                "data": {},
            },
            {
                "seq": 2,
                "kind": "command",
                "summary": "exit 0: aws s3 ls",
                "recorded_at": "t",
                "path": "evidence/0002-command.json",
                "data": {"exit_code": 0},
            },
            {
                "seq": 3,
                "kind": "screenshot",
                "summary": "after click",
                "recorded_at": "t",
                "path": "evidence/0003-screenshot.png",
                "data": {},
            },
            {
                "seq": 4,
                "kind": "note",
                "summary": "doc_gap: x",
                "recorded_at": "t",
                "path": None,
                "data": {"kind": "doc_gap", "detail": "No | CLI steps"},
            },
        ],
    }
    config.validate("manifest", manifest)
    (d / "manifest.json").write_text(json.dumps(manifest))
    return d


def _finding(severity, seqs=(2,), **kw):
    base = {
        "category": "documentation",
        "title": f"{severity} issue",
        "goal_impact": "x",
        "actual": "y",
        "evidence_seqs": list(seqs),
        "confidence": "medium",
    }
    return JudgedFinding(severity=severity, **{**base, **kw})


def test_rubric_loading():
    assert "agent-failure" in load_rubric("test")
    with pytest.raises(JudgeError, match="no Judge rubric"):
        load_rubric("demo")


def test_charter_comes_from_the_runs_own_inputs(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    charter = load_charter_for_run(run_dir, manifest)
    assert charter["id"] == "first-time-setup" and charter["purpose"] == "test"
    manifest["test"]["sha256"] = "f" * 64
    with pytest.raises(JudgeError, match="does not match"):
        load_charter_for_run(run_dir, manifest)
    (run_dir / "inputs" / "lab.yaml").unlink()
    with pytest.raises(JudgeError, match=r"no inputs/lab\.yaml"):
        load_charter_for_run(run_dir, manifest)  # no repository checkout is assumed


def test_rubric_label_names_the_tests_own_file(tmp_path):
    d = tmp_path / "run"
    lab.bundle(lab.load(EXAMPLE / "share-with-teammate"), d / "inputs")
    assert rubric_label({"purpose": "test"}, d) == "share-with-teammate/judge/rubric.md (test)"
    assert rubric_label({"purpose": "test"}, tmp_path) == "test (built-in)"


def test_prompt_treats_agent_claims_as_claims(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    charter = load_charter_for_run(run_dir, manifest)
    prompt = build_judge_prompt(charter, load_rubric("test"))
    assert charter["goal"] in prompt
    assert "claims to check" in prompt
    assert "search the guide yourself" in prompt


def test_to_findings_orders_ids_and_maps_evidence(run_dir):
    ev = RunEvidence(run_dir, json.loads((run_dir / "manifest.json").read_text()))
    verdict = JudgeVerdict(
        goal_achieved="yes",
        goal_assessment="ok",
        findings=[_finding("low"), _finding("high", seqs=(3, 99)), _finding("info", seqs=(4,))],
    )
    findings = to_findings(verdict, ev)
    assert [(f["id"], f["severity"]) for f in findings] == [
        ("F-001", "high"),
        ("F-002", "low"),
        ("F-003", "info"),
    ]
    assert findings[0]["evidence"] == ["evidence/0003-screenshot.png"]
    assert findings[2]["evidence"] == ["manifest item #4"]


def test_judge_tools_read_only_and_confined(run_dir):
    ev = RunEvidence(run_dir, json.loads((run_dir / "manifest.json").read_text()))
    list_evidence, read_evidence, view_screenshot, search_guide, read_section = make_judge_tools(ev)
    assert [i["seq"] for i in list_evidence(kind="command")] == [2]
    assert '"stdout": "ok"' in read_evidence(seq=2)["content"]
    assert "content" not in read_evidence(seq=3)
    assert "error" in read_evidence(seq=42)
    shot = view_screenshot(seq=3)
    assert shot["content"][1]["image"]["source"]["bytes"] == PNG
    assert view_screenshot(seq=2)["status"] == "error"
    assert search_guide(query="create bucket")[0]["heading"] == "Step 1: Create a bucket"
    assert read_section(index=1)["text"].strip() == "Use create-bucket."
    with pytest.raises(ValueError, match="outside the run directory"):
        ev.file("../../etc/passwd")


def _report(findings):
    return {
        "run_id": "20261209T000000Z-abcdef",
        "judged_at": "2026-12-09T00:02:00Z",
        "judge": {
            "model": "judge-model",
            "rubric": "test",
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        },
        "goal_achieved": "partially",
        "goal_assessment": "Bucket created (#2) but download not verified.",
        "value_assessment": [{"value": "Few steps", "experienced": "yes", "notes": "4 | cmds"}],
        "findings": findings,
        "needs_human_confirmation": [f["id"] for f in findings if f["severity"] == "high"],
        "exploration": {
            "stuck_points": [],
            "guesses_beyond_guide": ["region choice"],
            "agent_failures": [],
            "focus_coverage": "errors: one seen",
        },
    }


def test_render_report(run_dir):
    ev = RunEvidence(run_dir, json.loads((run_dir / "manifest.json").read_text()))
    findings = to_findings(
        JudgeVerdict(
            goal_achieved="partially",
            goal_assessment="x",
            findings=[_finding("high", steps_to_reproduce=["a", "b"])],
        ),
        ev,
    )
    report = _report(findings)
    config.validate("report", report)
    (run_dir / "report.json").write_text(json.dumps(report))
    md = write_report(run_dir).read_text()
    for heading in (
        "## 1. Summary",
        "## 2. Run conditions",
        "## 3. Findings",
        "## 4. Finding details",
        "## 5. Confirmed behavior",
        "## 6. Exploration log",
        "## 7. Appendix",
    ):
        assert heading in md
    assert "| Goal achieved (Judge) | **partially** |" in md
    assert "high: 1" in md and "| Needs human confirmation | F-001 |" in md
    assert "  1. a\n  2. b" in md
    assert "4 \\| cmds" in md  # table cells are escaped
    assert "- region choice" in md
    assert "#4 Documentation gap (claimed by the agent): No | CLI steps" in md
    assert "120 tokens" in md


def test_render_lists_judge_references(run_dir):
    report = _report([])
    report["judge"]["references"] = [{"name": "behavior.md", "sha256": "ab" * 32}]
    config.validate("report", report)
    (run_dir / "report.json").write_text(json.dumps(report))
    assert (
        "- Judge references: behavior.md (sha256 `abababababab`)"
        in write_report(run_dir).read_text()
    )


def test_render_without_findings(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    md = render(manifest, _report([]))
    assert "No findings." in md
    assert "Needs human confirmation" not in md


def fake_judge(monkeypatch, verdict, seen=None):
    """Replace the Strands agent with one that returns ``verdict`` (no model call)."""

    class FakeAgent:
        def __init__(self, **kw):
            if seen is not None:
                seen.append(kw["system_prompt"])

        def __call__(self, prompt, structured_output_model, limits):
            usage = {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2}
            return SimpleNamespace(
                structured_output=verdict,
                stop_reason="end_turn",
                metrics=SimpleNamespace(accumulated_usage=usage),
            )

    monkeypatch.setattr(judge, "Agent", FakeAgent)


def test_prompt_keeps_findings_for_problems(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    prompt = build_judge_prompt(load_charter_for_run(run_dir, manifest), load_rubric("test"))
    assert "notable positives" not in prompt
    assert "Findings are for problems only" in prompt and "confirmations" in prompt


def test_confirmed_behavior_is_not_a_finding(run_dir, monkeypatch):
    verdict = JudgeVerdict(
        goal_achieved="yes",
        goal_assessment="ok (#2)",
        value_assessment=[
            {"value": "Few steps", "experienced": "yes", "notes": "4 cmds", "evidence": [2, 99]}
        ],
        confirmations=[
            {"behavior": "Timings match the guide", "matches": "behavior.md", "evidence": [2]},
            {"behavior": "Unsupported claim", "evidence": [99]},
        ],
        findings=[_finding("low")],
    )
    fake_judge(monkeypatch, verdict)
    report = judge.judge_run(run_dir, model=None, model_id="judge-model")
    config.validate("report", report)
    assert report["value_assessment"][0]["evidence"] == [2]
    assert [c["behavior"] for c in report["confirmations"]] == ["Timings match the guide"]
    md = write_report(run_dir).read_text()
    details, confirmed = md.index("## 4. Finding details"), md.index("## 5. Confirmed behavior")
    assert details < confirmed < md.index("## 6. Exploration log")
    assert "| Timings match the guide | behavior.md |  | #2 |" in md
    assert "| Few steps | yes | 4 cmds | #2 |" in md
    assert "| Findings | 1 (critical: 0, high: 0, medium: 0, low: 1, info: 0) |" in md
    assert "| Promised values experienced | 1 of 1 |" in md
    assert "Timings match" not in md[: md.index("## 5. Confirmed behavior")]


def test_render_without_confirmations(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    report = _report([])
    del report["value_assessment"]
    assert "## 5. Confirmed behavior\n\nNothing recorded." in render(manifest, report)
