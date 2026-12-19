"""The Judge (D3): an independent agent that sees only the charter, the guide snapshots,
and the evidence manifest of a run, and determines findings and severities.

It never sees the Customer Agent's conversation (agent_transcript.jsonl) or its
credentials, and it has no tools that touch the test account.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from strands import Agent
from strands.models import Model
from strands.tools.executors import SequentialToolExecutor

from customer_agent_lab import config, lab, references
from customer_agent_lab.agents.judge.models import SEVERITY_ORDER, JudgeVerdict, verdict_model
from customer_agent_lab.agents.judge.tools import RunEvidence, make_judge_tools
from customer_agent_lab.evidence import utcnow

INPUTS = "inputs"  # the run's inputs bundle (ADR 0013)
CONFIRM_SEVERITIES = ("critical", "high")


class JudgeError(RuntimeError):
    pass


RUBRIC_SNAPSHOT = Path("inputs") / "rubric.md"


def load_rubric(purpose: str, run_dir: Path | None = None) -> str:
    """The test's rubric from the run's inputs (ADR 0008) if present, else built-in."""
    if run_dir is not None and (run_dir / RUBRIC_SNAPSHOT).is_file():
        return (run_dir / RUBRIC_SNAPSHOT).read_text(encoding="utf-8")
    path = resources.files("customer_agent_lab.agents.judge") / "rubrics" / f"{purpose}.md"
    if not path.is_file():
        raise JudgeError(f"no Judge rubric for purpose '{purpose}' yet")
    return path.read_text(encoding="utf-8")


def rubric_label(charter: dict[str, Any], run_dir: Path) -> str:
    """Which rubric the Judge used, for the report: built-in, or the test's own file."""
    if not (run_dir / RUBRIC_SNAPSHOT).is_file():
        return f"{charter['purpose']} (built-in)"
    sources = run_dir / INPUTS / lab.SOURCES
    if sources.is_file():
        for f in json.loads(sources.read_text(encoding="utf-8")).get("files", []):
            if f.get("path") == lab.BUNDLE_RUBRIC:
                return f"{f['source']} (test)"
    return "rubric.md (test)"


JUDGE_INPUTS_DIR = "judge-inputs"  # copies of the files a re-judge used (ADR 0020)


@dataclass(frozen=True)
class JudgeInputs:
    """What the Judge judges with besides the charter, guide, and evidence."""

    rubric: str
    rubric_label: str
    references: list[references.Reference] = field(default_factory=list)
    source: str = "run"  # run (inputs/), files (--rubric/--references), test (--inputs-from)
    test: str | None = None  # for source test: the test directory's label

    @property
    def rubric_sha256(self) -> str:
        return hashlib.sha256(self.rubric.encode("utf-8")).hexdigest()


def run_inputs(run_dir: Path, charter: dict[str, Any]) -> JudgeInputs:
    """The rubric and references the run recorded (the default)."""
    return JudgeInputs(
        load_rubric(charter["purpose"], run_dir),
        rubric_label(charter, run_dir),
        references.load(run_dir),
    )


def file_inputs(
    run_dir: Path,
    charter: dict[str, Any],
    rubric: Path | None = None,
    refs: list[Path] | None = None,
) -> JudgeInputs:
    """``--rubric`` and/or ``--references``; what is not given comes from the run."""
    base = run_inputs(run_dir, charter)
    try:
        text = rubric.read_text(encoding="utf-8") if rubric is not None else base.rubric
        loaded = references.read_files(refs) if refs is not None else base.references
    except (OSError, UnicodeDecodeError, references.ReferenceError) as e:
        raise JudgeError(str(e)) from e
    label = f"{rubric.name} (file)" if rubric is not None else base.rubric_label
    return JudgeInputs(text, label, loaded, source="files")


