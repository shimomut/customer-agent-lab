"""ADR 0007 features: cross-account sandbox credentials, CLI tools, scripts, wait,
fixtures, product rubric and working method."""

import json
import sys
from pathlib import Path

import pytest
from test_agentcore import FakeCI

from customer_agent_lab import config, fixtures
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


class MultiCfn:
    """Fake CloudFormation with one status script per stack name."""

    def __init__(self, scripts):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.created, self.polls = [], []

    def create_stack(self, **kw):
        self.created.append(kw)
        return {"StackId": kw["StackName"]}

    def describe_stacks(self, StackName):
        self.polls.append(StackName)
        script = self.scripts[StackName]
        status = script.pop(0) if len(script) > 1 else script[0]
        return {
            "Stacks": [
                {"StackStatus": status, "Outputs": [{"OutputKey": "VpcId", "OutputValue": "vpc-1"}]}
            ]
        }


def test_fixtures_run_in_parallel_and_wait_for_dependencies(tmp_path):
    (tmp_path / "b.json").write_text(json.dumps([{"ParameterKey": "P", "ParameterValue": "x"}]))
    (tmp_path / "c.json").write_text(
        json.dumps([{"ParameterKey": "VpcId", "ParameterValue": "{fixture:b.VpcId}"}])
    )
    spec = {"type": "cloudformation", "template_url": "https://example.com/t.yaml"}
    product = {
        "tags": {"product": "hp"},
        "fixtures": {
            "a": spec,
            "b": {**spec, "parameters_file": "b.json"},
            "c": {**spec, "parameters_file": "c.json"},
        },
    }
    cfn = MultiCfn(
        {
            "cal-a-abc123": ["CREATE_IN_PROGRESS", "CREATE_COMPLETE"],
            "cal-b-abc123": ["CREATE_IN_PROGRESS", "CREATE_IN_PROGRESS", "CREATE_COMPLETE"],
            "cal-c-abc123": ["CREATE_COMPLETE"],
        }
    )
    sleeps = []
    env = fixtures.prepare(
        FakeSession(cfn),
        product,
        {"fixtures": ["c", "a", "b"]},
        tmp_path,
        RUN,
        "us-west-2",
        sleep=sleeps.append,
    )
    names = [c["StackName"] for c in cfn.created]
    assert names == ["cal-a-abc123", "cal-b-abc123", "cal-c-abc123"]  # c waited for b
    assert cfn.created[2]["Parameters"] == [{"ParameterKey": "VpcId", "ParameterValue": "vpc-1"}]
    assert [e["name"] for e in env] == ["c", "a", "b"]  # the charter's order
    assert len(sleeps) == 2  # a and b polled together, not one after the other


def test_fixture_dependency_outside_the_charter_is_an_error(tmp_path):
    (tmp_path / "c.json").write_text(
        json.dumps([{"ParameterKey": "VpcId", "ParameterValue": "{fixture:b.VpcId}"}])
    )
    spec = {"type": "cloudformation", "template_url": "https://e/t", "parameters_file": "c.json"}
    with pytest.raises(fixtures.FixtureError, match="does not use"):
        fixtures.prepare(
            FakeSession(MultiCfn({})),
            {"tags": {}, "fixtures": {"c": spec, "b": spec}},
            {"fixtures": ["c"]},
            tmp_path,
            RUN,
            "us-west-2",
        )


def test_turn_cap_comes_from_the_test_budget(tmp_path):
    from customer_agent_lab import lab
    from customer_agent_lab.runner import RunOptions, max_turns

    settings = {
        "name": "t",
        "product": "P",
        "budget": {"max_minutes_per_run": 60, "max_usd_per_run": 5, "max_turns": 400},
        "tags": {"product": "p"},
        "charter": {"persona": "p", "goal": "g", "exit_criteria": ["x"]},
    }
    product, charter = lab.product_view(settings), lab.charter_view(settings)
    opts = RunOptions(test_dir=tmp_path)
    assert max_turns(opts, charter, product) == 400
    del settings["budget"]["max_turns"]
    assert max_turns(opts, lab.charter_view(settings), lab.product_view(settings)) == 150


