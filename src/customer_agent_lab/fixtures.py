"""Fixtures (ADR 0007): preconditions the harness creates before the Customer Agent starts.

A fixture is a CloudFormation stack in the test account, tagged with the product tags and
``run_id`` so the Janitor deletes it with the run. Its outputs are described to the agent
as part of its existing environment.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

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


def load_parameters(path: Path, run_id: str, region: str) -> list[dict[str, str]]:
    """Read a [{ParameterKey, ParameterValue}] file and fill {run_id}, {run_id_short}, {region}."""
    params = json.loads(path.read_text())
    values = {"run_id": run_id, "run_id_short": short_id(run_id), "region": region}
    out = []
    for p in params:
        value = str(p["ParameterValue"])
        for k, v in values.items():
            value = value.replace("{" + k + "}", v)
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
        if not ev["ResourceStatus"].endswith("FAILED"):
            continue
        reason = ev.get("ResourceStatusReason", "")
        if "Resource creation cancelled" in reason:
            continue
        reasons.append(f"{ev['LogicalResourceId']}: {reason}")
        nested = ev.get("PhysicalResourceId", "")
        if depth < 3 and ev.get("ResourceType") == "AWS::CloudFormation::Stack" and nested:
            reasons += failure_reasons(cfn, nested, depth + 1)
    return reasons


def create_fixture(
    cfn: Any,
    name: str,
    spec: dict[str, Any],
    product_dir: Path,
    tags: dict[str, str],
    run_id: str,
    region: str,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = lambda _m: None,
) -> dict[str, Any]:
    stack_name = f"cal-{name}-{short_id(run_id)}"
    params = []
    if spec.get("parameters_file"):
        params = load_parameters(product_dir / spec["parameters_file"], run_id, region)
    stack_id = cfn.create_stack(
        StackName=stack_name,
        TemplateURL=spec["template_url"],
        Parameters=params,
        Capabilities=spec.get("capabilities", []),
        Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
    )["StackId"]
    log(f"fixture {name}: creating stack {stack_name}")
    deadline = time.monotonic() + spec.get("timeout_minutes", 60) * 60
    last_status = ""
    while True:
        stack = cfn.describe_stacks(StackName=stack_id)["Stacks"][0]
        status = stack["StackStatus"]
        if status in TERMINAL_OK:
            break
        if status in TERMINAL_BAD:
            reasons = "; ".join(failure_reasons(cfn, stack_id)[:8])
            raise FixtureError(f"fixture {name} failed ({status}): {reasons}")
        if status != last_status:
            log(f"{name}: {status}")
            last_status = status
        if time.monotonic() > deadline:
            raise FixtureError(
                f"fixture {name} not ready after {spec.get('timeout_minutes', 60)} min"
            )
        sleep(POLL_SECONDS)
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    log(f"fixture {name}: ready")
    return {
        "name": name,
        "description": spec.get("description", ""),
        "stack_name": stack_name,
        "outputs": outputs,
    }


def prepare(
    session: Any,
    product: dict[str, Any],
    charter: dict[str, Any],
    product_dir: Path,
    run_id: str,
    region: str,
    **kw: Any,
) -> list[dict[str, Any]]:
    names = charter.get("fixtures", [])
    if not names:
        return []
    defined = product.get("fixtures", {})
    missing = [n for n in names if n not in defined]
    if missing:
        raise FixtureError(f"charter uses fixtures not defined by the product: {missing}")
    cfn = session.client("cloudformation", region_name=region)
    tags = {**product["tags"], "run_id": run_id}
    return [
        create_fixture(cfn, n, defined[n], product_dir, tags, run_id, region, **kw) for n in names
    ]