def test_inputs(charter: dict[str, Any], manifest: dict[str, Any], test_dir: Path) -> JudgeInputs:
    """``--inputs-from``: the current rubric and references of the run's test, taken from
    its merged lab.yaml. The charter stays the one the run recorded."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "inputs"
            settings = lab.bundle(lab.load(test_dir), bundle)
            want = manifest["test"]
            got = {"name": settings["name"], "product": settings["tags"]["product"]}
            if got != {"name": want["name"], "product": want["product"]}:
                raise JudgeError(
                    f"{test_dir} is test {got['product']}/{got['name']}, but the run is of "
                    f"{want['product']}/{want['name']}"
                )
            references.resolve(bundle, lab.product_view(settings), lab.charter_view(settings))
            sources = json.loads((bundle / lab.SOURCES).read_text(encoding="utf-8"))
            return JudgeInputs(
                load_rubric(charter["purpose"], bundle.parent),
                rubric_label(charter, bundle.parent),
                references.load(bundle.parent),
                source="test",
                test=sources.get("test_dir"),
            )
    except (lab.LabError, config.ValidationError, references.ReferenceError, OSError) as e:
        raise JudgeError(str(e)) from e


def _stamp(timestamp: str) -> str:
    """A judged_at timestamp as a file name part: 2026-12-09T00:02:00Z -> 20261209T000200Z."""
    return re.sub(r"[^0-9A-Za-z]", "", timestamp) or "unknown"


def _unused(path: Path) -> Path:
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def keep_previous_report(run_dir: Path) -> str | None:
    """Rename an existing report.json to report.<judged_at>.json. Returns the new name."""
    current = run_dir / "report.json"
    if not current.is_file():
        return None
    try:
        judged_at = json.loads(current.read_text(encoding="utf-8")).get("judged_at", "")
    except ValueError:
        judged_at = ""
    target = _unused(run_dir / f"report.{_stamp(str(judged_at))}.json")
    current.rename(target)
    return target.name


def _keep_inputs(run_dir: Path, inputs: JudgeInputs, started: str) -> str:
    """Copy the rubric and references of a re-judge into judge-inputs/<time>/."""
    dest = _unused(run_dir / JUDGE_INPUTS_DIR / _stamp(started))
    (dest / lab.BUNDLE_REFERENCES).mkdir(parents=True)
    (dest / lab.BUNDLE_RUBRIC).write_text(inputs.rubric, encoding="utf-8")
    for ref in inputs.references:
        (dest / lab.BUNDLE_REFERENCES / ref.name).write_text(ref.text, encoding="utf-8")
    return dest.relative_to(run_dir).as_posix() + "/"


def load_charter_for_run(run_dir: Path, manifest: dict[str, Any]) -> dict:
    """The charter from the run's own inputs bundle; its sha256 must match the manifest."""
    bundle = run_dir / INPUTS
    want = manifest["test"]["sha256"]
    if not (bundle / lab.FILE_NAME).is_file():
        raise JudgeError(f"run {run_dir.name} has no {INPUTS}/{lab.FILE_NAME}")
    if lab.bundle_sha256(bundle) != want:
        raise JudgeError(
            f"{INPUTS}/{lab.FILE_NAME} of run {run_dir.name} does not match sha256 "
            f"{want[:12]}... in the manifest"
        )
    return lab.charter_view(lab.read_bundle(bundle))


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


def _clients_section(clients: dict[str, Any] | None) -> str:
    """The client versions the customer's commands ran with (#55, ADR 0021)."""
    if not clients:
        return ""
    from customer_agent_lab.report import clients_line

    return (
        "# Client versions (run conditions)\n"
        f"The customer's commands ran with: {clients_line(clients)}.\n"
    )


def build_judge_prompt(
    charter: dict[str, Any],
    rubric: str,
    refs: list[references.Reference] | None = None,
    clients: dict[str, Any] | None = None,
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
{_clients_section(clients)}
# How to work
1. list_evidence, then read the items that matter (read_evidence, view_screenshot).
2. Use search_guide / read_guide_section to establish what the guide says. Before
   accepting any claim that the guide is missing or wrong, search the guide yourself.
   If the guide does cover it, the issue is agent (the customer missed it), not
   documentation.
3. Decide whether the goal was achieved from the evidence itself. Use "blocked" when a
   gap in the test's setup (a test-setup finding) kept the goal from being evaluated, and
   say in goal_assessment how far the customer got before the block.
4. Report each distinct issue once. Every finding must cite evidence item numbers that
   show it. Do not report anything the evidence does not support.
5. "expected" comes from the guide (cite guide_reference); "actual" from the evidence.
6. Also report violations of the charter's constraints (e.g. forbidden actions, untagged
   resources).
