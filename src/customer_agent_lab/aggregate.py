"""Aggregate repeated runs of one test (M6, ADR 0015).

Findings from several judged runs are grouped by problem. A model does the grouping (it
sees only the findings in report.json, never evidence or transcripts, D3), or, with no
model, exact category and normalized title do. Code checks the grouping and does all the
counting: runs per group, highest severity, confidence (2 or more runs is ``high``, ADR
0003), and the status against an earlier aggregate (``new``, ``still_open``, and the
baseline's ``not_seen`` groups).

Findings about the run (test-setup, agent, harness) are grouped apart from the product
findings and listed in their own section, so a harness defect can be counted across runs
without being read as a product problem (ADR 0024).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from customer_agent_lab import categories, config, review
from customer_agent_lab.evidence import utcnow

SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
CONFIDENCE_ORDER = ("high", "medium", "low")
RECURRENCE_FOR_HIGH = 2
TEXT_LIMIT = 400


class AggregateError(ValueError):
    pass


@dataclass
class Item:
    """One finding of one run, as the grouper sees it."""

    key: str  # "<run index>:<finding id>", e.g. "R2:F-003"
    run_id: str
    finding: dict[str, Any]

    def brief(self) -> dict[str, Any]:
        f = self.finding
        return {
            "key": self.key,
            "severity": f["severity"],
            "category": f["category"],
            "title": f["title"],
            "actual": f.get("actual", "")[:TEXT_LIMIT],
            "expected": f.get("expected", "")[:TEXT_LIMIT],
            "guide_reference": f.get("guide_reference", ""),
        }


@dataclass
class Proposal:
    """A group proposed by a grouper: member keys and, optionally, a baseline group ID."""

    title: str
    keys: list[str]
    baseline_group: str | None = None


@dataclass
class Runs:
    test: dict[str, str]
    runs: list[dict[str, Any]] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    # (run_id, entry) for each guide step a run could not perform (#76).
    not_tested: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


Grouper = Callable[[list[Item], list[dict[str, Any]]], list[Proposal]]


def load_runs(run_dirs: list[Path]) -> Runs:
    """Read judged runs of one test. Raises AggregateError."""
    if not run_dirs:
        raise AggregateError("no runs given")
    loaded: Runs | None = None
    seen: set[str] = set()
    for i, d in enumerate(run_dirs, start=1):
        if not (d / "report.json").is_file():
            raise AggregateError(f"{d} has not been judged (no report.json)")
        manifest = config.load("manifest", d / "manifest.json")
        report = config.load("report", d / "report.json")
        # A person's review (review.yaml, ADR 0020): reviewed severities, no dismissed ones.
        reviewed = review.apply(report, review.load(d))
        run_id = manifest["run_id"]
        if run_id in seen:
            raise AggregateError(f"run {run_id} is given twice")
        seen.add(run_id)
        test = {"name": manifest["test"]["name"], "product": manifest["test"]["product"]}
        if loaded is None:
            loaded = Runs(test)
        elif test != loaded.test:
            raise AggregateError(
                f"{d} is a run of {test['product']}/{test['name']}, not "
                f"{loaded.test['product']}/{loaded.test['name']}"
            )
        run = {
            "run_id": run_id,
            "started_at": manifest.get("started_at", ""),
            "settings_sha256": manifest["test"]["sha256"],
            "outcome": manifest["outcome"]["status"],
            "goal_achieved": report["goal_achieved"],
            "findings": categories.product_count(reviewed.findings),
            "run_findings": categories.run_counts(
                f for f in reviewed.findings if not categories.is_product(f)
            ),
        }
        if (summary := reviewed.summary()) is not None:
            run["review"] = summary
        loaded.runs.append(run)
        loaded.items += [Item(f"R{i}:{f['id']}", run_id, f) for f in reviewed.findings]
        loaded.not_tested += [(run_id, x) for x in report.get("not_tested", [])]
    assert loaded is not None
    return loaded


def load_baseline(path: Path) -> dict[str, Any]:
    """An earlier aggregate.json. A legacy agent-failure group is read as agent (ADR 0024)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:
        raise AggregateError(f"{path} is not JSON: {e}") from e
    for g in [*data.get("groups", []), *data.get("not_seen", [])]:
        if g.get("category") in categories.LEGACY:
            g["category"] = categories.LEGACY[g["category"]]
    config.validate("aggregate", data, source=str(path))
    return data


