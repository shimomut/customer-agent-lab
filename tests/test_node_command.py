import json
import os
import sys
from pathlib import Path

import pytest
from fakes import FAKE_ACCESS_KEY_ID
from test_api_exec import FakeRunner

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools import node_shell
from customer_agent_lab.tools.api_exec import CommandRejected, CommandResult, parse_and_check
from customer_agent_lab.tools.node_command import (
    HELPER_FILE,
    PLUGIN,
    NodeCommandRejected,
    build_spec,
    call_limits,
    check,
    helper_argv,
    make_node_tool,
    node_limit,
    parse_nodes,
    policy_from,
    summarize,
)
from customer_agent_lab.tools.sandbox_tools import install_script

NODE = "sagemaker-cluster:abc123def456_worker-group-1-i-0123456789abcdef0"
SPEC = {"allowed_commands": ["nvidia-smi", "sinfo", "ls", "cat"], "denied_options": ["--force"]}


@pytest.fixture
def policy():
    return policy_from(SPEC)


# --- policy -----------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["nvidia-smi", "sinfo -N -l", "cat '/var/log/my file.log'"])
def test_allowed(command, policy):
    assert check(command, policy)[0] in SPEC["allowed_commands"]


@pytest.mark.parametrize(
    ("command", "words"),
    [
        # #52: shell metacharacters inside quotes are one plain argument.
        (
            'grep -E "^SlurmctldHost|^StorageHost|^StorageLoc" /etc/a.conf /etc/b.conf',
            ["grep", "-E", "^SlurmctldHost|^StorageHost|^StorageLoc", "/etc/a.conf", "/etc/b.conf"],
        ),
        ("grep 'a;b&c<d>e(f){g}' x", ["grep", "a;b&c<d>e(f){g}", "x"]),
        # Single quotes are literal: nothing is expanded there.
        ("grep '$HOME `id` \\ !x #y' x", ["grep", "$HOME `id` \\ !x #y", "x"]),
        ('grep "it\'s" x', ["grep", "it's", "x"]),
        ("grep 'say \"hi\"' x", ["grep", 'say "hi"', "x"]),
        ("grep -c 'a#b' x", ["grep", "-c", "a#b", "x"]),
    ],
)
def test_quoted_metacharacters_are_allowed(command, words):
    policy = policy_from({**SPEC, "allowed_commands": ["grep"]})
    assert check(command, policy) == words


@pytest.mark.parametrize(
    "command",
    [
        'grep "$HOME" x',  # the shell expands these inside double quotes
        'grep "`id`" x',
        'grep "a\\|b" x',
        'grep "!!" x',
        'grep "a" | head',  # outside the quotes
        "grep 'a'; id",
        "grep 'a'' && id'x && id",
        'grep "a"b; id',
        "grep 'a' # comment",
        "grep 'a\nb' x",  # a newline inside quotes too
        "grep 'a\x03' x",  # control characters reach the terminal
        "grep \\| x",  # backslash outside quotes
    ],
)
def test_metacharacters_still_rejected(command):
    policy = policy_from({**SPEC, "allowed_commands": ["grep"]})
    with pytest.raises(NodeCommandRejected, match="one plain command"):
        check(command, policy)


def test_unterminated_double_quote(policy):
    with pytest.raises(NodeCommandRejected, match="could not parse"):
        check('cat "x', policy)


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
        ("cat x\\", "one plain command"),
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
        check(command, policy)


@pytest.mark.parametrize(
    ("nodes", "expected"),
    [
        ("i-0123456789abcdef0", {"kind": "ids", "targets": ["i-0123456789abcdef0"]}),
        (
            f"i-0123456789abcdef0,{NODE},i-0123456789abcdef0",
            {"kind": "ids", "targets": ["i-0123456789abcdef0", NODE]},
        ),
        ("hyperpod:my-cluster", {"kind": "hyperpod", "cluster": "my-cluster"}),
        (
            "hyperpod:my-cluster/worker-1",
            {"kind": "hyperpod", "cluster": "my-cluster", "group": "worker-1"},
        ),
        ("tag:Name=my node", {"kind": "tag", "key": "Name", "value": "my node"}),
    ],
)
def test_parse_nodes(nodes, expected):
    assert parse_nodes(nodes) == expected


