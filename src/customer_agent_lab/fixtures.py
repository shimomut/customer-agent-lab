"""Fixtures (ADR 0007): preconditions the harness creates before the Customer Agent starts.

A fixture is a CloudFormation stack in the test account, tagged with the product tags and
``run_id`` so the Janitor deletes it with the run. Its outputs are described to the agent
as part of its existing environment.

Independent fixtures are created in parallel. A fixture whose parameters use another
fixture's outputs (``{fixture:<name>.<OutputKey>}``), or that lists it in ``depends_on``,
starts once that fixture is ready (for example a second cluster in the first one's VPC).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from customer_agent_lab import config
from customer_agent_lab.lambdas.janitor import FIXTURE_STACK_PREFIX

POLL_SECONDS = 30
TERMINAL_OK = {"CREATE_COMPLETE"}
TERMINAL_BAD = {
    "CREATE_FAILED",
    "ROLLBACK_COMPLETE",
    "ROLLBACK_FAILED",
    "ROLLBACK_IN_PROGRESS",
    "DELETE_COMPLETE",
    "DELETE_FAILED",
}


class FixtureError(RuntimeError):
    pass


def short_id(run_id: str) -> str:
    return run_id.rsplit("-", 1)[-1]


FIXTURE_REF_RE = re.compile(r"\{fixture:([a-z0-9][a-z0-9-]*)\.([A-Za-z0-9]+)\}")


def references(path: Path) -> set[str]:
    """Names of other fixtures whose outputs a parameter file uses."""
    return {m.group(1) for m in FIXTURE_REF_RE.finditer(path.read_text())}


def load_parameters(
    path: Path,
    run_id: str,
    region: str,
    fixture_outputs: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """Read a [{ParameterKey, ParameterValue}] file and fill {run_id}, {run_id_short},
    {region}, and {fixture:<name>.<OutputKey>} (an output of a fixture created earlier)."""
    params = json.loads(path.read_text())
    values = {"run_id": run_id, "run_id_short": short_id(run_id), "region": region}
    outputs = fixture_outputs or {}

    def output(m: re.Match[str]) -> str:
        name, key = m.group(1), m.group(2)
        if name not in outputs or key not in outputs[name]:
            raise FixtureError(f"{path.name}: fixture output {name}.{key} is not available")
        return outputs[name][key]

    out = []
    for p in params:
        value = str(p["ParameterValue"])
        for k, v in values.items():
            value = value.replace("{" + k + "}", v)
        value = FIXTURE_REF_RE.sub(output, value)
        out.append({"ParameterKey": p["ParameterKey"], "ParameterValue": value})
    return out


def failure_reasons(cfn: Any, stack_id: str, depth: int = 0) -> list[str]:
    """FAILED events of a stack and, recursively, of the nested stacks that failed.

    The parent only says that a nested stack failed; the reason lives in the nested
    stack's own events, addressed by its full ARN.
    """
    reasons = []
    try:
        events = cfn.describe_stack_events(StackName=stack_id)["StackEvents"]
    except Exception as e:  # the stack may be gone
        return [f"(events unavailable: {e})"]
    for ev in events:
        # The root's own ROLLBACK_IN_PROGRESS carries the reason when the stack fails
        # before any resource does (e.g. a denied change set).
        own = ev.get("PhysicalResourceId") == stack_id
        root_rollback = ev["ResourceStatus"] == "ROLLBACK_IN_PROGRESS" and own
        if not (ev["ResourceStatus"].endswith("FAILED") or root_rollback):
            continue
        reason = ev.get("ResourceStatusReason", "")
        if "Resource creation cancelled" in reason:
            continue
        reasons.append(f"{ev['LogicalResourceId']}: {reason}")
        nested = ev.get("PhysicalResourceId", "")
        if (
            depth < 3
            and ev.get("ResourceType") == "AWS::CloudFormation::Stack"
            and nested
            and not own
        ):
            reasons += failure_reasons(cfn, nested, depth + 1)
    return reasons


def stack_name(fixture: str, run_id: str) -> str:
    """Fixture stack name. The Janitor finds console stacks built on it by this prefix."""
    return f"{FIXTURE_STACK_PREFIX}-{fixture}-{short_id(run_id)}"


class _Pending:
    """One fixture stack being created."""

    def __init__(self, name: str, spec: dict[str, Any], run_id: str) -> None:
        self.name, self.spec = name, spec
        self.stack_name = stack_name(name, run_id)
        self.stack_id = ""
        self.deadline = 0.0
        self.last_status = ""


def _start(
    cfn: Any,
    p: _Pending,
    product_dir: Path,
    tags: dict[str, str],
    run_id: str,
    region: str,
    outputs: dict[str, dict[str, str]],
    log: Callable[[str], None],
) -> None:
    params = []
    if p.spec.get("parameters_file"):
        params = load_parameters(product_dir / p.spec["parameters_file"], run_id, region, outputs)
    p.stack_id = cfn.create_stack(
        StackName=p.stack_name,
        TemplateURL=p.spec["template_url"],
        Parameters=params,
        Capabilities=p.spec.get("capabilities", []),
        Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
    )["StackId"]
    p.deadline = time.monotonic() + p.spec.get("timeout_minutes", 60) * 60
    log(f"fixture {p.name}: creating stack {p.stack_name}")


def _poll(cfn: Any, p: _Pending, log: Callable[[str], None]) -> dict[str, str] | None:
    """The stack's outputs once it is complete, else None. Raises when it failed."""
    stack = cfn.describe_stacks(StackName=p.stack_id)["Stacks"][0]
    status = stack["StackStatus"]
    if status in TERMINAL_OK:
        log(f"fixture {p.name}: ready")
        return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    if status in TERMINAL_BAD:
        reasons = "; ".join(failure_reasons(cfn, p.stack_id)[:8])
        raise FixtureError(f"fixture {p.name} failed ({status}): {reasons}")
    if status != p.last_status:
        log(f"{p.name}: {status}")
        p.last_status = status
    if time.monotonic() > p.deadline:
        raise FixtureError(
            f"fixture {p.name} not ready after {p.spec.get('timeout_minutes', 60)} min"
        )
    return None


