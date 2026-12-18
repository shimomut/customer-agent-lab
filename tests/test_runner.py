"""End-to-end runner test with fake AWS, model, and agent (no network, no Bedrock)."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from customer_agent_lab import config, runner

PRODUCT = """\
root: true
product: Demo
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
charter:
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
    def __init__(self, tools, transcript=None):
        self.tools = {t.tool_name: t for t in tools}
        self.messages = [{"role": "user", "content": [{"text": "acct 123456789012"}]}]
        self.transcript = transcript  # Strands calls it from MessageAddedEvent

    def __call__(self, prompt, limits):
        if self.transcript is not None:
            for m in self.messages:
                self.transcript.add_message(m)
        self.tools["record_note"](kind="observation", detail="saw account 123456789012")
        metrics = SimpleNamespace(
            accumulated_usage={"inputTokens": 3, "outputTokens": 2, "totalTokens": 5},
            cycle_count=1,
            tool_metrics={},
        )
        return SimpleNamespace(stop_reason="end_turn", metrics=metrics, __str__=lambda s: "")


@pytest.fixture
def product_dir(tmp_path, monkeypatch):
    d = tmp_path / "tests" / "smoke"
    d.mkdir(parents=True)
    (d / "lab.yaml").write_text(PRODUCT + CHARTER)
    (d / "guide.md").write_text("# Guide\nDo the thing.\n")
    monkeypatch.setattr(runner.boto3, "Session", FakeSession)
    import strands.models

    monkeypatch.setattr(strands.models, "BedrockModel", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(
        runner,
        "build_customer_agent",
        lambda model, tools, *a, **kw: FakeAgent(tools, kw.get("transcript")),
    )
    return d


def test_run_charter_end_to_end(product_dir, tmp_path, monkeypatch):
    judged = []
    monkeypatch.setattr(
        runner,
        "judge_and_report",
        lambda run_dir, model, model_id: judged.append(model_id),
    )
    opts = runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "runs")
    run_dirs = runner.run_test(opts)

    assert len(run_dirs) == 2  # charter repeat
    assert judged == ["judge-model", "judge-model"]
    for i, d in enumerate(run_dirs, start=1):
        manifest = config.load("manifest", d / "manifest.json")
        assert manifest["conditions"]["repeat_index"] == i
        assert manifest["outcome"]["status"] == "not_achieved"
        assert manifest["usage"]["total_tokens"] == 5
        assert [it["kind"] for it in manifest["items"]] == ["guide", "note"]
        snapshot = (d / "inputs" / "lab.yaml").read_bytes()
        assert hashlib.sha256(snapshot).hexdigest() == manifest["test"]["sha256"]
        assert manifest["test"]["name"] == "smoke" and manifest["test"]["product"] == "demo"
        assert (d / "inputs" / "guide" / "guide.md").is_file()
        for name in ("manifest.json", "journal.jsonl", "agent_transcript.jsonl"):
            assert "123456789012" not in (d / name).read_text()
        [line] = (d / "agent_transcript.jsonl").read_text().splitlines()
        assert json.loads(line)["content"] == [{"text": "acct <account-id>"}]
        assert manifest["context"] == {
            "turns": 0,
            "messages": 1,
            "summarizations": 0,
            "summarized_at_turns": [],
            "messages_summarized": 0,
        }


