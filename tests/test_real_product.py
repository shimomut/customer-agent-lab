"""ADR 0007 features: cross-account sandbox credentials, CLI tools, scripts, wait,
fixtures, product rubric and working method."""

import json
import sys
from pathlib import Path

import pytest
from test_agentcore import FakeCI

from customer_agent_lab import fixtures
from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt
from customer_agent_lab.agents.judge.judge import load_rubric
from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools.agentcore_backends import CodeInterpreterRunner, build_shell_command
from customer_agent_lab.tools.api_exec import CommandResult
from customer_agent_lab.tools.journal import make_wait_tool
from customer_agent_lab.tools.sandbox_tools import RELEASES, TOOLS_DIR, install_script
from customer_agent_lab.tools.scripts import make_script_tool

RUN = "20261214T120000Z-abc123"


def test_shell_command_carries_credentials_and_tool_path():
    cmd = build_shell_command(
        ["kubectl", "get", "pods"], "us-west-2", 60, {"AWS_SESSION_TOKEN": "t o"}, TOOLS_DIR
    )
    assert f"PATH={TOOLS_DIR}:" in cmd and "'AWS_SESSION_TOKEN=t o'" in cmd
    assert cmd.endswith("timeout 60 kubectl get pods")


def test_runner_installs_tools_once_and_passes_fresh_credentials():
    fake = FakeCI()
    n = iter(range(10))
    runner = CodeInterpreterRunner(
        "ci",
        "us-west-2",
        "us-west-2",
        client=fake,
        credentials=lambda: {"AWS_ACCESS_KEY_ID": f"K{next(n)}"},
        cli_tools=["kubectl"],
    )
    runner.run(["kubectl", "version"], 30)
    runner.run(["aws", "s3", "ls"], 30)
    commands = [c[1]["command"] for c in fake.calls if c[0] == "executeCommand"]
    assert len(commands) == 3 and "sha256sum -c" in commands[0]
    assert "AWS_ACCESS_KEY_ID=K0" in commands[1] and "AWS_ACCESS_KEY_ID=K1" in commands[2]


def test_install_script_pins_and_verifies():
    script = install_script(["kubectl", "helm"])
    for r in RELEASES.values():
        assert r.url in script and r.sha256 in script
    assert script.index("sha256sum -c") < script.index("install -m 0755")
    with pytest.raises(ValueError):
        install_script(["curl-anything"])


class FakeScriptRunner:
    def __init__(self, stdout="ok"):
        self.files, self.argv, self.stdout = {}, None, stdout

    def write_file(self, path, data):
        self.files[path] = data

    def run(self, argv, timeout_seconds):
        self.argv, self.timeout = argv, timeout_seconds
        return CommandResult(argv, 0, self.stdout, "", 0.1)


def test_script_tool_records_code_and_masks_output(tmp_path):
    masker = Masker()
    masker.add_account("123456789012")
    store = EvidenceStore(tmp_path, RUN, masker)
    runner = FakeScriptRunner(stdout="account 123456789012")
    t = make_script_tool(runner, store)
    out = t(language="python", code="print('<account-id>')", purpose="p", timeout_minutes=99)
    assert runner.argv[:2] == ["python3", "-u"] and runner.timeout == 30 * 60
    assert runner.files[runner.argv[-1]] == b"print('123456789012')"  # unmasked for running
    assert out["stdout"] == "account <account-id>"
    saved = (store.run_dir / out["evidence"]).read_text()
    assert "123456789012" not in saved and "print('<account-id>')" in saved


def test_wait_tool_respects_budget(tmp_path):
    slept = []
    t = make_wait_tool(EvidenceStore(tmp_path, RUN), lambda: 600, sleep=slept.append)
    out = t(minutes=30, reason="cluster creating")
    assert slept == [300] and out["waited_minutes"] == 5.0


class FakeCfn:
    def __init__(self, statuses, events=None):
        self.statuses, self.events, self.created = list(statuses), events or {}, None

    def create_stack(self, **kw):
        self.created = kw
        return {"StackId": "arn:root"}

    def describe_stacks(self, StackName):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {
            "Stacks": [
                {
                    "StackStatus": status,
                    "Outputs": [{"OutputKey": "Cluster", "OutputValue": "hp-1"}],
                }
            ]
        }

    def describe_stack_events(self, StackName):
        return {"StackEvents": self.events.get(StackName, [])}


