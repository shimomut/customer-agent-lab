"""Finding categories: about the product, or about the run (ADR 0024).

Product findings (bug, documentation, ux, security, cost) count toward the severity
counts and the problems of an aggregate. Run findings (test-setup, agent, harness) say
why a run could not judge the product as well as it should have. They are listed and
counted apart, so a gap in the test setup is not read as a product problem.

Reports judged before ADR 0024 may use ``agent-failure``. Readers take it as ``agent``
and keep the original in ``legacy_category``; re-judging the run gives the new split.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

PRODUCT = ("bug", "documentation", "ux", "security", "cost")
RUN = ("test-setup", "agent", "harness")
LEGACY = {"agent-failure": "agent"}


def is_product(finding: dict[str, Any]) -> bool:
    """Everything but the run categories (and the legacy agent-failure) is product."""
    category = finding.get("category")
    return category not in RUN and category not in LEGACY


def product_count(findings: Iterable[dict[str, Any]]) -> int:
    """How many findings are about the product (legacy agent-failure is not)."""
    return sum(1 for f in findings if is_product(f))


def upgrade(finding: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``finding`` with a legacy category mapped to the current one."""
    out = copy.deepcopy(finding)
    old = out.get("category")
    if old in LEGACY:
        out["category"] = LEGACY[old]
        out["legacy_category"] = old
    return out


def split(
    findings: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(product findings, run findings), in their order."""
    product: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []
    for f in findings:
        (product if is_product(f) else run).append(f)
    return product, run


def run_counts(findings: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Run findings by category (test-setup, agent, harness)."""
    out = dict.fromkeys(RUN, 0)
    for f in findings:
        if f.get("category") in out:
            out[f["category"]] += 1
    return out


def suggested_fixes(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The suggested fixes of test-setup findings, with the finding and its evidence."""
    return [
        {
            "finding": f["id"],
            "title": f["title"],
            **f["suggested_fix"],
            "evidence": list(f.get("evidence", [])),
        }
        for f in findings
        if f.get("category") == "test-setup" and f.get("suggested_fix")
    ]