@pytest.mark.parametrize(
    "nodes",
    ["i-xyz", "sagemaker-cluster:abc", "i-0123456789abcdef0;id", "", "hyperpod:", "tag:k=v;id"],
)
def test_rejected_nodes(nodes):
    with pytest.raises(NodeCommandRejected, match="nodes must be"):
        parse_nodes(nodes)


def test_too_many_ids():
    ids = ",".join(f"i-{n:017x}" for n in range(65))
    with pytest.raises(NodeCommandRejected, match="at most 64"):
        parse_nodes(ids)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"allowed_commands": []}, "at least one"),
        ({"allowed_commands": ["bash"]}, "may not include"),
        ({"allowed_commands": ["sudo", "ls"]}, "may not include"),
        ({"allowed_commands": ["/bin/ls"]}, "program names"),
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


def test_scripts_need_the_setting(tmp_path, policy):
    with pytest.raises(NodeCommandRejected, match="not available"):
        build_spec(NODE, "", "check.sh", policy, tmp_path)
    scripts = policy_from({**SPEC, "allow_scripts": True})
    spec = build_spec(NODE, "", "check.sh", scripts, tmp_path)
    assert spec["script_file"] == "check.sh" and "command" not in spec
    with pytest.raises(NodeCommandRejected, match="working directory"):
        build_spec(NODE, "", "../x.sh", scripts, tmp_path)
    with pytest.raises(NodeCommandRejected, match="either"):
        build_spec(NODE, "ls", "check.sh", scripts, tmp_path)


def test_helper_argv():
    local = helper_argv("local", {"x": 1})
    assert local[0] == sys.executable and local[2] == node_shell.__file__
    assert helper_argv("agentcore", {"x": 1})[:3] == ["python3", "-I", HELPER_FILE]


def test_run_cli_rejects_interactive_sessions(tmp_path):
    for command in [
        "aws ssm start-session --target i-0123456789abcdef0",
        "aws ecs execute-command",
    ]:
        with pytest.raises(CommandRejected, match="interactive session"):
            parse_and_check(command, tmp_path)


def test_plugin_is_installed_but_not_offered_to_run_cli(tmp_path):
    plugin = {
        "url": "https://example.com/plugin.tar.gz",
        "sha256": "a" * 64,
        "archive_member": "bin/session-manager-plugin",
    }
    policy = policy_from({**SPEC, "plugin": plugin})
    assert policy.plugin.name == PLUGIN
    assert "install -m 0755" in install_script([policy.plugin])
    with pytest.raises(CommandRejected, match="not available"):
        parse_and_check(f"{PLUGIN} x", tmp_path, {PLUGIN: policy.plugin.policy})


# --- output parsing ---------------------------------------------------------------------


def test_extract_takes_the_output_after_the_last_echo():
    line = node_shell.wrap("sinfo", "__cal_do", "ne_x__")
    raw = f"{line}\r\r\n{line}\r\nNODELIST\r\nnode-1\r\n\x1b[0m__cal_done_x__:3\r\nsh-5.2# "
    assert node_shell.extract(raw, "__cal_done_x__") == ("NODELIST\nnode-1", 3)
    # Still running: the output so far, without the echo of the input line (#51).
    raw = f"{line}\r\nstarted\r\n"
    assert node_shell.extract(raw, "__cal_done_x__") == ("started", None)


def test_summarize_groups_equal_results():
    nodes = [
        {"target": "a", "status": "completed", "exit_code": 0, "output": "ok"},
        {"target": "b", "status": "completed", "exit_code": 0, "output": "ok"},
        {"target": "c", "status": "error", "error": "no shell prompt", "output": ""},
    ]
    groups = summarize(nodes)
    assert [g["nodes"] for g in groups] == [["a", "b"], ["c"]]
    assert groups[1]["error"] == "no shell prompt" and "exit_code" not in groups[1]