7. Findings are for problems only. Do not report behavior that worked as a finding, at
   any severity. For each promised value, fill in value_assessment and cite the
   evidence. Put other notable behavior that the evidence shows working as the guide,
   the charter, or the reference material says (for example measured values that
   match) in confirmations, with evidence item numbers.
8. Evidence items of kind "fault" are conditions the test harness created on purpose
   (the customer did not cause them, and did not see these items). Do not report a fault
   itself as a product bug. Judge how the product and the guide helped the customer
   notice the condition and recover from it.
9. If the rubric has an Assessment section, fill in assessment exactly as it describes.
10. Decide whether each problem is about the product or about the run, from the evidence
   (never from the customer's own explanation). Run categories are not counted as
   product problems:
   - test-setup: the test's settings or test account stopped the customer, not the
     product. For example: navigation blocked because a site is not in the allowed sites
     (the browser reports blocked_navigation), an approval request denied, an action the
     customer's role is not given although the goal needs it (in a permission test, only
     outside the actions it probes), or information the customer needed that neither
     the charter nor the guide gives and that the test should have provided (an existing
     resource name, an account detail). Give a suggested_fix: where (lab_yaml,
     test_account, or cli_option), key (for example allowed_domains,
     charter.goal, budget.max_minutes_per_run, the IAM action, or --approve), and the
     change. The user decides whether to apply it.
   - agent: the customer made a mistake: misread the guide, skipped a step, gave up early.
   - harness: a tool of the test framework failed (a tool error, a page that could not
     be loaded or parsed) for reasons unrelated to the product.
   A product that denies what the guide says the customer may do is still a product
   finding (bug, documentation, or security), not test-setup.
11. List in not_tested every guide step on the way to the goal that the customer could
   not perform: notes of kind not_tested, and steps the evidence shows were skipped or
   impossible (for example a command the harness rejected as interactive). Give the
   reason and cite evidence. These show where the run's coverage ends; they are not
   findings. A step that failed because of the product is a finding, not not_tested.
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
        if f.suggested_fix is not None:  # test-setup only (ADR 0024)
            finding["suggested_fix"] = f.suggested_fix.model_dump()
        config.validate("finding", finding, source=f"{ev.run_dir.name} {finding['id']}")
        findings.append(finding)
    return findings


def _cited(entry: dict[str, Any], ev: RunEvidence) -> dict[str, Any]:
    """Keep only evidence numbers that exist in the manifest."""
    return {**entry, "evidence": [n for n in entry.get("evidence", []) if n in ev.items]}


def _minutes(start: str, end: str) -> float:
    from datetime import datetime

    a = datetime.fromisoformat(start.replace("Z", "+00:00"))
    b = datetime.fromisoformat(end.replace("Z", "+00:00"))
    return round(max((b - a).total_seconds(), 0) / 60, 1)


def _norm(text: str) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in text.lower()).split())


def section_times(manifest: dict[str, Any]) -> list[tuple[str, float]]:
    """(section name, minutes) from the agent's ``section`` notes: each section lasts until
    the next one starts, the last until the run ended (ADR 0016)."""
    marks = [
        (i["data"].get("detail", ""), i["recorded_at"])
        for i in manifest["items"]
        if i["kind"] == "note" and i["data"].get("kind") == "section"
    ]
    out = []
    for n, (name, at) in enumerate(marks):
        end = marks[n + 1][1] if n + 1 < len(marks) else manifest["ended_at"]
        out.append((name, _minutes(at, end)))
    return out