def test_review_my_notes_returns_own_notes(tmp_path):
    from customer_agent_lab.tools.journal import DenyAll, SessionState, make_journal_tools

    store = EvidenceStore(tmp_path, RUN, Masker())
    record, review = make_journal_tools(store, SessionState(), DenyAll())[:2]
    record(kind="progress", detail="case 1 done")
    record(kind="observation", detail="banner text")
    store.record("note", "fixture: x", data={"kind": "fixture"})  # harness notes are hidden
    out = review(kind="", last=10)
    assert [n["kind"] for n in out["notes"]] == ["progress", "observation"]
    assert review(kind="progress", last=10)["notes"][0]["detail"] == "case 1 done"


class _FakePage:
    def __init__(self, ctx, url="about:blank"):
        self.context, self.url, self.closed, self.front = ctx, url, False, False

    def is_closed(self):
        return self.closed

    def wait_for_load_state(self, *a, **k):
        pass

    def title(self):
        return self.url

    def goto(self, url, **k):
        self.url = url

    def bring_to_front(self):
        self.front = True


class _FakeContext:
    def __init__(self):
        self.pages = []

    def new_page(self):
        p = _FakePage(self)
        self.pages.append(p)
        return p


def test_browser_tabs(tmp_path):
    from customer_agent_lab.tools.browser import PlaywrightBrowser

    b = PlaywrightBrowser(["console.aws.amazon.com"])
    ctx = _FakeContext()
    b._context, b._page = ctx, ctx.new_page()
    b._page.url = "https://console.aws.amazon.com/a"
    try:
        assert "tabs" not in b.switch_tab(0)  # one tab: no tab list
        state = b.new_tab("https://console.aws.amazon.com/b")
        assert state["url"].endswith("/b") and state["note"] == "opened tab 1"
        assert [t["active"] for t in state["tabs"]] == [False, True]
        state = b.switch_tab(0)
        assert state["url"].endswith("/a") and ctx.pages[0].front
        assert "no tab 5" in b.switch_tab(5)["error"]
        assert "not allowed" in b.new_tab("https://example.com/")["error"]
    finally:
        b._executor.shutdown()


def test_setup_minutes_follows_the_longest_dependency_chain(tmp_path):
    (tmp_path / "c.json").write_text(
        json.dumps([{"ParameterKey": "V", "ParameterValue": "{fixture:b.VpcId}"}])
    )
    spec = {"type": "cloudformation", "template_url": "https://e/t", "timeout_minutes": 40}
    product = {
        "fixtures": {
            "a": {**spec, "timeout_minutes": 70},
            "b": spec,
            "c": {**spec, "parameters_file": "c.json"},
        }
    }
    assert fixtures.setup_minutes(product, {"fixtures": ["a", "b", "c"]}, tmp_path) == 80
    assert fixtures.setup_minutes(product, {}, tmp_path) == 0


def test_fixture_failure_reports_the_root_rollback_reason(tmp_path):
    events = {
        "arn:root": [
            {
                "ResourceStatus": "ROLLBACK_IN_PROGRESS",
                "LogicalResourceId": "cal-rig-abc123",
                "ResourceStatusReason": "not authorized to perform: CreateChangeSet",
                "ResourceType": "AWS::CloudFormation::Stack",
                "PhysicalResourceId": "arn:root",
            }
        ]
    }
    with pytest.raises(fixtures.FixtureError, match="CreateChangeSet"):
        fixtures.prepare(
            FakeSession(FakeCfn(["ROLLBACK_COMPLETE"], events)),
            _product(tmp_path),
            {"fixtures": ["rig"]},
            tmp_path,
            RUN,
            "us-west-2",
            sleep=lambda s: None,
        )