def test_judge_failure_keeps_evidence(product_dir, tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("judge down")

    monkeypatch.setattr(runner, "judge_and_report", boom)
    errors = []
    opts = runner.RunOptions(
        test_dir=product_dir,
        repeat=1,
        runs_root=tmp_path / "runs",
        on_judge_error=lambda d, e: errors.append(str(e)),
    )
    [d] = runner.run_test(opts)
    assert (d / "manifest.json").exists()
    assert errors == ["judge down"]


def test_confirmation_can_abort(product_dir, tmp_path):
    opts = runner.RunOptions(
        test_dir=product_dir,
        runs_root=tmp_path / "runs",
        confirm_target=lambda ident: False,
    )
    with pytest.raises(runner.RunError, match="aborted"):
        runner.run_test(opts)
    assert not (tmp_path / "runs").exists()


def _with_target(product_dir, extra):
    p = product_dir / "lab.yaml"
    p.write_text(
        p.read_text().replace("  regions: [us-west-2]\n", f"  regions: [us-west-2]\n{extra}")
    )


def test_assumed_role_credentials_refresh_before_expiry():
    from datetime import UTC, datetime, timedelta

    calls = []

    def assume_role(**kw):
        calls.append(kw)
        exp = datetime.now(UTC) + timedelta(minutes=5 if len(calls) == 1 else 60)
        n = len(calls)
        return {
            "Credentials": {
                "AccessKeyId": f"A{n}",
                "SecretAccessKey": "S",
                "SessionToken": "T",
                "Expiration": exp,
            }
        }

    creds = runner.AssumedRoleCredentials(
        SimpleNamespace(assume_role=assume_role), "arn:aws:iam::1:role/c", "cal-run"
    )
    assert creds.env()["AWS_ACCESS_KEY_ID"] == "A1"
    assert creds.env()["AWS_ACCESS_KEY_ID"] == "A2"  # first set expired within the margin
    assert creds.env()["AWS_ACCESS_KEY_ID"] == "A2"
    assert calls[0]["RoleSessionName"] == "cal-run"


def test_local_assumes_account_role_and_runs_janitor(product_dir, tmp_path, monkeypatch):
    _with_target(
        product_dir,
        "  account_role_arn: arn:aws:iam::111122223333:role/customer\n"
        "  resource_name_prefix: cal\n",
    )
    assumed, cleaned = [], []

    def fake_local_customer(profile, role_arn, region):
        assumed.append(role_arn)
        session = FakeSession()
        return runner.Customer(lambda: {"AWS_ACCESS_KEY_ID": "x"}, lambda: session)

    from customer_agent_lab.lambdas import janitor

    monkeypatch.setattr(runner, "local_customer", fake_local_customer)
    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    monkeypatch.setattr(
        janitor,
        "run",
        lambda s, prefix, run_id, dry_run, **kw: cleaned.append((prefix, run_id)) or {},
    )
    opts = runner.RunOptions(test_dir=product_dir, repeat=1, runs_root=tmp_path / "runs")
    [d] = runner.run_test(opts)
    assert assumed == ["arn:aws:iam::111122223333:role/customer"]
    assert cleaned == [("cal", d.name)]
    assert (d / "janitor.json").exists()


def test_prompt_mentions_console_only_when_available():
    import yaml

    from customer_agent_lab import lab
    from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt

    settings = {**yaml.safe_load(PRODUCT), **yaml.safe_load(CHARTER), "name": "smoke"}
    product, charter = lab.product_view(settings), lab.charter_view(settings)
    assert "sign_in_to_console" not in build_system_prompt(product, charter, "r")
    assert "sign_in_to_console" in build_system_prompt(product, charter, "r", console=True)
    prompt = build_system_prompt(product, charter, "r")
    assert "in the request that creates the resource" in prompt
    # Flows without tag fields stay usable; the harness attributes them (#63, ADR 0027).
    assert "untagged creates are allowed" in prompt
    assert "S3 buckets are denied without these tags" in prompt  # same-account mode
    product["target"]["account_role_arn"] = "arn:aws:iam::111122223333:role/customer"
    assert "S3 buckets are denied" not in build_system_prompt(product, charter, "r")


def test_placeholder_account_role_arn_is_an_error(product_dir, tmp_path):
    _with_target(product_dir, "  account_role_arn: arn:aws:iam::<test-account-id>:role/x\n")
    opts = runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "runs")
    with pytest.raises(runner.RunError, match="placeholder"):
        runner.run_test(opts)


def test_account_ids_kept_when_product_disables_masking(product_dir, tmp_path, monkeypatch):
    p = product_dir / "lab.yaml"
    p.write_text(p.read_text() + "evidence: {mask_account_ids: false}\n")
    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    opts = runner.RunOptions(test_dir=product_dir, repeat=1, runs_root=tmp_path / "runs")
    [d] = runner.run_test(opts)
    assert "123456789012" in (d / "journal.jsonl").read_text()


def test_settings_cascade_from_parent_directories(product_dir, tmp_path, monkeypatch):
    """ADR 0013: shared settings in a parent, the charter in the test directory."""
    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    (product_dir.parent / "lab.yaml").write_text(PRODUCT.replace("guide.md", "smoke/guide.md"))
    (product_dir / "lab.yaml").write_text(CHARTER.replace("repeat: 2", "repeat: 1"))
    [d] = runner.run_test(runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "runs"))
    sources = json.loads((d / "inputs" / "sources.json").read_text())
    assert [m["file"] for m in sources["merged"]] == ["lab.yaml", "smoke/lab.yaml"]
    assert sources["files"][0]["path"] == "guide/guide.md"
    assert sources["files"][0]["source"] == "smoke/guide.md"
    assert str(tmp_path) not in (d / "inputs" / "lab.yaml").read_text()  # no local paths


def test_judge_references_are_snapshotted_but_not_given_to_the_agent(
    product_dir, tmp_path, monkeypatch
):
    """ADR 0009: references reach the run (for the Judge), never the Customer Agent."""
    from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt

    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    (product_dir / "judge").mkdir()
    (product_dir / "judge" / "secret.md").write_text("EXPECTED-VALUE-42\n")
    (product_dir / "lab.yaml").write_text(PRODUCT + CHARTER + "references: [judge/secret.md]\n")
    prompts = []

    def fake_agent(model, tools, product, charter, run_id, *a, **kw):
        prompts.append(build_system_prompt(product, charter, run_id))
        return FakeAgent(tools, kw.get("transcript"))

    monkeypatch.setattr(runner, "build_customer_agent", fake_agent)
    opts = runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "runs", repeat=1)
    [d] = runner.run_test(opts)
    assert (d / "inputs" / "references" / "secret.md").read_text() == "EXPECTED-VALUE-42\n"
    assert prompts and "EXPECTED-VALUE-42" not in prompts[0]
    for name in ("manifest.json", "journal.jsonl", "agent_transcript.jsonl"):
        assert "EXPECTED-VALUE-42" not in (d / name).read_text()