def to_assessment(purpose: str, data: dict[str, Any], ev: RunEvidence) -> dict[str, Any]:
    """The verdict's assessment for report.json: evidence numbers that exist only, and for
    workshops and demo rehearsals the minutes per section from the section notes (code,
    not the model)."""

    def clean(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                k: [s for s in v if s in ev.items] if k == "evidence" else clean(v)
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [clean(x) for x in obj]
        return obj

    data = clean(data)
    timed = {"workshop": ("workshop", "sections", "name"), "demo": (None, "demo_plan", "step")}
    if purpose in timed:
        outer, key_list, name_key = timed[purpose]
        holder = data[outer] if outer else data
        times = section_times(ev.manifest)
        for section in holder[key_list]:
            key = _norm(section[name_key])
            match = next(
                (m for name, m in times if key and (key in _norm(name) or _norm(name) in key)),
                None,
            )
            if match is not None:
                section["minutes"] = match
        if times:
            first = next(
                i["recorded_at"]
                for i in ev.manifest["items"]
                if i["kind"] == "note" and i["data"].get("kind") == "section"
            )
            holder["total_minutes"] = _minutes(first, ev.manifest["ended_at"])
    return {"purpose": purpose, **data}


# Picks the Judge's inputs: (run_dir, charter, manifest) -> JudgeInputs
InputsChoice = Callable[[Path, dict[str, Any], dict[str, Any]], JudgeInputs]


def judge_run(
    run_dir: Path, model: Model, model_id: str, inputs: InputsChoice | None = None
) -> dict[str, Any]:
    """Judge one run and write report.json. Returns the report.

    ``inputs(run_dir, charter, manifest)`` picks other rubric and references than the
    run recorded (re-judging, ADR 0020). The run's inputs and evidence are never changed:
    an earlier report.json is kept as report.<judged_at>.json, and the files used are
    copied to judge-inputs/<time>/.
    """
    started = utcnow()
    manifest = config.load("manifest", run_dir / "manifest.json")
    charter = load_charter_for_run(run_dir, manifest)
    chosen = (
        inputs(run_dir, charter, manifest) if inputs is not None else run_inputs(run_dir, charter)
    )
    rubric, refs = chosen.rubric, chosen.references
    ev = RunEvidence(run_dir, manifest)

    agent = Agent(
        model=model,
        tools=make_judge_tools(ev),
        system_prompt=build_judge_prompt(
            charter, rubric, refs, manifest["conditions"].get("clients")
        ),
        callback_handler=None,
        name="judge",
        tool_executor=SequentialToolExecutor(),
        trace_attributes={"run_id": manifest["run_id"], "role": "judge"},
    )
    result = agent(
        "Evaluate this run. The runner recorded this outcome reported by the customer "
        f"agent (a claim, not a fact): {manifest['outcome']}",
        structured_output_model=verdict_model(charter["purpose"]),
        limits={"turns": 60},
    )
    verdict = result.structured_output
    if not isinstance(verdict, JudgeVerdict):
        raise JudgeError(f"Judge returned no verdict (stop reason: {result.stop_reason})")

    findings = to_findings(verdict, ev)
    u = result.metrics.accumulated_usage
    source: dict[str, str] = {"source": chosen.source}
    if chosen.source != "run":
        source["dir"] = _keep_inputs(run_dir, chosen, started)
    if chosen.test is not None:
        source["test"] = chosen.test
    report = {
        "run_id": manifest["run_id"],
        "judged_at": utcnow(),
        "judge": {
            "model": model_id,
            "rubric": chosen.rubric_label,
            "rubric_sha256": chosen.rubric_sha256,
            "references": [{"name": r.name, "sha256": r.sha256} for r in refs],
            "inputs": source,
            "usage": {
                "input_tokens": int(u.get("inputTokens", 0)),
                "output_tokens": int(u.get("outputTokens", 0)),
                "total_tokens": int(u.get("totalTokens", 0)),
                "cache_read_input_tokens": int(u.get("cacheReadInputTokens", 0)),
                "cache_write_input_tokens": int(u.get("cacheWriteInputTokens", 0)),
            },
        },
        "goal_achieved": verdict.goal_achieved,
        "goal_assessment": verdict.goal_assessment,
        "value_assessment": [_cited(v.model_dump(), ev) for v in verdict.value_assessment],
        "confirmations": [
            c
            for c in (_cited(c.model_dump(), ev) for c in verdict.confirmations)
            if c["evidence"]  # a confirmation must stand on evidence that exists
        ],
        "not_tested": [_cited(n.model_dump(), ev) for n in verdict.not_tested],
        "findings": findings,
        "needs_human_confirmation": [
            f["id"] for f in findings if f["severity"] in CONFIRM_SEVERITIES
        ],
        "exploration": verdict.exploration.model_dump(),
    }
    if (assessment := getattr(verdict, "assessment", None)) is not None:
        report["assessment"] = to_assessment(charter["purpose"], assessment.model_dump(), ev)
    config.validate("report", report, source=f"{run_dir.name}/report.json")
    if previous := keep_previous_report(run_dir):
        report["previous_report"] = previous
    (run_dir / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report