def test_platform_deployment_names():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra" / "platform"))
    pytest.importorskip("aws_cdk")
    from stack import deployment_names

    default = deployment_names("")
    assert default["stack"] == "CustomerAgentLabPlatform"
    assert default["customer_runtime"] == "cal_customer_agent"
    assert default["targets"] == "targets.json"
    perf = deployment_names("perf")
    assert perf["stack"] == "CustomerAgentLabPlatform-perf"
    assert perf["customer_runtime"] == "cal_customer_agent_perf"
    assert perf["targets"] == "targets-perf.json"
    with pytest.raises(ValueError):
        deployment_names("Perf-1")


def test_run_tags_add_the_named_deployment(monkeypatch):
    from customer_agent_lab import config

    product = {"tags": {"product": "p"}}
    monkeypatch.delenv("CAL_DEPLOYMENT", raising=False)
    assert config.run_tags(product, "r") == {"product": "p", "run_id": "r"}
    monkeypatch.setenv("CAL_DEPLOYMENT", "perf")
    assert config.run_tags(product, "r") == {"product": "p", "run_id": "r", "deployment": "perf"}


def test_workspace_files_are_copied_and_recorded(tmp_path):
    from customer_agent_lab.workspace import WorkspaceError, copy_workspace

    kit = tmp_path / "kit"
    (kit / "sub").mkdir(parents=True)
    (kit / "loadgen.py").write_text("print('hi')")
    (kit / "sub" / "a.sh").write_text("echo a")
    (kit / ".hidden").write_text("no")
    store = EvidenceStore(tmp_path / "runs", "20261209T120000Z-abc123", Masker())
    written = {}
    paths = copy_workspace(kit, lambda p, d: written.__setitem__(p, d), store)
    assert paths == ["kit/loadgen.py", "kit/sub/a.sh"]
    assert written["kit/loadgen.py"] == b"print('hi')"
    assert store.items_as_dicts()[-1]["data"]["kind"] == "workspace"
    with pytest.raises(WorkspaceError):
        copy_workspace(tmp_path / "missing", lambda p, d: None, store)


def test_prompt_lists_workspace_files_and_reproduce_opening():
    product = {
        "name": "P",
        "tags": {"product": "p"},
        "target": {"regions": ["us-west-2"]},
        "budget": {"max_minutes_per_run": 10, "max_usd_per_run": 1},
    }
    charter = {"purpose": "reproduce", "persona": "x", "goal": "g", "exit_criteria": ["done"]}
    text = build_system_prompt(product, charter, "r", workspace_files=["kit/loadgen.py"])
    assert "reproducing a reported issue" in text and "- kit/loadgen.py" in text


def test_standing_approval_records_the_statement():
    from customer_agent_lab.tools.journal import StandingApproval

    ok, detail = StandingApproval("g7e up to 3 instances").request("launch", "needed")
    assert ok and "g7e up to 3 instances" in detail


def _example_settings():
    from customer_agent_lab import lab

    example = Path(__file__).resolve().parents[1] / "products" / "example"
    return lab.test_settings(lab.load(example / "first-time-setup"))


def test_budget_accepts_a_turn_cap():
    from customer_agent_lab import config

    settings = _example_settings()
    settings["budget"]["max_turns"] = 400
    config.validate("lab", settings)
    settings["budget"]["max_turns"] = 0
    with pytest.raises(config.ValidationError):
        config.validate("lab", settings)