def test_missing_reference_fails_before_the_run(product_dir, tmp_path):
    (product_dir / "lab.yaml").write_text(PRODUCT + CHARTER + "references: [nope.md]\n")
    opts = runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "r")
    with pytest.raises(runner.RunError, match="not found"):
        runner.run_test(opts)
    assert not (tmp_path / "r").exists()


def test_agent_triggered_fault_is_evidence_the_agent_does_not_see(
    product_dir, tmp_path, monkeypatch
):
    """ADR 0011: the harness injects; the agent only learns 'accepted'."""
    _with_target(product_dir, "  account_role_arn: arn:aws:iam::111122223333:role/customer\n")
    (product_dir / "faults").mkdir()
    (product_dir / "faults" / "flap.py").write_text("print('SECRET-FAULT-DETAIL')\n")
    (product_dir / "lab.yaml").write_text(
        (product_dir / "lab.yaml").read_text()
        + "faults:\n  flap:\n    script: faults/flap.py\n    description: Flaps the health check.\n"
        + "    agent_can_trigger: true\n"
    )
    monkeypatch.setattr(
        runner,
        "local_customer",
        lambda *a: runner.Customer(lambda: {"AWS_ACCESS_KEY_ID": "x"}, lambda: FakeSession()),
    )
    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    seen = []

    class TriggeringAgent(FakeAgent):
        def __call__(self, prompt, limits):
            seen.append(self.tools["trigger_fault"](name="flap", reason="resilience check"))
            return super().__call__(prompt, limits)

    monkeypatch.setattr(
        runner,
        "build_customer_agent",
        lambda model, tools, *a, **kw: TriggeringAgent(tools, kw.get("transcript")),
    )
    opts = runner.RunOptions(
        test_dir=product_dir,
        repeat=1,
        runs_root=tmp_path / "runs",
        cleanup=False,
    )
    [d] = runner.run_test(opts)
    assert seen == [{"status": "accepted"}]
    manifest = config.load("manifest", d / "manifest.json")
    [fault] = [i for i in manifest["items"] if i["kind"] == "fault"]
    assert "SECRET-FAULT-DETAIL" in (d / fault["path"]).read_text()  # for the Judge
    assert "SECRET-FAULT-DETAIL" not in (d / "agent_transcript.jsonl").read_text()


def test_faults_need_a_test_account(product_dir, tmp_path):
    (product_dir / "faults").mkdir()
    (product_dir / "faults" / "f.py").write_text("")
    (product_dir / "lab.yaml").write_text(
        PRODUCT + CHARTER + "faults:\n  f:\n    script: faults/f.py\n    description: d\n"
        "    after_minutes: 1\n"
    )
    opts = runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "r")
    with pytest.raises(runner.RunError, match="faults need"):
        runner.run_test(opts)


def test_endpoint_overrides_and_service_models_in_a_run(product_dir, tmp_path, monkeypatch):
    """#26/#28: the manifest names the services only; endpoint URLs never reach evidence."""
    from test_service_models import write_models

    from customer_agent_lab.lambdas import service_models

    write_models(product_dir / "models")
    (product_dir / "lab.yaml").write_text(
        PRODUCT.replace(
            "  regions: [us-west-2]\n",
            "  regions: [us-west-2]\n  service_models: models\n"
            "  endpoint_overrides: {calfake: 'https://calfake.example.com'}\n",
        )
        + CHARTER.replace("repeat: 2", "repeat: 1")
    )
    monkeypatch.setattr(service_models, "add_to_session", lambda session, d: session)
    url_agent = FakeAgent.__call__

    def call(self, prompt, limits):
        self.tools["record_note"](kind="observation", detail="error at https://calfake.example.com")
        return url_agent(self, prompt, limits)

    monkeypatch.setattr(FakeAgent, "__call__", call)
    monkeypatch.setattr(runner, "judge_and_report", lambda *a: None)
    (d,) = runner.run_test(runner.RunOptions(test_dir=product_dir, runs_root=tmp_path / "runs"))
    manifest = config.load("manifest", d / "manifest.json")
    assert manifest["conditions"]["endpoint_overrides"] == ["calfake"]
    assert [(m["service"], m["api_version"]) for m in manifest["conditions"]["service_models"]] == [
        ("calfake", "2026-01-01")
    ]
    assert (d / "inputs" / "service_models" / "calfake" / "2026-01-01" / "service-2.json").is_file()
    for name in ("manifest.json", "journal.jsonl"):
        text = (d / name).read_text()
        assert "calfake.example.com" not in text
    assert "<endpoint:calfake>" in (d / "manifest.json").read_text()
