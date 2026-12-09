"""End-to-end runner test with fake AWS, model, and agent (no network, no Bedrock)."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from customer_agent_lab import config, runner

PRODUCT = """\
id: demo
name: Demo
guide:
  - type: file
    value: guide.md
target:
  regions: [us-west-2]
allowed_domains: [docs.example.com]
budget: {max_usd_per_run: 1, max_minutes_per_run: 5}
tags: {product: demo}
model: {customer_agent: cust-model, judge: judge-model}
"""
CHARTER = """\
id: smoke
purpose: test
persona: tester
goal: do the thing
exit_criteria: [done]
repeat: 2
"""


class FakeSession:
    def __init__(self, profile_name=None, region_name=None):
        self.profile_name = profile_name

    def client(self, name):
        assert name == "sts"
        return SimpleNamespace(
            get_caller_identity=lambda: {"Account": "123456789012", "Arn": "arn:aws:sts::x"}
        )

    def get_credentials(self):
        return None


class FakeAgent:
    def __init__(self, tools):
        self.tools = {t.tool_name: t for t in tools}
        self.messages = [{"role": "user", "content": [{"text": "acct 123456789012"}]}]

    def __call__(self, prompt, limits):
        self.tools["record_note"](kind="observation", detail="saw account 123456789012")
        metrics = SimpleNamespace(
            accumulated_usage={"inputTokens": 3, "outputTokens": 2, "totalTokens": 5},
            cycle_count=1,
            tool_metrics={},
        )
        return SimpleNamespace(stop_reason="end_turn", metrics=metrics, __str__=lambda s: "")


@pytest.fixture
def product_dir(tmp_path, monkeypatch):
    d = tmp_path / "products" / "demo"
    (d / "charters").mkdir(parents=True)
    (d / "product.yaml").write_text(PRODUCT)
    (d / "charters" / "smoke.yaml").write_text(CHARTER)
    (d / "guide.md").write_text("# Guide\nDo the thing.\n")
    monkeypatch.setattr(runner.boto3, "Session", FakeSession)
    import strands.models

    monkeypatch.setattr(strands.models, "BedrockModel", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(
        runner, "build_customer_agent", lambda model, tools, *a, **kw: FakeAgent(tools)
    )
    return d


def test_run_charter_end_to_end(product_dir, tmp_path, monkeypatch):
    judged = []
    monkeypatch.setattr(
        runner, "judge_and_report", lambda run_dir, model, model_id, root: judged.append(model_id)
    )
    opts = runner.RunOptions(
        product_dir=product_dir, charter_id="smoke", runs_root=tmp_path / "runs"
    )
    run_dirs = runner.run_charter(opts)

    assert len(run_dirs) == 2  # charter repeat
    assert judged == ["judge-model", "judge-model"]
    for i, d in enumerate(run_dirs, start=1):
        manifest = config.load("manifest", d / "manifest.json")
        assert manifest["conditions"]["repeat_index"] == i
        assert manifest["outcome"]["status"] == "not_achieved"
        assert manifest["usage"]["total_tokens"] == 5
        assert [it["kind"] for it in manifest["items"]] == ["guide", "note"]
        snapshot = (d / "inputs" / "charter.yaml").read_bytes()
        assert hashlib.sha256(snapshot).hexdigest() == manifest["charter"]["sha256"]
        for name in ("manifest.json", "journal.jsonl", "agent_transcript.json"):
            assert "123456789012" not in (d / name).read_text()
        assert "<account-id>" in json.dumps(json.loads((d / "agent_transcript.json").read_text()))


def test_judge_failure_keeps_evidence(product_dir, tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("judge down")

    monkeypatch.setattr(runner, "judge_and_report", boom)
    errors = []
    opts = runner.RunOptions(
        product_dir=product_dir,
        charter_id="smoke",
        repeat=1,
        runs_root=tmp_path / "runs",
        on_judge_error=lambda d, e: errors.append(str(e)),
    )
    [d] = runner.run_charter(opts)
    assert (d / "manifest.json").exists()
    assert errors == ["judge down"]


def test_confirmation_can_abort(product_dir, tmp_path):
    opts = runner.RunOptions(
        product_dir=product_dir,
        charter_id="smoke",
        runs_root=tmp_path / "runs",
        confirm_target=lambda ident: False,
    )
    with pytest.raises(runner.RunError, match="aborted"):
        runner.run_charter(opts)
    assert not (tmp_path / "runs").exists()