def normalize(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def group_by_title(items: list[Item], baseline: list[dict[str, Any]]) -> list[Proposal]:
    """Deterministic grouping: same category and normalized title (``--no-model``)."""
    groups: dict[tuple[str, str], Proposal] = {}
    by_title = {(g["category"], normalize(g["title"])): g["id"] for g in baseline}
    for item in items:
        k = (item.finding["category"], normalize(item.finding["title"]))
        if k not in groups:
            groups[k] = Proposal(item.finding["title"], [], by_title.get(k))
        groups[k].keys.append(item.key)
    return list(groups.values())


def _settle(proposals: list[Proposal], items: list[Item], baseline_ids: set[str]) -> list[Proposal]:
    """Every finding in exactly one group: drop unknown and repeated keys, give findings
    left out a group of their own, and drop baseline links to unknown groups."""
    known = {i.key for i in items}
    used: set[str] = set()
    used_baseline: set[str] = set()
    out: list[Proposal] = []
    for p in proposals:
        keys = [k for k in p.keys if k in known and k not in used]
        if not keys:
            continue
        used.update(keys)
        link = p.baseline_group if p.baseline_group in baseline_ids else None
        if link in used_baseline:  # one current group per baseline group
            link = None
        if link:
            used_baseline.add(link)
        out.append(Proposal(p.title or "", keys, link))
    for item in items:
        if item.key not in used:
            out.append(Proposal(item.finding["title"], [item.key]))
    return out


def _confirmed(item: Item) -> bool:
    return bool((item.finding.get("review") or {}).get("confirmed"))


def _confidence(members: list[Item], run_count: int) -> str:
    # high: recurrence across runs, or a person confirmed it (ADR 0003, ADR 0020)
    if run_count >= RECURRENCE_FOR_HIGH or any(_confirmed(m) for m in members):
        return "high"
    best = min(
        (CONFIDENCE_ORDER.index(m.finding.get("confidence", "medium")) for m in members),
        default=1,
    )
    return CONFIDENCE_ORDER[max(best, 1)]  # a single run is at most medium (ADR 0003)


def _member(m: Item) -> dict[str, Any]:
    out: dict[str, Any] = {"run_id": m.run_id, "id": m.finding["id"]}
    if "judge_severity" in m.finding:
        out["judge_severity"] = m.finding["judge_severity"]
    if _confirmed(m):
        out["confirmed"] = True
    return out


def aggregate(
    runs: Runs,
    grouper: Grouper,
    grouping: dict[str, str],
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base_groups = (baseline or {}).get("groups", [])
    if baseline is not None and baseline.get("test") != runs.test:
        raise AggregateError("the baseline is an aggregate of a different test")
    # Product findings and run findings are grouped apart: never one group of both.
    proposals: list[Proposal] = []
    for product in (True, False):
        items = [i for i in runs.items if categories.is_product(i.finding) is product]
        base = [g for g in base_groups if categories.is_product(g) is product]
        if items:
            proposals += _settle(grouper(items, base), items, {g["id"] for g in base})
    by_key = {i.key: i for i in runs.items}
    order = [r["run_id"] for r in runs.runs]
    groups = []
    for p in proposals:
        members = [by_key[k] for k in p.keys]
        run_ids = sorted({m.run_id for m in members}, key=order.index)
        severity = min((m.finding["severity"] for m in members), key=SEVERITY_ORDER.index)
        cats = [m.finding["category"] for m in members]
        group: dict[str, Any] = {
            "title": p.title or members[0].finding["title"],
            "category": max(set(cats), key=cats.count),
            "severity": severity,
            "confidence": _confidence(members, len(run_ids)),
            "runs": run_ids,
            "findings": [_member(m) for m in members],
        }
        if baseline is not None:
            group["status"] = "still_open" if p.baseline_group else "new"
            if p.baseline_group:
                group["baseline_group"] = p.baseline_group
        groups.append(group)
    groups.sort(
        key=lambda g: (
            not categories.is_product(g),  # product problems first
            SEVERITY_ORDER.index(g["severity"]),
            -len(g["runs"]),
            g["title"],
        )
    )
    for n, g in enumerate(groups, start=1):
        g["id"] = f"G-{n:03d}"
    out: dict[str, Any] = {
        "test": runs.test,
        "aggregated_at": utcnow(),
        "grouping": grouping,
        "severities": "reviewed" if any("review" in r for r in runs.runs) else "judge",
        "runs": runs.runs,
        "groups": [{"id": g.pop("id"), **g} for g in groups],
    }
    if baseline is not None:
        linked = {g.get("baseline_group") for g in out["groups"]}
        out["baseline"] = {
            "aggregated_at": baseline["aggregated_at"],
            "runs": [r["run_id"] for r in baseline["runs"]],
        }
        out["not_seen"] = [
            {k: g[k] for k in ("id", "title", "category", "severity") if k in g}
            for g in base_groups
            if g["id"] not in linked
        ]
    if untested := group_not_tested(runs):
        out["not_tested"] = untested
    config.validate("aggregate", out, source="aggregate.json")
    return out


def group_not_tested(runs: Runs) -> list[dict[str, Any]]:
    """Not-tested steps by normalized step text, most runs first (#76). Code only."""
    order = [r["run_id"] for r in runs.runs]
    groups: dict[str, dict[str, Any]] = {}
    for run_id, x in runs.not_tested:
        g = groups.setdefault(normalize(x["step"]), {"step": x["step"], "reasons": [], "runs": []})
        if x["reason"] not in g["reasons"]:
            g["reasons"].append(x["reason"])
        if run_id not in g["runs"]:
            g["runs"].append(run_id)
    for g in groups.values():
        g["runs"].sort(key=order.index)
    return sorted(groups.values(), key=lambda g: (-len(g["runs"]), g["step"]))


def render(agg: dict[str, Any]) -> str:
    n = len(agg["runs"])
    out = [f"# Aggregate: {agg['test']['product']} / {agg['test']['name']}", ""]
    method = agg["grouping"]["method"]
    how = f"model {agg['grouping'].get('model')}" if method == "model" else "category and title"
    out.append(f"{n} run(s), aggregated {agg['aggregated_at']}; grouped by {how}.")
    if agg.get("severities") == "reviewed":
        k = sum(1 for r in agg["runs"] if "review" in r)
        out.append(
            f"Severities are as reviewed by a person for {k} of {n} run(s) (review.yaml); "
            "dismissed findings are left out."
        )
    if "baseline" in agg:
        out.append(
            f"Compared with the aggregate of {len(agg['baseline']['runs'])} run(s) from "
            f"{agg['baseline']['aggregated_at']}."
        )
    out += [
        "",
        "## Runs",
        "",
        "| Run | Outcome | Goal | Findings | Setup / agent / harness | Settings | Review |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in agg["runs"]:
        rv = r.get("review")
        reviewed = (
            f"{rv['reviewer']}: {rv['severity_changed']} changed, {rv['dismissed']} dismissed"
            if rv
            else ""
        )
        rf = r.get("run_findings") or {}
        side = " / ".join(str(rf.get(k, 0)) for k in categories.RUN)
        out.append(
            f"| {r['run_id']} | {r.get('outcome', '')} | {r['goal_achieved']} | "
            f"{r['findings']} | {side} | {r.get('settings_sha256', '')[:12]} | {reviewed} |"
        )
    if len({r.get("settings_sha256") for r in agg["runs"]}) > 1:
        out += ["", "The runs used different settings (see the Settings column)."]
    product, run_side = categories.split(agg["groups"])
    out += ["", "## Problems", ""]
    if not product:
        out.append("No product findings in these runs.")
    else:
        out += _group_table(product, n, "baseline" in agg)
    if run_side:
        out += [
            "",
            "## Test setup, agent, and harness",
            "",
            "Problems with the runs, not the product: gaps in the test's settings or test "
            "account (test-setup), mistakes of the Customer Agent (agent), and defects of the "
            "framework's tools (harness). Not counted with the product findings.",
            "",
        ]
        out += _group_table(run_side, n, "baseline" in agg)
    if agg.get("not_tested"):
        out += [
            "",
            "## Not tested",
            "",
            "Guide steps that runs could not perform. The findings say nothing about them.",
            "",
            "| Step | Why | Runs |",
            "|---|---|---|",
        ]
        out += [
            f"| {' '.join(g['step'].split())} | {', '.join(g['reasons'])} | "
            f"{len(g['runs'])} of {n} |"
            for g in agg["not_tested"]
        ]
    if agg.get("not_seen"):
        out += [
            "",
            "## Not seen in these runs",
            "",
            "Problems from the baseline that no finding here matches. Not seeing a problem "
            f"in {n} run(s) does not prove it is fixed.",
            "",
        ]
        out += [f"- {g['id']}: {g['title']}" for g in agg["not_seen"]]
    return "\n".join(out) + "\n"


def _group_table(groups: list[dict[str, Any]], n: int, with_status: bool) -> list[str]:
    status_col = " Status |" if with_status else ""
    out = [
        f"| ID | Severity | Category | Title | Runs | Confidence |{status_col}",
        "|---|---|---|---|---|---|" + ("---|" if status_col else ""),
    ]
    for g in groups:
        status = f" {g.get('status', '')} |" if status_col else ""
        title = g["title"].replace("|", "\\|")
        out.append(
            f"| {g['id']} | {g['severity']} | {g['category']} | {title} | "
            f"{len(g['runs'])}/{n} | {g['confidence']} |{status}"
        )
    out += ["", "Findings per problem (run: finding ID):", ""]
    for g in groups:
        refs = ", ".join(
            f"{f['run_id']}: {f['id']}"
            + (f" (Judge: {f['judge_severity']})" if "judge_severity" in f else "")
            + (" (confirmed)" if f.get("confirmed") else "")
            for f in g["findings"]
        )
        out.append(f"- {g['id']}: {refs}")
    return out


def write(agg: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "aggregate.json").write_text(json.dumps(agg, indent=2) + "\n", encoding="utf-8")
    (out_dir / "aggregate.md").write_text(render(agg), encoding="utf-8")
    return out_dir / "aggregate.md"


# --- grouping with a model --------------------------------------------------------------

GROUPER_PROMPT = """\
You group findings from several test runs of the same product. Each finding was written
by an independent Judge for one run. Put findings that describe the same underlying
problem into one group, even if the wording differs. Keep different problems apart, even
if they are in the same area. Every finding key must appear in exactly one group.
Give each group a short title naming the problem.

When previous groups are listed, set baseline_group to the ID of the previous group that
describes the same problem, or leave it empty. Use each previous group at most once.
"""


def model_grouper(model: Any) -> Grouper:
    """A grouper backed by a Strands model (one call, structured output, no tools)."""
    from pydantic import BaseModel, Field
    from strands import Agent

    class Group(BaseModel):
        title: str = Field(description="Short title naming the problem.")
        keys: list[str] = Field(min_length=1, description="Finding keys in this group.")
        baseline_group: str = Field(default="", description="Matching previous group ID.")

    class Grouping(BaseModel):
        groups: list[Group]

    def group(items: list[Item], baseline: list[dict[str, Any]]) -> list[Proposal]:
        if not items:
            return []
        previous = [
            {"id": g["id"], "title": g["title"], "category": g["category"]} for g in baseline
        ]
        prompt = "Findings:\n" + json.dumps([i.brief() for i in items], indent=1)
        if previous:
            prompt += "\n\nPrevious groups:\n" + json.dumps(previous, indent=1)
        agent = Agent(
            model=model, system_prompt=GROUPER_PROMPT, callback_handler=None, name="aggregate"
        )
        result = agent(prompt, structured_output_model=Grouping)
        grouping = result.structured_output
        if not isinstance(grouping, Grouping):
            raise AggregateError(f"the model returned no grouping ({result.stop_reason})")
        return [Proposal(g.title, g.keys, g.baseline_group or None) for g in grouping.groups]

    return group