def _product(tmp_path):
    (tmp_path / "params.json").write_text(
        json.dumps([{"ParameterKey": "ResourceNamePrefix", "ParameterValue": "hp-{run_id_short}"}])
    )
    return {
        "tags": {"product": "hp"},
        "fixtures": {
            "rig": {
                "type": "cloudformation",
                "template_url": "https://example.com/t.yaml",
                "parameters_file": "params.json",
                "capabilities": ["CAPABILITY_AUTO_EXPAND"],
                "description": "A cluster",
            }
        },
    }


class FakeSession:
    def __init__(self, cfn):
        self.cfn = cfn

    def client(self, name, region_name=None):
        return self.cfn


def test_fixture_created_tagged_and_described(tmp_path):
    cfn = FakeCfn(["CREATE_IN_PROGRESS", "CREATE_COMPLETE"])
    env = fixtures.prepare(
        FakeSession(cfn),
        _product(tmp_path),
        {"fixtures": ["rig"]},
        tmp_path,
        RUN,
        "us-west-2",
        sleep=lambda s: None,
    )
    assert cfn.created["StackName"] == "cal-rig-abc123"
    assert cfn.created["Parameters"][0]["ParameterValue"] == "hp-abc123"
    assert {"Key": "run_id", "Value": RUN} in cfn.created["Tags"]
    assert env[0]["outputs"] == {"Cluster": "hp-1"}
    prompt = build_system_prompt(
        {
            "name": "P",
            "tags": {"product": "hp"},
            "target": {"regions": ["us-west-2"]},
            "budget": {"max_minutes_per_run": 5, "max_usd_per_run": 1},
        },
        {"persona": "p", "goal": "g", "exit_criteria": ["e"]},
        RUN,
        environment=env,
        method="Keep a log of timestamps.",
    )
    assert "# Your existing environment" in prompt and "Cluster: hp-1" in prompt
    assert "# Working method\nKeep a log of timestamps." in prompt


def test_fixture_failure_reads_nested_events(tmp_path):
    events = {
        "arn:root": [
            {
                "ResourceStatus": "CREATE_FAILED",
                "LogicalResourceId": "VPCStack",
                "ResourceStatusReason": "Embedded stack failed",
                "ResourceType": "AWS::CloudFormation::Stack",
                "PhysicalResourceId": "arn:nested",
            }
        ],
        "arn:nested": [
            {
                "ResourceStatus": "CREATE_FAILED",
                "LogicalResourceId": "Subnet",
                "ResourceStatusReason": "Value (use2-az1) is invalid",
                "ResourceType": "AWS::EC2::Subnet",
            }
        ],
    }
    with pytest.raises(fixtures.FixtureError, match="use2-az1"):
        fixtures.prepare(
            FakeSession(FakeCfn(["ROLLBACK_COMPLETE"], events)),
            _product(tmp_path),
            {"fixtures": ["rig"]},
            tmp_path,
            RUN,
            "us-west-2",
            sleep=lambda s: None,
        )


def test_undefined_fixture_is_an_error(tmp_path):
    with pytest.raises(fixtures.FixtureError, match="not defined"):
        fixtures.prepare(
            FakeSession(FakeCfn(["CREATE_COMPLETE"])),
            {"tags": {}},
            {"fixtures": ["x"]},
            tmp_path,
            RUN,
            "us-west-2",
        )


def test_product_rubric_snapshot_wins(tmp_path):
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "rubric.md").write_text("P0/P1/P2 rubric")
    assert load_rubric("test", tmp_path) == "P0/P1/P2 rubric"
    assert load_rubric("test", tmp_path / "nothing") != "P0/P1/P2 rubric"


def test_platform_targets_file(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra" / "platform"))
    pytest.importorskip("aws_cdk")
    from stack import load_targets

    assert load_targets(tmp_path / "none.json") == []
    f = tmp_path / "targets.json"
    f.write_text(json.dumps({"test_accounts": [{"account_id": "1"}]}))
    with pytest.raises(ValueError):
        load_targets(f)
