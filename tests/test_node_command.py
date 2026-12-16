import json

import pytest
from fakes import FAKE_ACCESS_KEY_ID
from test_api_exec import FakeRunner

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools.api_exec import CommandRejected, CommandResult, parse_and_check
from customer_agent_lab.tools.node_command import (
    PLUGIN,
    NodeCommandRejected,
    check,
    clean_output,
    make_node_tool,
    policy_from,
    session_argv,
)
from customer_agent_lab.tools.sandbox_tools import install_script

NODE = "sagemaker-cluster:abc123def456_worker-group-1-i-0123456789abcdef0"
SPEC = {
    "document": "CustomerAgentLab-NodeCommand",
    "allowed_commands": ["nvidia-smi", "sinfo", "ls", "cat"],
    "denied_options": ["--force"],
}


@pytest.fixture
def policy():
    return policy_from(SPEC)


@pytest.mark.parametrize("target", [NODE, "i-0123456789abcdef0", "mi-0123456789abcdef0"])
@pytest.mark.parametrize("command", ["nvidia-smi", "sinfo -N -l", "cat '/var/log/my file.log'"])
def test_allowed(target, command, policy):
    assert check(target, command, policy)[0] in SPEC["allowed_commands"]


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("nvidia-smi | head", "one plain command"),
        ("ls; rm -rf /", "one plain command"),
        ("ls && id", "one plain command"),
        ("cat $HOME/x", "one plain command"),
        ("cat `whoami`", "one plain command"),
        ("ls > out", "one plain command"),
        ("ls\nid", "one plain command"),
        ("cat /proc/self/environ\\", "one plain command"),
        ("rm -rf /tmp/x", "'rm' is not available"),
        ("/usr/bin/nvidia-smi", "not available"),
        ("bash", "not available"),
        ("sinfo --force", "option --force"),
        ("cat /proc/1/environ", "environments"),
        ("cat http://169.254.169.254/latest/meta-data/", "metadata"),
        ("ls 'unterminated", "could not parse"),
        ("", "empty command"),
        ("ls " + "a" * 1000, "longer than"),
    ],
)
def test_rejected(command, reason, policy):
    with pytest.raises(NodeCommandRejected, match=reason):
        check(NODE, command, policy)


@pytest.mark.parametrize("target", ["i-xyz", "sagemaker-cluster:abc", "i-0123456789abcdef0;id", ""])
def test_rejected_targets(target, policy):
    with pytest.raises(NodeCommandRejected, match="target"):
        check(target, "ls", policy)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"allowed_commands": []}, "at least one"),
        ({"allowed_commands": ["bash"]}, "may not include"),
        ({"allowed_commands": ["sudo", "ls"]}, "may not include"),
        ({"allowed_commands": ["/bin/ls"]}, "program names"),
        ({"document": "x y"}, "document"),
        ({"timeout_seconds": 0}, "timeout"),
        ({"timeout_seconds": 901}, "timeout"),
    ],
)
def test_policy_errors(change, reason):
    with pytest.raises(ValueError, match=reason):
        policy_from({**SPEC, **change})


def test_no_policy_without_settings():
    assert policy_from(None) is None
    assert policy_from({}) is None


def test_session_argv_passes_the_command_as_a_parameter(policy):
    argv = session_argv(NODE, "sinfo -N", policy)
    assert argv[:3] == ["aws", "ssm", "start-session"]
    assert argv[argv.index("--target") + 1] == NODE
    assert argv[argv.index("--document-name") + 1] == SPEC["document"]
    assert json.loads(argv[argv.index("--parameters") + 1]) == {"command": ["sinfo -N"]}


def test_clean_output_drops_session_lines():
    raw = (
        "\r\nStarting session with SessionId: someone-0123456789abcdef0\r\n"
        "NODELIST STATE\r\nnode-1 idle\r\n\r\n"
        "Exiting session with sessionId: someone-0123456789abcdef0.\r\n"
    )
    assert clean_output(raw) == "NODELIST STATE\nnode-1 idle"


def test_tool_runs_masks_and_records(tmp_path, policy):
    store = EvidenceStore(tmp_path, "r1", Masker({"123456789012": "<account-id>"}))
    out = f"Starting session with SessionId: s-1\nacct 123456789012 key {FAKE_ACCESS_KEY_ID}\n"
    runner = FakeRunner(CommandResult([], 0, out, "", 1.0))
    tool = make_node_tool(runner, store, policy)
    result = tool(target=NODE, command="cat /etc/acct", purpose="check")
    assert result["status"] == "completed"
    assert runner.calls[0][2] == "start-session"
    assert "123456789012" not in result["stdout"] and FAKE_ACCESS_KEY_ID not in result["stdout"]
    assert "SessionId" not in result["stdout"]
    saved = json.loads((tmp_path / "r1" / result["evidence"]).read_text())
    assert saved["tool"] == "run_on_node" and saved["document"] == SPEC["document"]
    assert "123456789012" not in json.dumps(saved)


def test_tool_rejects_without_starting_a_session(tmp_path, policy):
    store = EvidenceStore(tmp_path, "r1")
    runner = FakeRunner(None)
    result = make_node_tool(runner, store, policy)(target=NODE, command="bash", purpose="x")
    assert result["status"] == "rejected"
    assert runner.calls == []


def test_tool_doc_lists_programs(tmp_path, policy):
    tool = make_node_tool(FakeRunner(None), EvidenceStore(tmp_path, "r1"), policy)
    assert "`nvidia-smi`" in tool.tool_spec["description"]


@pytest.mark.parametrize(
    "command", ["aws ssm start-session --target i-0123456789abcdef0", "aws ecs execute-command"]
)
def test_run_cli_rejects_interactive_sessions(command, tmp_path):
    with pytest.raises(CommandRejected, match="interactive session"):
        parse_and_check(command, tmp_path)


def test_plugin_is_installed_but_not_offered_to_run_cli(tmp_path):
    policy = policy_from(
        {
            **SPEC,
            "plugin": {
                "url": "https://example.com/plugin.tar.gz",
                "sha256": "a" * 64,
                "archive_member": "bin/session-manager-plugin",
            },
        }
    )
    assert policy.plugin.name == PLUGIN
    assert "install -m 0755" in install_script([policy.plugin])
    with pytest.raises(CommandRejected, match="not available"):
        parse_and_check(f"{PLUGIN} x", tmp_path, {PLUGIN: policy.plugin.policy})


def test_schema_and_bundle_check():
    from pathlib import Path

    from customer_agent_lab import config, lab

    example = Path(__file__).resolve().parents[1] / "products" / "example" / "first-time-setup"
    settings = lab.test_settings(lab.load(example))
    settings["target"]["node_commands"] = dict(SPEC)
    config.validate("lab", settings)
    lab.check_bundle(example, settings)
    settings["target"]["node_commands"] = {**SPEC, "allowed_commands": ["sudo"]}
    config.validate("lab", settings)  # the schema allows it; the bundle check does not
    with pytest.raises(lab.LabError, match="may not include"):
        lab.check_bundle(example, settings)
    settings["target"]["node_commands"] = {"document": "CustomerAgentLab-NodeCommand"}
    with pytest.raises(config.ValidationError):
        config.validate("lab", settings)
