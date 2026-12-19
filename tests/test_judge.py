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
    assert "test-setup" in load_rubric("test") and "agent-failure" not in load_rubric("test")
    with pytest.raises(JudgeError, match="no Judge rubric"):
        load_rubric("no-such-purpose")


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
        "## 5. Test setup, agent, and harness",
        "## 6. Confirmed behavior",
        "## 7. Exploration log",
        "## 8. Appendix",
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


def test_render_says_when_context_was_summarized(run_dir):
    """#50: the reader learns that later turns saw a summary, not the conversation."""
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert "Customer Agent context" not in render(manifest, _report([]))  # older runs
    manifest["context"] = {
        "turns": 90,
        "summarizations": 1,
        "summarized_at_turns": [61],
        "messages_summarized": 48,
    }
    config.validate("manifest", manifest)
    assert (
        "| Customer Agent context | summarized once, first after turn 61 of 90; "
        "48 messages replaced by summaries (see `agent_transcript.jsonl`) |"
    ) in render(manifest, _report([]))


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
    details, confirmed = md.index("## 4. Finding details"), md.index("## 6. Confirmed behavior")
    assert details < confirmed < md.index("## 7. Exploration log")
    assert "| Timings match the guide | behavior.md |  | #2 |" in md
    assert "| Few steps | yes | 4 cmds | #2 |" in md
    assert "| Findings | 1 (critical: 0, high: 0, medium: 0, low: 1, info: 0) |" in md
    assert "| Promised values experienced | 1 of 1 |" in md
    assert "Timings match" not in md[: md.index("## 6. Confirmed behavior")]


