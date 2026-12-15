"""The Judge (D3): an independent agent that sees only the charter, the guide snapshots,
and the evidence manifest of a run, and determines findings and severities.

It never sees the Customer Agent's conversation (agent_transcript.json) or its
credentials, and it has no tools that touch the test account.
"""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from strands import Agent
from strands.models import Model
from strands.tools.executors import SequentialToolExecutor

from customer_agent_lab import config, references
from customer_agent_lab.agents.judge.models import SEVERITY_ORDER, JudgeVerdict
from customer_agent_lab.agents.judge.tools import RunEvidence, make_judge_tools
from customer_agent_lab.evidence import utcnow

CHARTER_SNAPSHOT = "inputs/charter.yaml"
CONFIRM_SEVERITIES = ("critical", "high")


class JudgeError(RuntimeError):
    pass


RUBRIC_SNAPSHOT = Path("inputs") / "rubric.md"


def load_rubric(purpose: str, run_dir: Path | None = None) -> str:
    """The product's rubric snapshotted into the run (ADR 0007) if present, else built-in."""
    if run_dir is not None and (run_dir / RUBRIC_SNAPSHOT).is_file():
        return (run_dir / RUBRIC_SNAPSHOT).read_text(encoding="utf-8")
    path = resources.files("customer_agent_lab.agents.judge") / "rubrics" / f"{purpose}.md"
    if not path.is_file():
        raise JudgeError(f"no Judge rubric for purpose '{purpose}' yet")
    return path.read_text(encoding="utf-8")


def rubric_label(charter: dict[str, Any], run_dir: Path) -> str:
    """Which rubric the Judge used, for the report."""
    if not (run_dir / RUBRIC_SNAPSHOT).is_file():
        return f"{charter['purpose']} (built-in)"
    if name := charter.get("rubric"):
        return f"{name} (charter)"
    return f"{charter['purpose']} (product)"


def load_charter_for_run(
    run_dir: Path, manifest: dict[str, Any], fallbacks: list[Path] | tuple[Path, ...] = ()
) -> dict:
    """Load the exact charter version the run used: the run's snapshot, else one of the
    given charter files with the same sha256 (for runs recorded without a snapshot)."""
    want = manifest["charter"]["sha256"]
    candidates = [run_dir / CHARTER_SNAPSHOT, *fallbacks]
    for path in candidates:
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == want:
            charter = yaml.safe_load(path.read_text(encoding="utf-8"))
            config.validate("charter", charter, source=str(path))
            return charter
    raise JudgeError(f"no charter file matching sha256 {want[:12]}... for run {run_dir.name}")


def _references_section(refs: list[references.Reference]) -> str:
    if not refs:
        return ""
    parts = [
        "# Reference material (for you only)",
        "The product team gave you these notes. The customer did not have them and the guide",
        "may not say the same. Use them to judge what the product should do and what the",
        "results should be. Documentation findings still compare the evidence with the guide,",
        "not with these notes. Do not quote internal details from them in findings beyond",
        "what is needed to explain the issue.",
    ]
    for ref in refs:
        parts += ["", f"## {ref.name}", "", ref.text.strip()]
    return "\n".join(parts) + "\n"


def build_judge_prompt(
    charter: dict[str, Any], rubric: str, refs: list[references.Reference] | None = None
) -> str:
    return f"""\
You are an independent evaluator of a product test. A separate agent acted as a customer
and recorded evidence. You did not see its reasoning, and you must not take its word for
anything: its notes and its final summary are claims to check against the other
evidence (command output, screenshots, browser reports) and against the guide.

# The charter the customer followed
Persona: {charter["persona"]}
Goal: {charter["goal"]}
Values the product promises:
{_bullets(charter.get("value_to_verify"))}
Focus areas:
{_bullets(charter.get("focus"))}
Constraints (forbidden): {", ".join(charter.get("constraints", {}).get("forbidden_actions", []))}

{rubric}

{_references_section(refs or [])}
# How to work
1. list_evidence, then read the items that matter (read_evidence, view_screenshot).
2. Use search_guide / read_guide_section to establish what the guide says. Before
   accepting any claim that the guide is missing or wrong, search the guide yourself.
   If the guide does cover it, the issue is agent-failure, not documentation.
3. Decide whether the goal was achieved from the evidence itself.
4. Report each distinct issue once. Every finding must cite evidence item numbers that
   show it. Do not report anything the evidence does not support.
5. "expected" comes from the guide (cite guide_reference); "actual" from the evidence.
6. Also report violations of the charter's constraints (e.g. forbidden actions, untagged
   resources), and include notable positives as info findings only if useful.
7. Evidence items of kind "fault" are conditions the test harness created on purpose
   (the customer did not cause them, and did not see these items). Do not report a fault
   itself as a product bug. Judge how the product and the guide helped the customer
   notice the condition and recover from it.
"""


