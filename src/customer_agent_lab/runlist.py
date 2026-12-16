"""Summaries of local runs for `runs` and `--json` output (ADR 0018)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SEVERITIES = ("critical", "high", "medium", "low", "info")


def _read(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def summarize(run_dir: Path) -> dict[str, Any]:
    """One run: its test, outcome, the Judge's verdict, and the cleanup result."""
    run_dir = Path(run_dir)
    out: dict[str, Any] = {"run_id": run_dir.name, "dir": str(run_dir)}
    manifest = _read(run_dir / "manifest.json")
    if manifest is None:
        out["state"] = "incomplete"  # in progress, or a partial `cloud fetch`
        return out
    out.update(
        state="ran",
        test=(manifest.get("test") or {}).get("name"),
        product=(manifest.get("test") or {}).get("product"),
        started_at=manifest.get("started_at"),
        elapsed_seconds=manifest.get("elapsed_seconds"),
        outcome=(manifest.get("outcome") or {}).get("status"),
    )
    report = _read(run_dir / "report.json")
    if report is not None:
        counts = dict.fromkeys(SEVERITIES, 0)
        for f in report.get("findings", []):
            counts[f.get("severity", "info")] = counts.get(f.get("severity", "info"), 0) + 1
        out.update(
            state="judged",
            goal_achieved=report.get("goal_achieved"),
            findings=counts,
            needs_human_confirmation=len(report.get("needs_human_confirmation") or []),
            report=str(run_dir / "report.md"),
        )
    janitor = _read(run_dir / "janitor.json")
    if janitor is not None:
        out["cleanup"] = {
            "deleted": len(janitor.get("resources", [])),
            "leftovers": len(janitor.get("leftovers", [])),
            "error": janitor.get("error"),
        }
    return out


def list_runs(runs_dir: Path) -> list[dict[str, Any]]:
    """Every run directory under ``runs_dir`` (not aggregates), oldest first."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return []
    dirs = [
        d
        for d in sorted(runs_dir.iterdir())
        if d.is_dir() and ((d / "manifest.json").exists() or (d / "inputs").is_dir())
    ]
    return [summarize(d) for d in dirs]


def line(run: dict[str, Any]) -> str:
    """One line for people."""
    parts = [
        run["run_id"],
        f"{run.get('test') or '-':<24}",
        f"{run.get('outcome') or run['state']:<14}",
    ]
    if run.get("elapsed_seconds") is not None:
        parts.append(f"{run['elapsed_seconds']}s")
    if "findings" in run:
        shown = ",".join(f"{k}:{v}" for k, v in run["findings"].items() if v)
        parts.append(f"goal:{run.get('goal_achieved')} findings:{shown or 'none'}")
    if cleanup := run.get("cleanup"):
        if cleanup.get("error"):
            parts.append("cleanup:error")
        elif cleanup["leftovers"]:
            parts.append(f"cleanup:{cleanup['leftovers']} leftover(s)")
        else:
            parts.append("cleanup:ok")
    return "  ".join(parts)