def test_render_without_confirmations(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    report = _report([])
    del report["value_assessment"]
    assert "## 6. Confirmed behavior\n\nNothing recorded." in render(manifest, report)


# --- re-judging with other rubric and references (#56, ADR 0020) ---------------------


def _tree_digest(path):
    return {
        p.relative_to(path).as_posix(): p.read_bytes()
        for p in sorted(path.rglob("*"))
        if p.is_file()
    }


def _share_run(tmp_path, run_dir):
    """A run of a copy of the example's share-with-teammate test (rubric + references)."""
    import shutil

    product = tmp_path / "example"
    shutil.copytree(EXAMPLE, product)
    test_dir = product / "share-with-teammate"
    d = tmp_path / "20261210T000000Z-5ba7ed"
    shutil.copytree(run_dir / "evidence", d / "evidence")
    lab.bundle(lab.load(test_dir), d / "inputs")
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["run_id"] = d.name
    manifest["test"] = {
        "name": "share-with-teammate",
        "product": "example",
        "sha256": lab.bundle_sha256(d / "inputs"),
    }
    (d / "manifest.json").write_text(json.dumps(manifest))
    return d, test_dir


def _verdict():
    return JudgeVerdict(goal_achieved="yes", goal_assessment="ok", findings=[_finding("low")])


def test_rejudge_with_files_keeps_the_earlier_report_and_the_inputs(run_dir, monkeypatch):
    prompts = []
    fake_judge(monkeypatch, _verdict(), prompts)
    first = judge.judge_run(run_dir, model=None, model_id="judge-model")
    assert first["judge"]["inputs"] == {"source": "run"}
    assert "previous_report" not in first
    before = _tree_digest(run_dir / "inputs"), _tree_digest(run_dir / "evidence")

    rubric = run_dir.parent / "new-rubric.md"
    rubric.write_text("# Rubric: revised\nTimings within 5 minutes are expected.\n")
    note = run_dir.parent / "behavior.md"
    note.write_text("Uploads finish in under a minute.\n")
    inputs = lambda d, c, m: judge.file_inputs(d, c, rubric, [note])  # noqa: E731
    second = judge.judge_run(run_dir, model=None, model_id="judge-model", inputs=inputs)

    assert "Timings within 5 minutes" in prompts[-1] and "Uploads finish" in prompts[-1]
    assert (_tree_digest(run_dir / "inputs"), _tree_digest(run_dir / "evidence")) == before
    stamp = first["judged_at"].replace("-", "").replace(":", "")
    kept = run_dir / f"report.{stamp}.json"
    assert json.loads(kept.read_text()) == first
    assert second["previous_report"] == kept.name
    j = second["judge"]
    assert j["rubric"] == "new-rubric.md (file)"
    assert j["rubric_sha256"] == judge.hashlib.sha256(rubric.read_bytes()).hexdigest()
    assert j["references"] == [
        {"name": "behavior.md", "sha256": judge.hashlib.sha256(note.read_bytes()).hexdigest()}
    ]
    assert j["inputs"]["source"] == "files"
    copies = run_dir / j["inputs"]["dir"]
    assert (copies / "rubric.md").read_text() == rubric.read_text()
    assert (copies / "references/behavior.md").read_text() == note.read_text()
    config.validate("report", second)
    md = write_report(run_dir).read_text()
    assert "- Judge inputs: re-judged with files given on the command line" in md
    assert f"earlier report kept as `{kept.name}`" in md

    # Re-judging again keeps both earlier reports, even within the same second.
    judge.judge_run(run_dir, model=None, model_id="judge-model")
    assert len(list(run_dir.glob("report.*.json"))) == 2


def test_rejudge_with_only_a_rubric_keeps_the_runs_references(tmp_path, run_dir, monkeypatch):
    d, _ = _share_run(tmp_path, run_dir)
    charter = load_charter_for_run(d, json.loads((d / "manifest.json").read_text()))
    rubric = tmp_path / "r.md"
    rubric.write_text("# Rubric\n")
    chosen = judge.file_inputs(d, charter, rubric=rubric)
    assert [r.name for r in chosen.references] == ["s3-sharing-notes.md"]
    assert chosen.rubric == "# Rubric\n"


def test_rejudge_inputs_from_the_tests_current_lab_yaml(tmp_path, run_dir, monkeypatch):
    d, test_dir = _share_run(tmp_path, run_dir)
    before = _tree_digest(d / "inputs")
    (test_dir / "judge/rubric.md").write_text("# Rubric: updated\nSlow listing is expected.\n")
    (test_dir / "judge/s3-sharing-notes.md").write_text("Presigned URLs last 1 hour.\n")
    prompts = []
    fake_judge(monkeypatch, _verdict(), prompts)
    report = judge.judge_run(
        d,
        model=None,
        model_id="judge-model",
        inputs=lambda rd, c, m: judge.test_inputs(c, m, test_dir),
    )
    assert "Slow listing is expected" in prompts[-1] and "1 hour" in prompts[-1]
    assert _tree_digest(d / "inputs") == before
    j = report["judge"]
    assert j["inputs"]["source"] == "test" and j["inputs"]["test"] == "share-with-teammate"
    assert j["rubric"] == "share-with-teammate/judge/rubric.md (test)"
    assert j["references"][0]["name"] == "s3-sharing-notes.md"
    assert (d / j["inputs"]["dir"] / "rubric.md").read_text().startswith("# Rubric: updated")
    md = write_report(d).read_text()
    assert "current rubric and references of `share-with-teammate`" in md


def test_rejudge_inputs_from_another_test_is_refused(tmp_path, run_dir):
    d, test_dir = _share_run(tmp_path, run_dir)
    manifest = json.loads((d / "manifest.json").read_text())
    charter = load_charter_for_run(d, manifest)
    with pytest.raises(JudgeError, match="but the run is of example/share-with-teammate"):
        judge.test_inputs(charter, manifest, test_dir.parent / "first-time-setup")


def test_rejudge_reference_files_are_checked(run_dir, tmp_path):
    charter = load_charter_for_run(run_dir, json.loads((run_dir / "manifest.json").read_text()))
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe")
    with pytest.raises(JudgeError, match="not UTF-8"):
        judge.file_inputs(run_dir, charter, refs=[bad])
    with pytest.raises(JudgeError, match="not found"):
        judge.file_inputs(run_dir, charter, refs=[tmp_path / "missing.md"])


def test_cli_judge_passes_the_chosen_inputs(run_dir, tmp_path, monkeypatch):
    from customer_agent_lab import cli, runner

    seen = []
    monkeypatch.setattr(
        runner, "judge_and_report", lambda d, m, mid, inputs=None: seen.append(inputs) or d
    )
    monkeypatch.setattr("customer_agent_lab.models.bedrock_model", lambda *a, **k: None)
    rubric = tmp_path / "r.md"
    rubric.write_text("# R\n")
    argv = ["judge", str(run_dir), "--model", "m", "--rubric", str(rubric)]
    assert cli.main(argv) == 0
    manifest = json.loads((run_dir / "manifest.json").read_text())
    charter = load_charter_for_run(run_dir, manifest)
    assert seen[0](run_dir, charter, manifest).rubric == "# R\n"
    both = [*argv, "--inputs-from", str(EXAMPLE / "first-time-setup")]
    assert cli.main(both) == 2


def test_usage_line_shows_prompt_cache_tokens():
    """Cache reads and writes are listed so the input count adds up (#61)."""
    from customer_agent_lab.report import _usage_line

    line = _usage_line(
        {
            "input_tokens": 318,
            "output_tokens": 47140,
            "total_tokens": 17001563,
            "cache_read_input_tokens": 16500000,
            "cache_write_input_tokens": 454105,
        }
    )
    assert line == (
        "17,001,563 tokens (318 in, 16,500,000 cache read, 454,105 cache write / 47,140 out)"
    )
    assert _usage_line({"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}) == (
        "15 tokens (10 in / 5 out)"
    )


def test_not_tested_steps_are_listed_apart_from_findings(run_dir, monkeypatch):
    """#76: where coverage ends, not counted as findings."""
    manifest = json.loads((run_dir / "manifest.json").read_text())
    prompt = build_judge_prompt(load_charter_for_run(run_dir, manifest), load_rubric("test"))
    assert "not_tested" in prompt
    verdict = JudgeVerdict(
        goal_achieved="partially",
        goal_assessment="most steps (#2)",
        not_tested=[
            {
                "step": "Open TensorBoard | through a port forward",
                "reason": "no_tool",
                "detail": "no forward",
                "guide_reference": "guide.md#tensorboard",
                "evidence": [2, 99],
            }
        ],
        findings=[_finding("low")],
    )
    fake_judge(monkeypatch, verdict)
    report = judge.judge_run(run_dir, model=None, model_id="judge-model")
    config.validate("report", report)
    assert report["not_tested"][0]["evidence"] == [2]
    md = write_report(run_dir).read_text()
    assert md.index("## 6. Confirmed behavior") < md.index("## Not tested")
    assert md.index("## Not tested") < md.index("## 7. Exploration log")
    assert (
        "| Open TensorBoard \\| through a port forward | no tool for it | no forward | "
        "guide.md#tensorboard | #2 |" in md
    )
    assert "| Guide steps not tested | 1 (see Not tested) |" in md
    assert "| Findings | 1 (critical: 0, high: 0, medium: 0, low: 1, info: 0) |" in md


def test_no_not_tested_section_without_steps(run_dir):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert "## Not tested" not in render(manifest, _report([]))


def test_steps_through_a_substitute_are_named_in_the_header(run_dir):
    """ADR 0029: the report says which steps did not follow the customer's exact path."""
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["items"].append(
        {
            "seq": 50,
            "kind": "command",
            "summary": "build_image",
            "recorded_at": manifest["items"][-1]["recorded_at"],
            "path": None,
            "data": {"substitute": "image_build", "status": "pushed"},
        }
    )
    md = render(manifest, _report([]))
    assert "- Substitutes (harness; not the customer's exact path): image_build pushed (#50)" in md