def _bullets(items: list[str] | None) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none)"


def to_findings(verdict: JudgeVerdict, ev: RunEvidence) -> list[dict[str, Any]]:
    """Order by severity, assign IDs, map evidence numbers to paths, validate."""
    ordered = sorted(verdict.findings, key=lambda f: SEVERITY_ORDER.index(f.severity))
    findings = []
    for n, f in enumerate(ordered, start=1):
        evidence = []
        for seq in f.evidence_seqs:
            item = ev.items.get(seq)
            if item is not None:
                evidence.append(item["path"] or f"manifest item #{seq}")
        if not evidence:
            evidence = ["(cited evidence not found in manifest)"]
        finding = {
            "id": f"F-{n:03d}",
            "severity": f.severity,
            "category": f.category,
            "title": f.title,
            "goal_impact": f.goal_impact,
            "steps_to_reproduce": f.steps_to_reproduce,
            "expected": f.expected,
            "actual": f.actual,
            "guide_reference": f.guide_reference,
            "evidence": evidence,
            "recommendation": f.recommendation,
            # A single run is never "high" confidence: that needs recurrence across runs
            # or human confirmation (docs/design.md, Findings and severity).
            "confidence": f.confidence,
        }
        config.validate("finding", finding, source=f"{ev.run_dir.name} {finding['id']}")
        findings.append(finding)
    return findings


def judge_run(
    run_dir: Path, model: Model, model_id: str, fallbacks: list[Path] | tuple[Path, ...] = ()
) -> dict[str, Any]:
    """Judge one run and write report.json. Returns the report."""
    manifest = config.load("manifest", run_dir / "manifest.json")
    charter = load_charter_for_run(run_dir, manifest, fallbacks)
    rubric = load_rubric(charter["purpose"], run_dir)
    refs = references.load(run_dir)
    ev = RunEvidence(run_dir, manifest)

    agent = Agent(
        model=model,
        tools=make_judge_tools(ev),
        system_prompt=build_judge_prompt(charter, rubric, refs),
        callback_handler=None,
        name="judge",
        tool_executor=SequentialToolExecutor(),
        trace_attributes={"run_id": manifest["run_id"], "role": "judge"},
    )
    result = agent(
        "Evaluate this run. The runner recorded this outcome reported by the customer "
        f"agent (a claim, not a fact): {manifest['outcome']}",
        structured_output_model=JudgeVerdict,
        limits={"turns": 60},
    )
    verdict = result.structured_output
    if not isinstance(verdict, JudgeVerdict):
        raise JudgeError(f"Judge returned no verdict (stop reason: {result.stop_reason})")

    findings = to_findings(verdict, ev)
    u = result.metrics.accumulated_usage
    report = {
        "run_id": manifest["run_id"],
        "judged_at": utcnow(),
        "judge": {
            "model": model_id,
            "rubric": rubric_label(charter, run_dir),
            "references": [{"name": r.name, "sha256": r.sha256} for r in refs],
            "usage": {
                "input_tokens": int(u.get("inputTokens", 0)),
                "output_tokens": int(u.get("outputTokens", 0)),
                "total_tokens": int(u.get("totalTokens", 0)),
            },
        },
        "goal_achieved": verdict.goal_achieved,
        "goal_assessment": verdict.goal_assessment,
        "value_assessment": [v.model_dump() for v in verdict.value_assessment],
        "findings": findings,
        "needs_human_confirmation": [
            f["id"] for f in findings if f["severity"] in CONFIRM_SEVERITIES
        ],
        "exploration": verdict.exploration.model_dump(),
    }
    config.validate("report", report, source=f"{run_dir.name}/report.json")
    (run_dir / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report
