"""Human review of a run's findings: ``runs/<run_id>/review.yaml`` (ADR 0020).

A person changes a finding's severity, dismisses it with a reason, confirms it, or adds a
note. ``report.json`` stays the Judge's output. ``report``, ``runs --json``, and
``aggregate`` apply the review on top of it.

Finding IDs (``F-001``, ...) are assigned per judgment and change when a run is
re-judged. An entry therefore applies only while it still points at the same finding:
if it has a ``title``, the finding with that ID must have that title; without a title, it
must name the ``judged_at`` of the current report, or nothing (a file written by hand for
the current report). Entries that do not apply are listed, never silently dropped.
"""

from __future__ import annotations

import datetime as dt
import getpass
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from customer_agent_lab import categories, config
from customer_agent_lab.evidence import utcnow

FILE_NAME = "review.yaml"
SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
CONFIRM_SEVERITIES = ("critical", "high")
REVIEWER_ENV = "CAL_REVIEWER"
HEADER = (
    "# Human review of this run's findings (ADR 0020; schema: customer-agent-lab schema\n"
    "# review). report.json stays the Judge's output.\n"
)


class ReviewError(ValueError):
    pass


def _strings(node: Any) -> Any:
    """YAML reads unquoted timestamps as dates; the schema wants strings."""
    if isinstance(node, dict):
        return {k: _strings(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_strings(v) for v in node]
    if isinstance(node, dt.datetime):
        if node.tzinfo is not None:
            node = node.astimezone(dt.UTC)
        return node.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
    if isinstance(node, dt.date):
        return node.isoformat()
    return node


def load(run_dir: Path) -> dict[str, Any] | None:
    """The run's review.yaml, validated, or None. Raises config.ValidationError."""
    path = Path(run_dir) / FILE_NAME
    if not path.is_file():
        return None
    try:
        data = _strings(yaml.safe_load(path.read_text(encoding="utf-8")))
    except yaml.YAMLError as e:
        raise config.ValidationError("review", str(path), [str(e)]) from e
    config.validate("review", data, source=str(path))
    return data


def _norm(title: str) -> str:
    return " ".join(title.split()).casefold()


@dataclass
class Reviewed:
    """A report with its review applied. ``findings`` excludes dismissed ones."""

    review: dict[str, Any] | None
    findings: list[dict[str, Any]] = field(default_factory=list)
    dismissed: list[dict[str, Any]] = field(default_factory=list)
    not_applied: list[dict[str, Any]] = field(default_factory=list)
    needs_human_confirmation: list[str] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return sum(1 for f in self.findings if "judge_severity" in f)

    @property
    def confirmed(self) -> int:
        return sum(1 for f in self.findings if (f.get("review") or {}).get("confirmed"))

    def summary(self) -> dict[str, Any] | None:
        """For runs --json and aggregate: who reviewed, and what changed."""
        if self.review is None:
            return None
        return {
            "reviewer": self.review["reviewer"],
            "reviewed_at": self.review["reviewed_at"],
            "severity_changed": self.changed,
            "dismissed": len(self.dismissed),
            "confirmed": self.confirmed,
            "not_applied": len(self.not_applied),
        }


def _match(entry: dict[str, Any], finding: dict[str, Any] | None, judged_at: str) -> str | None:
    """Why ``entry`` does not apply to ``finding``, or None if it does."""
    if finding is None:
        return "no finding with this ID in the current report"
    if "title" in entry:
        if _norm(entry["title"]) != _norm(finding["title"]):
            return f"{entry['id']} of the current report has another title: {finding['title']}"
        return None
    if entry.get("judged_at") and entry["judged_at"] != judged_at:
        return f"written for the report judged at {entry['judged_at']}; the run was re-judged"
    return None


def apply(report: dict[str, Any], review: dict[str, Any] | None) -> Reviewed:
    """The report's findings as reviewed. Does not change ``report``.

    A legacy ``agent-failure`` category is read as ``agent`` (ADR 0024)."""
    findings = [categories.upgrade(f) for f in report["findings"]]
    if review is None:
        return Reviewed(
            None, findings, needs_human_confirmation=list(report["needs_human_confirmation"])
        )
    by_id = {f["id"]: f for f in findings}
    out = Reviewed(review)
    used: set[str] = set()
    dismissed_ids: set[str] = set()
    for entry in review["findings"]:
        finding = by_id.get(entry["id"])
        why = _match(entry, finding, report.get("judged_at", ""))
        if why is None and entry["id"] in used:
            why = "the same finding is reviewed twice; the first entry applies"
        if why is not None:
            out.not_applied.append({**entry, "why": why})
            continue
        assert finding is not None
        used.add(entry["id"])
        info = {
            k: entry[k]
            for k in ("note", "confirmed", "reason")
            if k in entry and entry[k] is not False
        }
        info["reviewer"] = entry.get("reviewer", review["reviewer"])
        info["reviewed_at"] = entry.get("reviewed_at", review["reviewed_at"])
        finding["review"] = info
        if entry.get("severity") and entry["severity"] != finding["severity"]:
            finding["judge_severity"] = finding["severity"]
            finding["severity"] = entry["severity"]
        if entry.get("dismissed"):
            dismissed_ids.add(entry["id"])
    for f in findings:
        (out.dismissed if f["id"] in dismissed_ids else out.findings).append(f)
    out.findings.sort(key=lambda f: SEVERITY_ORDER.index(f["severity"]))  # stable: IDs stay
    out.needs_human_confirmation = [
        f["id"]
        for f in out.findings
        if f["severity"] in CONFIRM_SEVERITIES and not f.get("review", {}).get("confirmed")
    ]
    return out


def counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    out = dict.fromkeys(SEVERITY_ORDER, 0)
    for f in findings:
        out[f.get("severity", "info")] = out.get(f.get("severity", "info"), 0) + 1
    return out


# --- writing entries (the `review` command) -------------------------------------------


def default_reviewer() -> str:
    return os.environ.get(REVIEWER_ENV) or getpass.getuser()


def record(
    run_dir: Path,
    finding_id: str,
    *,
    reviewer: str,
    severity: str | None = None,
    dismiss: str | None = None,
    confirm: bool = False,
    note: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Add or replace the entry for one finding in review.yaml. Returns the review."""
    import json

    run_dir = Path(run_dir)
    if not (run_dir / "report.json").is_file():
        raise ReviewError(f"{run_dir} has not been judged yet (no report.json)")
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    finding = next((f for f in report["findings"] if f["id"] == finding_id), None)
    if finding is None:
        known = ", ".join(f["id"] for f in report["findings"]) or "none"
        raise ReviewError(f"no finding {finding_id} in report.json (findings: {known})")
    if dismiss is not None and confirm:
        raise ReviewError("a finding cannot be both dismissed and confirmed")
    if severity is None and dismiss is None and not confirm and note is None:
        raise ReviewError("nothing to record: give --severity, --dismiss, --confirm, or --note")
    now = now or utcnow()
    review = load(run_dir) or {"reviewer": reviewer, "reviewed_at": now, "findings": []}
    entry: dict[str, Any] = {
        "id": finding_id,
        "title": finding["title"],
        "judged_at": report["judged_at"],
    }
    if severity is not None:
        entry["severity"] = severity
    if dismiss is not None:
        entry.update(dismissed=True, reason=dismiss)
    if confirm:
        entry["confirmed"] = True
    if note is not None:
        entry["note"] = note
    if reviewer != review["reviewer"]:
        entry["reviewer"] = reviewer
    entry["reviewed_at"] = now
    review["findings"] = [e for e in review["findings"] if e["id"] != finding_id] + [entry]
    review["reviewed_at"] = now
    config.validate("review", review, source=str(run_dir / FILE_NAME))
    (run_dir / FILE_NAME).write_text(
        HEADER + yaml.safe_dump(review, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return review
