"""Render a human-readable Markdown report from manifest.json and report.json.

Deterministic (no model calls), so it is unit-tested and can be re-run at any time.
Structure follows docs/design.md (Report structure).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from customer_agent_lab import config
from customer_agent_lab import review as review_mod
from customer_agent_lab.agents.judge.models import SEVERITY_ORDER

NOTE_LABELS = {
    "stuck": "Stuck",
    "guess": "Guessed beyond the guide",
    "doc_gap": "Documentation gap (claimed by the agent)",
    "agent_failure": "Agent-side failure",
    "observation": "Observation",
    "progress": "Progress",
    "section": "Workshop section",
}


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _usage_line(usage: dict[str, Any] | None) -> str:
    if not usage:
        return "n/a"
    return (
        f"{usage.get('total_tokens', 0):,} tokens ({usage.get('input_tokens', 0):,} in / "
        f"{usage.get('output_tokens', 0):,} out)"
    )


def context_line(context: dict[str, Any] | None) -> str:
    """Whether the Customer Agent still saw its whole conversation (#50, ADR 0023)."""
    if not context:
        return "n/a"
    turns = context.get("turns", 0)
    n = context.get("summarizations", 0)
    if not n:
        line = f"full conversation ({turns} turns)"
    else:
        at = context.get("summarized_at_turns") or []
        times = "once" if n == 1 else f"{n} times"
        line = f"summarized {times}"
        if at:
            line += f", first after turn {at[0]} of {turns}"
            if len(at) > 1:
                line += " (then after " + ", ".join(str(t) for t in at[1:]) + ")"
        line += f"; {context.get('messages_summarized', 0)} messages replaced by summaries"
    if t := context.get("truncations"):
        line += f"; large text blocks shortened {t} time(s)"
    if n or t:
        line += " (see `agent_transcript.jsonl`)"
    return line


CLIENT_SOURCES = {
    "sandbox": "the sandbox's own",
    "pinned": "pinned by target.aws_cli",
    "local": "the operator's",
}


def clients_line(clients: dict[str, Any]) -> str:
    """Client versions (#55): an old client can reject a request the guide documents."""
    parts = []
    if aws := clients.get("aws_cli"):
        source = CLIENT_SOURCES.get(clients.get("aws_cli_source", ""), "")
        parts.append(f"`{aws}`" + (f" ({source})" if source else ""))
    for lib in ("boto3", "botocore"):
        if lib in clients:
            parts.append(f"{lib} `{clients[lib]}`" if clients[lib] else f"{lib} not installed")
    return ", ".join(parts) or "n/a"


def _sev(f: dict[str, Any]) -> str:
    """A finding's severity, marked when a review changed it."""
    if "judge_severity" in f:
        return f"{f['severity']} (reviewed; Judge: {f['judge_severity']})"
    return f["severity"]


def render(
    manifest: dict[str, Any],
    report: dict[str, Any],
    janitor: dict[str, Any] | None = None,
    review: dict[str, Any] | None = None,
) -> str:
    rv = review_mod.apply(report, review)  # report.json itself stays the Judge's output
    findings = rv.findings
    needs_confirmation = rv.needs_human_confirmation
    counts = Counter(f["severity"] for f in findings)
    cond = manifest["conditions"]
    out: list[str] = []
    w = out.append

    w(f"# Report: {manifest['test']['product']} / {manifest['test']['name']}")
    w("")
    w(f"Run `{manifest['run_id']}` · judged {report['judged_at']}")
    w("")

    # 1. Summary
    w("## 1. Summary")
    w("")
    w("| | |")
    w("|---|---|")
    w(f"| Goal achieved (Judge) | **{report['goal_achieved']}** |")
    w(f"| Outcome reported by the agent | {manifest['outcome']['status']} |")
    sev = ", ".join(f"{s}: {counts.get(s, 0)}" for s in SEVERITY_ORDER)
    label = "Findings (as reviewed)" if review is not None else "Findings"
    w(f"| {label} | {len(findings)} ({sev}) |")
    if (summary := rv.summary()) is not None:
        w(f"| Human review | {_review_line(summary)} |")
    if values := report.get("value_assessment"):
        yes = sum(1 for v in values if v["experienced"] == "yes")
        w(f"| Promised values experienced | {yes} of {len(values)} |")
    if needs_confirmation:
        ids = ", ".join(needs_confirmation)
        w(f"| Needs human confirmation | {ids} |")
    w(f"| Elapsed | {manifest.get('elapsed_seconds', 'n/a')} s |")
    w(f"| Customer Agent usage | {_usage_line(manifest.get('usage'))} |")
    if "context" in manifest:
        w(f"| Customer Agent context | {context_line(manifest['context'])} |")
    w(f"| Judge usage | {_usage_line(report['judge'].get('usage'))} |")
    w("| Runs | 1 |")
    w("")
    w(report["goal_assessment"])
    w("")

    # 2. Run conditions
    w("## 2. Run conditions")
    w("")
    t = manifest["test"]
    w(f"- Test: `{t['name']}` (product `{t['product']}`, settings sha256 `{t['sha256'][:12]}`)")
    for g in manifest["guide"]:
        w(f"- Guide ({g['type']}): {g['value']} (sha256 `{g['sha256'][:12]}`)")
    models = {**cond["models"], "judge": report["judge"]["model"]}  # the judge that wrote this
    w("- Models: " + ", ".join(f"{k}: `{v}`" for k, v in models.items()))
    rubric_sha = report["judge"].get("rubric_sha256")
    w(
        f"- Rubric: {report['judge']['rubric']}"
        + (f" (sha256 `{rubric_sha[:12]}`)" if rubric_sha else "")
    )
    if refs := report["judge"].get("references"):
        w(
            "- Judge references: "
            + ", ".join(f"{r['name']} (sha256 `{r['sha256'][:12]}`)" for r in refs)
        )
    if line := _rejudge_line(report):
        w(line)
    if injected := [i for i in manifest["items"] if i["kind"] == "fault"]:
        w(
            "- Faults (harness): "
            + ", ".join(
                f"{i['data'].get('fault')} {i['data'].get('status')} by "
                f"{i['data'].get('trigger')} (#{i['seq']})"
                for i in injected
            )
        )
    w(f"- Region: {cond['region']} · stage: {cond['stage']} · backend: {cond['backend']}")
    if overridden := cond.get("endpoint_overrides"):
        w(f"- Endpoint overrides: {', '.join(overridden)}")
    if models := cond.get("service_models"):
        w("- Service models: " + ", ".join(f"{m['service']} ({m['api_version']})" for m in models))
    if clients := cond.get("clients"):
        w(f"- Clients: {clients_line(clients)}")
    w(f"- Started {manifest['started_at']}, ended {manifest['ended_at']}")
    w("")

    if assessment := report.get("assessment"):
        _render_assessment(w, assessment)

    # 3. Findings list
    w("## 3. Findings")
    w("")
    if findings:
        w("| ID | Severity | Category | Title |")
        w("|---|---|---|---|")
        for f in findings:
            w(
                f"| [{f['id']}](#{f['id'].lower()}) | {_sev(f)} | {f['category']} | "
                f"{_cell(f['title'])} |"
            )
    else:
        w("No findings.")
    w("")

    # 4. Details
    w("## 4. Finding details")
    w("")
    for f in findings:
        w(f"### {f['id']}")
        w("")
        w(f"**{f['title']}**")
        w("")
        confirm = " · needs human confirmation" if f["id"] in needs_confirmation else ""
        w(
            f"- Severity: {_sev(f)} · Category: {f['category']} · "
            f"Confidence: {f.get('confidence', 'n/a')}{confirm}"
        )
        if r := f.get("review"):
            what = "confirmed" if r.get("confirmed") else "reviewed"
            note = f": {r['note']}" if r.get("note") else ""
            w(f"- Review: {what} by {r['reviewer']} ({r['reviewed_at']}){note}")
        w(f"- Goal impact: {f['goal_impact']}")
        if f.get("guide_reference"):
            w(f"- Guide reference: {f['guide_reference']}")
        if f.get("expected"):
            w(f"- Expected: {f['expected']}")
        w(f"- Actual: {f['actual']}")
        if f.get("steps_to_reproduce"):
            w("- Steps to reproduce:")
            for i, step in enumerate(f["steps_to_reproduce"], 1):
                w(f"  {i}. {step}")
        w("- Evidence: " + ", ".join(f"`{e}`" for e in f["evidence"]))
        if f.get("recommendation"):
            w(f"- Recommendation: {f['recommendation']}")
        w("")

    if rv.dismissed or rv.not_applied:
        _render_dismissed(w, rv)

    # 5. Confirmed behavior: not findings, not counted by severity (ADR 0020)
    _render_confirmed(w, report)

    # 6. Exploration log
    w("## 6. Exploration log")
    w("")
    exp = report.get("exploration") or {}
    for key, label in (
        ("stuck_points", "Stuck points"),
        ("guesses_beyond_guide", "Guesses beyond the guide"),
        ("agent_failures", "Agent-side failures"),
    ):
        w(f"**{label}** (Judge): " + ("" if exp.get(key) else "none"))
        for x in exp.get(key) or []:
            w(f"- {x}")
        w("")
    if exp.get("focus_coverage"):
        w(f"**Focus coverage**: {exp['focus_coverage']}")
        w("")
    notes = [
        i for i in manifest["items"] if i["kind"] == "note" and i["data"].get("kind") in NOTE_LABELS
    ]
    w("**Notes recorded by the agent**")
    w("")
    if notes:
        for n in notes:
            w(f"- #{n['seq']} {NOTE_LABELS[n['data']['kind']]}: {n['data'].get('detail', '')}")
    else:
        w("none")
    w("")

    # 7. Appendix
    w("## 7. Appendix: evidence")
    w("")
    w("| # | Kind | Summary | File |")
    w("|---|---|---|---|")
    for i in manifest["items"]:
        path = f"`{i['path']}`" if i["path"] else ""
        w(f"| {i['seq']} | {i['kind']} | {_cell(i['summary'])[:160]} | {path} |")
    w("")
    w("Traces: not available for local runs.")
    w("")
    if janitor is not None:
        _render_cleanup(w, janitor)
    return "\n".join(out)


def _review_line(s: dict[str, Any]) -> str:
    parts = [
        f"{s['severity_changed']} severity change(s)",
        f"{s['dismissed']} dismissed",
        f"{s['confirmed']} confirmed",
    ]
    if s["not_applied"]:
        parts.append(f"{s['not_applied']} entry(ies) not applied")
    return f"{s['reviewer']}, {s['reviewed_at']}: " + ", ".join(parts)


def _render_dismissed(w: Any, rv: review_mod.Reviewed) -> None:
    """Findings a person dismissed (review.yaml), and review entries that did not apply."""
    w("## Dismissed findings")
    w("")
    if rv.dismissed:
        w("The Judge reported these; a reviewer dismissed them. They are not in the counts.")
        w("")
        w("| ID | Judge severity | Category | Title | Reason | Reviewer |")
        w("|---|---|---|---|---|---|")
        for f in rv.dismissed:
            r = f["review"]
            w(
                f"| {f['id']} | {f.get('judge_severity', f['severity'])} | {f['category']} | "
                f"{_cell(f['title'])} | {_cell(r.get('reason', ''))} | "
                f"{_cell(r['reviewer'])} ({r['reviewed_at']}) |"
            )
    else:
        w("None.")
    w("")
    if rv.not_applied:
        w("**Review entries not applied** (`review.yaml`):")
        w("")
        for e in rv.not_applied:
            w(f"- {e['id']}: {e['why']}")
        w("")


def _seqs(evidence: list[int] | None) -> str:
    return ", ".join(f"#{n}" for n in evidence or [])


def _rejudge_line(report: dict[str, Any]) -> str:
    """How the Judge's inputs were chosen, when not from the run's own inputs (ADR 0020)."""
    inputs = report["judge"].get("inputs") or {"source": "run"}
    parts = []
    if inputs["source"] == "files":
        parts.append("re-judged with files given on the command line")
    elif inputs["source"] == "test":
        parts.append(f"re-judged with the current rubric and references of `{inputs.get('test')}`")
    if inputs.get("dir"):
        parts.append(f"copies in `{inputs['dir']}`")
    if previous := report.get("previous_report"):
        parts.append(f"earlier report kept as `{previous}`")
    return "- Judge inputs: " + "; ".join(parts) if parts else ""


def _render_confirmed(w: Any, report: dict[str, Any]) -> None:
    """Promised values (value_assessment) and other confirmations from the Judge."""
    w("## 5. Confirmed behavior")
    w("")
    values = report.get("value_assessment") or []
    confirmations = report.get("confirmations") or []
    if not values and not confirmations:
        w("Nothing recorded.")
        w("")
        return
    w("What the evidence shows working. These are not findings and are not counted above.")
    w("")
    if values:
        w("**Promised values**")
        w("")
        w("| Value | Experienced | Notes | Evidence |")
        w("|---|---|---|---|")
        for v in values:
            w(
                f"| {_cell(v['value'])} | {v['experienced']} | {_cell(v['notes'])} | "
                f"{_seqs(v.get('evidence'))} |"
            )
        w("")
    if confirmations:
        w("**Other confirmations**")
        w("")
        w("| Behavior | Matches | Notes | Evidence |")
        w("|---|---|---|---|")
        for c in confirmations:
            w(
                f"| {_cell(c['behavior'])} | {_cell(c.get('matches', ''))} | "
                f"{_cell(c.get('notes', ''))} | {_seqs(c.get('evidence'))} |"
            )
        w("")


def _render_assessment(w: Any, a: dict[str, Any]) -> None:
    """The purpose-specific assessment (ADR 0016)."""
    purpose = a["purpose"]
    if purpose == "doc-review":
        steps = a["doc_coverage"]
        covered = sum(1 for x in steps if x["status"] == "covered")
        w("## Documentation coverage")
        w("")
        w(f"The guide covered {covered} of {len(steps)} step(s) the goal needed.")
        w("")
        w("| # | Step | Guide | Reference | Evidence |")
        w("|---|---|---|---|---|")
        for n, x in enumerate(steps, 1):
            w(
                f"| {n} | {_cell(x['step'])} | {x['status']} | "
                f"{_cell(x.get('guide_reference', ''))} | {_seqs(x.get('evidence'))} |"
            )
    elif purpose == "reproduce":
        r = a["reproduction"]
        w("## Reproduction")
        w("")
        w(f"- Reproduced: **{r['reproduced']}** ({_seqs(r.get('evidence')) or 'no evidence'})")
        if r.get("conditions"):
            w(f"- Conditions: {r['conditions']}")
        if r.get("differences"):
            w(f"- Differences from the report: {r['differences']}")
        if r.get("steps"):
            w("- Steps:")
            for n, step in enumerate(r["steps"], 1):
                w(f"  {n}. {step}")
    elif purpose == "workshop":
        ws = a["workshop"]
        w("## Workshop")
        w("")
        if "total_minutes" in ws:
            w(f"Total time from the first section: {ws['total_minutes']} minutes.")
            w("")
        w("| Section | Outcome | Minutes | Stuck points | Evidence |")
        w("|---|---|---|---|---|")
        for x in ws["sections"]:
            minutes = x.get("minutes", "")
            stuck = "; ".join(x.get("stuck_points") or [])
            w(
                f"| {_cell(x['name'])} | {x['outcome']} | {minutes} | {_cell(stuck)} | "
                f"{_seqs(x.get('evidence'))} |"
            )
    elif purpose == "permission":
        checks = a["permission_checks"]
        gaps = [c for c in checks if c["expected"] == "denied" and c["observed"] == "allowed"]
        w("## Permission checks")
        w("")
        if gaps:
            w(f"**{len(gaps)} action(s) expected to be denied were allowed.**")
            w("")
        w("| Action | Expected | Observed | Probe | Evidence |")
        w("|---|---|---|---|---|")
        for c in checks:
            mark = " (gap)" if c in gaps else ""
            w(
                f"| {_cell(c['action'])} | {c['expected']} | {c['observed']}{mark} | "
                f"{_cell(c.get('probe', ''))} | {_seqs(c.get('evidence'))} |"
            )
    w("")


def _render_cleanup(w: Any, janitor: dict[str, Any]) -> None:
    """What the Janitor deleted, kept, and left behind (janitor.json)."""
    w("### Cleanup")
    w("")
    if "error" in janitor or isinstance(janitor.get("skipped"), str):
        w(f"Not completed: {_cell(str(janitor.get('error') or janitor.get('skipped')))}")
        w("")
        return
    rows = [(r["type"], r["name"], r.get("status", "")) for r in janitor.get("resources", [])]
    rows += [
        (s["type"], s["name"], f"not deleted: {s['reason']}") for s in janitor.get("skipped", [])
    ]
    rows += [(k["type"], k["name"], f"kept: {k['reason']}") for k in janitor.get("kept", [])]
    rows += [
        (x["type"], x["name"], f"leftover: {x['reason']}") for x in janitor.get("leftovers", [])
    ]
    if not rows:
        w("Nothing to clean up.")
        w("")
        return
    w("| Type | Resource | Result |")
    w("|---|---|---|")
    for kind, name, result in rows:
        w(f"| {kind} | `{_cell(name)}` | {_cell(result)} |")
    w("")
    if janitor.get("leftovers"):
        w("Leftovers are tagged for this run but were not deleted. Check the account by hand.")
        w("")


def write_report(run_dir: Path) -> Path:
    manifest = config.load("manifest", run_dir / "manifest.json")
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    config.validate("report", report, source=str(run_dir / "report.json"))
    janitor_path = run_dir / "janitor.json"
    janitor = (
        json.loads(janitor_path.read_text(encoding="utf-8")) if janitor_path.is_file() else None
    )
    review = review_mod.load(run_dir)
    path = run_dir / "report.md"
    path.write_text(render(manifest, report, janitor, review), encoding="utf-8")
    return path


def refresh_report(run_dir: Path) -> None:
    """Re-render report.md if the run has been judged (e.g. after cleanup)."""
    if (run_dir / "report.json").is_file():
        write_report(run_dir)