# --- the helper, through a real pseudo-terminal ------------------------------------------

FAKE_AWS = r"""#!{python}
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["ssm", "start-session"]:
    target = args[args.index("--target") + 1]
    if target.endswith("dead"):
        print("An error occurred (TargetNotConnected): not connected"); sys.exit(254)
    print("\nStarting session with SessionId: someone-0123456789abcdef0\n", flush=True)
    env = dict(os.environ, PS1="sh-5.2# ", NODE=target)
    os.execve("/bin/sh", ["sh", "-i"], env)
if args[:2] == ["sagemaker", "describe-cluster"]:
    print(json.dumps({{"ClusterArn": "arn:aws:sagemaker:us-west-2:111122223333:cluster/abc123"}}))
elif args[:2] == ["sagemaker", "list-cluster-nodes"]:
    def node(group, letter, status):
        return {{"InstanceGroupName": group, "InstanceId": "i-000000000000000" + letter,
                 "InstanceStatus": {{"Status": status}}}}
    print(json.dumps({{"ClusterNodeSummaries": [
        node("workers", "a", "Running"), node("workers", "b", "Pending"),
        node("controller", "c", "Running")]}}))
elif args[:2] == ["ec2", "describe-instances"]:
    print(json.dumps(["i-0000000000000000d"]))
else:
    print("unexpected " + " ".join(args), file=sys.stderr); sys.exit(2)
"""