def dependencies(product_dir: Path, specs: dict[str, dict[str, Any]]) -> dict[str, set[str]]:
    """Fixture -> fixtures it needs first (depends_on plus {fixture:...} references)."""
    deps = {}
    for name, spec in specs.items():
        d = set(spec.get("depends_on", []))
        if spec.get("parameters_file"):
            d |= references(product_dir / spec["parameters_file"])
        deps[name] = d
    return deps


def prepare(
    session: Any,
    product: dict[str, Any],
    charter: dict[str, Any],
    product_dir: Path,
    run_id: str,
    region: str,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = lambda _m: None,
) -> list[dict[str, Any]]:
    """Create the charter's fixtures, independent ones in parallel; a fixture starts once
    the fixtures it depends on are ready. Returns them in the charter's order."""
    names = charter.get("fixtures", [])
    if not names:
        return []
    defined = product.get("fixtures", {})
    missing = [n for n in names if n not in defined]
    if missing:
        raise FixtureError(f"charter uses fixtures not defined by the product: {missing}")
    deps = dependencies(product_dir, {n: defined[n] for n in names})
    for name, d in deps.items():
        if not d <= set(names):
            raise FixtureError(
                f"fixture {name} depends on {sorted(d - set(names))}, which the charter "
                "does not use"
            )
    cfn = session.client("cloudformation", region_name=region)
    tags = config.run_tags(product, run_id)
    outputs: dict[str, dict[str, str]] = {}
    waiting = list(names)
    running: list[_Pending] = []
    while waiting or running:
        for name in [n for n in waiting if deps[n] <= set(outputs)]:
            p = _Pending(name, defined[name], run_id)
            _start(cfn, p, product_dir, tags, run_id, region, outputs, log)
            running.append(p)
            waiting.remove(name)
        if not running:
            raise FixtureError(f"fixture dependencies form a cycle: {sorted(waiting)}")
        for p in list(running):
            done = _poll(cfn, p, log)
            if done is not None:
                outputs[p.name] = done
                running.remove(p)
        if running:
            sleep(POLL_SECONDS)
    return [
        {
            "name": n,
            "description": defined[n].get("description", ""),
            "stack_name": stack_name(n, run_id),
            "outputs": outputs[n],
        }
        for n in names
    ]


def setup_minutes(product: dict[str, Any], charter: dict[str, Any], product_dir: Path) -> int:
    """Worst-case fixture setup time: the longest chain of timeouts through dependencies."""
    names = charter.get("fixtures", [])
    defined = product.get("fixtures", {})
    specs = {n: defined[n] for n in names if n in defined}
    deps = dependencies(product_dir, specs)
    memo: dict[str, int] = {}

    def finish(n: str, seen: frozenset[str] = frozenset()) -> int:
        if n not in memo:
            before = [finish(d, seen | {n}) for d in deps[n] if d in specs and d not in seen]
            memo[n] = max(before, default=0) + specs[n].get("timeout_minutes", 60)
        return memo[n]

    return max((finish(n) for n in specs), default=0)
