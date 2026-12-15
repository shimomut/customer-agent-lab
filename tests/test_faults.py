"""Fault injection by the harness (issue #8, ADR 0011)."""

import json
import subprocess
import sys

import pytest
from fakes import FAKE_ACCESS_KEY_ID

from customer_agent_lab import config, faults
from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.journal import DenyAll, StandingApproval

PRODUCT = {
    "faults": {
        "node-failure": {"script": "faults/node.py", "description": "Marks a node unhealthy."},
        "big-one": {
            "script": "faults/big.sh",
            "description": "Reboots everything.",
            "high_impact": True,
        },
    }
}


@pytest.fixture
def product_dir(tmp_path):
    d = tmp_path / "p"
    (d / "faults").mkdir(parents=True)
    (d / "faults" / "node.py").write_text(
        "import json, os\n"
        "keys = ('CAL_FAULT', 'CAL_RUN_ID')\n"
        "print(json.dumps({k: os.environ[k] for k in keys}))\n"
        "print('key', os.environ['AWS_ACCESS_KEY_ID'])\n"
    )
    (d / "faults" / "big.sh").write_text("echo rebooting; exit 3\n")
    return d


def _controller(product_dir, tmp_path, charter, approvals=None):
    store = EvidenceStore(tmp_path / "runs", "20261215T000000Z-abcdef")
    ctl = faults.FaultController(
        product_dir,
        PRODUCT,
        charter,
        store,
        lambda: {"AWS_ACCESS_KEY_ID": FAKE_ACCESS_KEY_ID},
        faults.context_env("20261215T000000Z-abcdef", "us-west-2", {"product": "p"}, []),
        approvals or DenyAll(),
    )
    return ctl, store


def test_fire_runs_script_once_with_context_and_records_masked_evidence(product_dir, tmp_path):
    ctl, store = _controller(
        product_dir, tmp_path, {"faults": [{"name": "node-failure", "after_minutes": 5}]}
    )
    assert ctl.fire("node-failure", "timer") == "accepted"
    assert ctl.fire("node-failure", "timer") == "already_triggered"
    [item] = [i for i in store.items_as_dicts() if i["kind"] == "fault"]
    assert item["data"]["status"] == "injected" and item["data"]["trigger"] == "timer"
    saved = json.loads((store.run_dir / item["path"]).read_text())
    out = json.loads(saved["stdout"].splitlines()[0])
    assert out["CAL_FAULT"] == "node-failure" and out["CAL_RUN_ID"] == "20261215T000000Z-abcdef"
    assert FAKE_ACCESS_KEY_ID not in (store.run_dir / item["path"]).read_text()
    assert saved["description"] == "Marks a node unhealthy."


def test_high_impact_needs_approval_and_failures_are_recorded(product_dir, tmp_path):
    charter = {"faults": [{"name": "big-one", "agent_can_trigger": True}]}
    ctl, store = _controller(product_dir, tmp_path, charter)
    assert ctl.fire("big-one", "agent") == "denied"
    ctl, store = _controller(product_dir, tmp_path / "2", charter, StandingApproval("ok"))
    assert ctl.fire("big-one", "agent") == "failed"  # exit 3
    [item] = [i for i in store.items_as_dicts() if i["kind"] == "fault"]
    assert item["data"]["status"] == "failed" and item["data"]["exit_code"] == 3


def test_timeout_is_a_failed_injection(product_dir, tmp_path):
    def slow(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 1)

    ctl, _ = _controller(
        product_dir, tmp_path, {"faults": [{"name": "node-failure", "after_minutes": 1}]}
    )
    ctl.runner = slow
    assert ctl.fire("node-failure", "timer") == "failed"


def test_timed_faults_fire_and_stop_cancels_pending(product_dir, tmp_path):
    charter = {
        "faults": [
            {"name": "node-failure", "after_minutes": 0},
            {"name": "big-one", "after_minutes": 60},
        ]
    }
    ctl, store = _controller(product_dir, tmp_path, charter)
    ctl.start()
    import time

    deadline = time.monotonic() + 10
    while (
        not any(i["kind"] == "fault" for i in store.items_as_dicts())
        and time.monotonic() < deadline
    ):
        time.sleep(0.05)
    ctl.stop(wait_seconds=10)
    kinds = [i["data"]["fault"] for i in store.items_as_dicts() if i["kind"] == "fault"]
    assert kinds == ["node-failure"]


def test_agent_tool_exposes_names_only(product_dir, tmp_path):
    charter = {
        "faults": [
            {"name": "node-failure", "agent_can_trigger": True},
            {"name": "big-one", "after_minutes": 9},
        ]
    }
    ctl, store = _controller(product_dir, tmp_path, charter)
    assert ctl.agent_triggerable == ["node-failure"]
    t = ctl.make_tool()
    spec = json.dumps(t.tool_spec)
    assert "`node-failure`" in spec and "big-one" not in spec and "unhealthy" not in spec
    assert t(name="big-one", reason="x") == {"status": "unknown", "available": ["node-failure"]}
    assert t(name="node-failure", reason="game day") == {"status": "accepted"}
    [item] = [i for i in store.items_as_dicts() if i["kind"] == "fault"]
    assert item["data"]["agent_reason"] == "game day"


@pytest.mark.parametrize(
    ("charter", "match"),
    [
        ({"faults": [{"name": "nope", "after_minutes": 1}]}, "not defined"),
        ({"faults": [{"name": "node-failure", "after_minutes": 1}] * 2}, "twice"),
    ],
)
def test_check_rejects_bad_charters(product_dir, charter, match):
    with pytest.raises(faults.FaultError, match=match):
        faults.check(product_dir, PRODUCT, charter)


def test_check_rejects_scripts_outside_faults_dir(product_dir):
    product = {"faults": {"x": {"script": "faults/../evil.py", "description": "d"}}}
    (product_dir / "evil.py").write_text("")
    with pytest.raises(faults.FaultError, match="inside faults/"):
        faults.check(product_dir, product, {"faults": [{"name": "x", "after_minutes": 1}]})


def test_python_faults_use_the_harness_interpreter(tmp_path):
    assert faults._command(tmp_path / "a.py")[0] == sys.executable
    assert faults._command(tmp_path / "a.sh")[0] == "bash"


def test_schemas_accept_faults():
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "products" / "example"
    product = config.load_product(example / "product.yaml")
    product["faults"] = PRODUCT["faults"]
    config.validate("product", product)
    charter = config.load_charter(example / "charters" / "first-time-setup.yaml")
    charter["faults"] = [{"name": "node-failure", "after_minutes": 5}]
    config.validate("charter", charter)
    charter["faults"] = [{"name": "node-failure"}]  # needs a trigger
    with pytest.raises(config.ValidationError):
        config.validate("charter", charter)