@pytest.fixture
def fake_aws(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(FAKE_AWS.format(python=sys.executable))
    aws.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _ids(*targets):
    return {"kind": "ids", "targets": list(targets)}


def test_helper_runs_a_command_and_reports_the_exit_code(fake_aws):
    out = node_shell.main({"selector": _ids("i-0000000000000000e"), "command": "ls nope-x"})
    [node] = out["nodes"]
    assert node["status"] == "completed", node
    assert node["exit_code"] != 0 and "nope-x" in node["output"]
    assert "SessionId" not in node["output"] and "__cal_done" not in node["output"]


def test_helper_resolves_hyperpod_nodes_and_skips_ones_not_running(fake_aws):
    selector = {"kind": "hyperpod", "cluster": "c", "group": "workers"}
    out = node_shell.main({"selector": selector, "command": "printf hi"})
    by_target = {n["target"]: n for n in out["nodes"]}
    running = by_target["sagemaker-cluster:abc123_workers-i-000000000000000a"]
    assert running["status"] == "completed", running
    assert running["output"] == "hi" and running["exit_code"] == 0
    assert by_target["sagemaker-cluster:abc123_workers-i-000000000000000b"]["status"] == "skipped"
    assert not any("controller" in t for t in by_target)


def test_helper_runs_a_script_file(fake_aws):
    Path("check.sh").write_text('for n in 1 2; do echo "line $n"; done\nexit 3\n')
    selector = {"kind": "tag", "key": "k", "value": "v"}
    out = node_shell.main({"selector": selector, "script_file": "check.sh"})
    [node] = out["nodes"]
    assert node["target"] == "i-0000000000000000d"
    assert node["output"] == "line 1\nline 2" and node["exit_code"] == 3
    assert out["script"].startswith("for n")


def test_helper_runs_nodes_in_parallel(fake_aws):
    targets = [f"i-00000000000000{n:03x}" for n in range(6)]
    out = node_shell.main({"selector": _ids(*targets), "command": "printf ok"})
    assert [n["output"] for n in out["nodes"]] == ["ok"] * 6


def test_helper_reports_a_session_that_does_not_start(fake_aws):
    out = node_shell.main({"selector": _ids("i-000000000000dead"), "command": "ls"})
    [node] = out["nodes"]
    assert node["status"] == "error" and "TargetNotConnected" in node["output"]


def test_helper_times_out(fake_aws):
    spec = {"selector": _ids("i-0000000000000000e"), "command": "sleep 5", "timeout_seconds": 1}
    assert node_shell.main(spec)["nodes"][0]["status"] == "timed_out"


def test_helper_stops_at_the_call_deadline_with_partial_output(fake_aws):
    """#51: a command still running at the call's deadline returns what it printed."""
    spec = {
        "selector": _ids("i-0000000000000000e"),
        "command": "echo started; sleep 30",
        "deadline_seconds": 6,
    }
    [node] = node_shell.main(spec)["nodes"]
    assert node["status"] == "timed_out", node
    assert node["output"].endswith("started") and "time limit" in node["error"]
    assert node["seconds"] < 15


def test_helper_does_not_start_nodes_after_the_deadline(fake_aws):
    spec = {"selector": _ids("i-0000000000000000e"), "command": "ls", "deadline_seconds": 0}
    [node] = node_shell.main(spec)["nodes"]
    assert node["status"] == "not_run" and "time limit" in node["error"]


def test_helper_rejects_a_large_script(fake_aws):
    Path("big.sh").write_text("#" * 3000)
    with pytest.raises(node_shell.ShellError, match="larger than"):
        node_shell.main({"selector": _ids("i-0"), "script_file": "big.sh"})


# --- the tool -----------------------------------------------------------------------------


def _helper_output(nodes):
    return CommandResult([], 0, json.dumps({"nodes": nodes}) + "\n", "", 2.0)


def test_tool_runs_the_helper_masks_and_groups(tmp_path, policy):
    store = EvidenceStore(tmp_path, "r1", Masker({"123456789012": "<account-id>"}))
    out = f"acct 123456789012 key {FAKE_ACCESS_KEY_ID}"
    nodes = [
        {"target": t, "status": "completed", "exit_code": 0, "output": out}
        for t in ("i-0000000000000000a", "i-0000000000000000b")
    ]
    runner = FakeRunner(_helper_output(nodes))
    tool = make_node_tool(runner, store, policy, "agentcore")
    result = tool(nodes="hyperpod:my-cluster", command="cat /etc/acct", purpose="check")
    assert result["status"] == "completed" and result["node_count"] == 2
    [group] = result["results"]
    assert group["nodes"] == ["i-0000000000000000a", "i-0000000000000000b"]
    assert "123456789012" not in group["output"] and FAKE_ACCESS_KEY_ID not in group["output"]
    argv = runner.calls[0]
    assert argv[:3] == ["python3", "-I", HELPER_FILE]
    assert json.loads(argv[3])["selector"] == {"kind": "hyperpod", "cluster": "my-cluster"}
    saved = json.loads((tmp_path / "r1" / result["evidence"]).read_text())
    assert saved["tool"] == "run_on_nodes" and len(saved["nodes"]) == 2
    assert "123456789012" not in json.dumps(saved)


def test_tool_rejects_without_running(tmp_path, policy):
    runner = FakeRunner(None)
    tool = make_node_tool(runner, EvidenceStore(tmp_path, "r1"), policy, "local")
    result = tool(nodes=NODE, command="bash", purpose="x")
    assert result["status"] == "rejected" and runner.calls == []


def test_tool_reports_helper_errors(tmp_path, policy):
    runner = FakeRunner(CommandResult([], 0, json.dumps({"error": "70 nodes match"}), "", 1.0))
    tool = make_node_tool(runner, EvidenceStore(tmp_path, "r1"), policy, "local")
    assert tool(nodes="hyperpod:c", command="ls", purpose="x")["reason"] == "70 nodes match"
    runner = FakeRunner(CommandResult([], 1, "", "Traceback ...", 1.0))
    tool = make_node_tool(runner, EvidenceStore(tmp_path, "r2"), policy, "local")
    assert "helper failed" in tool(nodes="hyperpod:c", command="ls", purpose="x")["reason"]


class RaisingRunner:
    def __init__(self, error):
        self.error = error
        self.timeouts = []

    def run(self, argv, timeout_seconds):
        self.timeouts.append(timeout_seconds)
        raise self.error


def _saved(tmp_path, run_id, result):
    return json.loads((tmp_path / run_id / result["evidence"]).read_text())


def test_tool_records_a_backend_call_that_raises(tmp_path, policy):
    """#51: the call is recorded with its error and duration, and the agent is told."""
    store = EvidenceStore(tmp_path, "r1")
    runner = RaisingRunner(TimeoutError("Read timeout on endpoint URL"))
    tool = make_node_tool(runner, store, policy, "agentcore")
    result = tool(nodes=NODE, command="sinfo", purpose="poll")
    assert result["status"] == "error" and "Read timeout" in result["reason"]
    saved = _saved(tmp_path, "r1", result)
    assert saved["command"] == "sinfo" and saved["purpose"] == "poll"
    assert "TimeoutError" in saved["error"] and saved["duration_seconds"] >= 0
    journal = (tmp_path / "r1" / "journal.jsonl").read_text()
    assert "Read timeout" in journal


def test_tool_records_a_timed_out_helper_with_partial_output(tmp_path, policy):
    store = EvidenceStore(tmp_path, "r1", Masker({"123456789012": "<account-id>"}))
    partial = CommandResult([], 124, "", "acct 123456789012 progress", 290.0, timed_out=True)
    tool = make_node_tool(FakeRunner(partial), store, policy, "agentcore")
    result = tool(nodes=NODE, command="sinfo", purpose="poll")
    assert result["status"] == "error" and "did not finish" in result["reason"]
    saved = _saved(tmp_path, "r1", result)
    assert saved["duration_seconds"] == 290.0
    assert saved["partial"]["stderr"] == "acct <account-id> progress"


def test_call_limits_stay_below_the_backend_limit():
    """#51: on AgentCore the helper finishes before the client's read timeout."""
    long = policy_from({**SPEC, "timeout_seconds": 600})
    deadline, timeout = call_limits(long, 300)
    assert timeout <= 300 - 15 and deadline < timeout
    assert node_limit(long, 300) < deadline
    local_deadline, _ = call_limits(long)
    assert local_deadline > 8 * 600 and node_limit(long) == 600


def test_the_helper_gets_the_deadline_and_the_runner_a_longer_timeout(tmp_path, policy):
    runner = RaisingRunner(OSError("boom"))
    runner.max_call_seconds = 300.0
    tool = make_node_tool(runner, EvidenceStore(tmp_path, "r1"), policy, "agentcore")
    tool(nodes=NODE, command="sinfo", purpose="x")
    deadline, timeout = call_limits(policy, 300)
    assert runner.timeouts == [timeout]
    doc = tool.tool_spec["description"]
    assert f"about {node_limit(policy, 300)} seconds" in doc and f"{deadline} seconds" in doc


def test_tool_doc_lists_programs_and_scripts(tmp_path, policy):
    store = EvidenceStore(tmp_path, "r1")
    doc = make_node_tool(FakeRunner(None), store, policy, "local").tool_spec["description"]
    assert "`nvidia-smi`" in doc and "write_file" not in doc
    scripts = policy_from({**SPEC, "allow_scripts": True})
    doc = make_node_tool(FakeRunner(None), store, scripts, "local").tool_spec["description"]
    assert "write_file" in doc


def test_schema_and_bundle_check():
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
    settings["target"]["node_commands"] = {"timeout_seconds": 10}
    with pytest.raises(config.ValidationError):
        config.validate("lab", settings)


def test_the_builtin_plugin_is_the_pinned_deb(policy):
    assert policy.plugin.release.archive == "deb"
    script = install_script([policy.plugin])
    assert "ar x" in script and "sha256sum -c" in script
    assert "/1.2.896.0/ubuntu_arm64/" in policy.plugin.release.url