def test_install_script_for_product_defined_tools():
    from customer_agent_lab.tools.sandbox_tools import resolve_tools

    zipped = {
        "name": "examplectl",
        "url": "https://downloads.example.com/x.zip",
        "sha256": "A" * 64,
        "archive_member": "dist/examplectl",
    }
    plain = {"name": "rawtool", "url": "https://downloads.example.com/rawtool", "sha256": "b" * 64}
    tarred = {
        **plain,
        "name": "tartool",
        "url": "https://x.example.com/t.tar.gz",
        "archive_member": "t/tartool",
    }
    script = install_script([zipped, plain, tarred])
    assert "a" * 64 in script  # normalized to lower case for sha256sum
    assert "zipfile" in script and "dist/examplectl" in script
    assert f'install -m 0755 "$tmp"/rawtool.download {TOOLS_DIR}/rawtool' in script
    assert "tar -xzf" in script and "t/tartool" in script
    assert script.count("sha256sum -c") == 3
    for bad, match in (
        ([{**plain, "name": "kubectl"}], "built in"),
        ([plain, plain], "twice"),
        (["nope"], "unknown"),
    ):
        with pytest.raises(ValueError, match=match):
            resolve_tools(bad)


def test_schema_accepts_product_defined_tools():
    product = _example_settings()
    product["target"]["cli_tools"] = [
        "kubectl",
        {"name": "examplectl", "url": "https://x.example.com/e", "sha256": "c" * 64},
    ]
    config.validate("lab", product)
    for bad in (
        {"name": "aws", "url": "https://x.example.com/e", "sha256": "c" * 64},
        {"name": "e", "url": "http://x.example.com/e", "sha256": "c" * 64},
        {"name": "e", "url": "https://x.example.com/e", "sha256": "short"},
        {
            "name": "e",
            "url": "https://x.example.com/e.zip",
            "sha256": "c" * 64,
            "archive_member": "../../etc/passwd",
        },
    ):
        product["target"]["cli_tools"] = [bad]
        with pytest.raises(config.ValidationError):
            config.validate("lab", product)


class TargetClosedError(Exception):
    """Stands in for playwright's TargetClosedError (matched by name)."""


class _FakeRemoteBrowser:
    def __init__(self, connected=True):
        self.connected, self.closed = connected, False

    def is_connected(self):
        return self.connected

    def close(self):
        self.closed = True


def _browser_with_session(connected=True):
    from customer_agent_lab.tools.browser import PlaywrightBrowser

    b = PlaywrightBrowser(["console.aws.amazon.com"])
    ctx = _FakeContext()
    b._context, b._page = ctx, ctx.new_page()
    b._page.url = "https://console.aws.amazon.com/a"
    b._browser = _FakeRemoteBrowser(connected)
    starts = []

    def ensure():  # a new session, as _ensure would start one
        if b._page is None:
            starts.append(1)
            new = _FakeContext()
            b._context, b._page, b._browser = new, new.new_page(), _FakeRemoteBrowser()
            b._page.url = "about:blank"
        return b._page

    b._ensure = ensure
    return b, starts


def test_a_lost_browser_session_is_replaced_on_the_next_call():
    """A dropped CDP connection is not reused for the rest of the run (#64)."""
    b, starts = _browser_with_session(connected=False)
    old = b._browser
    try:
        state = b.switch_tab(0)
        assert old.closed and starts == [1]  # discarded before the action, new session
        assert state["url"] == "about:blank" and "error" not in state
    finally:
        b._executor.shutdown()


def test_target_closed_during_an_action_resets_the_session():
    from customer_agent_lab.tools.browser import SESSION_LOST

    b, starts = _browser_with_session()

    def boom(page):
        raise TargetClosedError("Target page, context or browser has been closed")

    try:
        state = b._guarded(boom)
        assert state["error"].startswith("TargetClosedError") and SESSION_LOST in state["error"]
        assert b._page is None and not starts  # the next call starts a new session
        assert b.switch_tab(0)["url"] == "about:blank" and starts == [1]
    finally:
        b._executor.shutdown()


def test_other_errors_keep_the_session():
    b, starts = _browser_with_session()

    def fail(page):
        raise ValueError("element not found")

    try:
        state = b._guarded(fail)
        assert "element not found" in state["error"] and b._page is not None and not starts
    finally:
        b._executor.shutdown()
