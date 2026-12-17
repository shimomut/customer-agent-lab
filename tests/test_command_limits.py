"""run_cli and run_script below the backend's limit for one call (#58, ADR 0022)."""

import json

import boto3
import pytest
from test_agentcore import FakeCI

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools.agentcore_backends import (
    SDK_READ_TIMEOUT_SECONDS,
    CodeInterpreterRunner,
    single_attempt_client,
)
from customer_agent_lab.tools.api_exec import (
    BACKEND_MARGIN_SECONDS,
    CommandResult,
    command_limit,
    make_api_tool,
)
from customer_agent_lab.tools.scripts import make_script_tool

CAP = 300 - BACKEND_MARGIN_SECONDS


class FakeRunner:
    """A command runner; ``max_call_seconds`` set like the AgentCore backend's."""

    def __init__(self, result=None, error=None, max_call_seconds=None):
        self.result, self.error = result, error
        self.timeouts, self.files = [], {}
        if max_call_seconds is not None:
            self.max_call_seconds = max_call_seconds

    def write_file(self, path, data):
        self.files[path] = data

    def run(self, argv, timeout_seconds):
        self.timeouts.append(timeout_seconds)
        if self.error:
            raise self.error
        return self.result or CommandResult(argv, 0, "ok", "", 1.0)


def _saved(store, result):
    return json.loads((store.run_dir / result["evidence"]).read_text())


def test_command_limit():
    assert command_limit(FakeRunner()) is None
    assert command_limit(FakeRunner(max_call_seconds=300.0)) == CAP
    assert command_limit(FakeRunner(max_call_seconds=10)) == 1


def test_run_cli_is_capped_on_agentcore_only(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    runner = FakeRunner(max_call_seconds=300.0)
    t = make_api_tool(runner, store)
    t(command="aws s3 ls", purpose="x")
    assert runner.timeouts == [CAP]
    doc = t.tool_spec["description"]
    assert f"stopped after {CAP} seconds" in doc and "several calls" in doc

    local = FakeRunner()
    t = make_api_tool(local, store)
    t(command="aws s3 ls", purpose="x")
    assert local.timeouts == [300]
    doc = t.tool_spec["description"]
    assert "stopped after 300 seconds" in doc and "several calls" not in doc


def test_run_cli_records_a_failed_backend_call(tmp_path):
    store = EvidenceStore(tmp_path, "r1", Masker({"123456789012": "<account-id>"}))
    error = TimeoutError("Read timeout on endpoint for account 123456789012")
    runner = FakeRunner(error=error, max_call_seconds=300.0)
    result = make_api_tool(runner, store)(command="aws s3 ls", purpose="list")
    assert result["status"] == "error" and "not retried" in result["reason"]
    assert "123456789012" not in result["reason"]
    saved = _saved(store, result)
    assert saved["error"] == result["reason"] and saved["timeout_seconds"] == CAP
    assert store.items[-1].data["error"]


def test_run_script_is_clamped_and_says_so(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    runner = FakeRunner(max_call_seconds=300.0)
    t = make_script_tool(runner, store)
    out = t(language="bash", code="sleep 1", purpose="poll", timeout_minutes=20)
    assert runner.timeouts == [CAP]
    assert out["status"] == "completed" and f"clamped to {CAP} seconds" in out["note"]
    saved = _saved(store, out)
    assert saved["timeout_seconds"] == CAP and saved["note"] == out["note"]

    out = t(language="bash", code="sleep 1", purpose="poll", timeout_minutes=2)
    assert runner.timeouts[-1] == 120 and "note" not in out


def test_run_script_default_and_doc_follow_the_limit(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    runner = FakeRunner(max_call_seconds=300.0)
    t = make_script_tool(runner, store)
    t(language="bash", code="true", purpose="x")
    assert runner.timeouts == [CAP // 60 * 60]  # the default is not clamped
    doc = t.tool_spec["description"]
    assert f"at most {CAP} seconds" in doc and "several calls" in doc
    assert t.tool_spec["inputSchema"]["json"]["properties"]["timeout_minutes"]["default"] == 4

    local = make_script_tool(FakeRunner(), store)
    assert "several calls" not in local.tool_spec["description"]
    schema = local.tool_spec["inputSchema"]["json"]["properties"]["timeout_minutes"]
    assert schema["default"] == 10


def test_run_script_records_timeout_with_partial_output(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    partial = CommandResult([], 124, "poll 1\npoll 2\n", "", float(CAP), timed_out=True)
    runner = FakeRunner(result=partial, max_call_seconds=300.0)
    out = make_script_tool(runner, store)(language="bash", code="x", purpose="poll")
    assert out["status"] == "timed_out" and "poll 2" in out["stdout"]
    assert _saved(store, out)["stdout"] == "poll 1\npoll 2\n"


def test_run_script_records_a_failed_backend_call(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    runner = FakeRunner(error=OSError("connection reset"), max_call_seconds=300.0)
    t = make_script_tool(runner, store)
    out = t(language="python", code="print(1)", purpose="poll", timeout_minutes=30)
    assert out["status"] == "error" and "connection reset" in out["reason"]
    assert "clamped" in out["note"]
    saved = _saved(store, out)
    assert saved["code"] == "print(1)" and saved["error"] == out["reason"]


@pytest.fixture
def offline_aws(monkeypatch, tmp_path):
    """boto3 without the operator's config: creating clients makes no AWS calls."""
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    for name in ("AWS_PROFILE", "AWS_MAX_ATTEMPTS", "AWS_RETRY_MODE"):
        monkeypatch.delenv(name, raising=False)


def test_single_attempt_client_keeps_region_endpoint_and_user_agent(offline_aws):
    from botocore.config import Config

    session = boto3.Session()
    sdk = session.client(
        "bedrock-agentcore",
        region_name="us-west-2",
        endpoint_url="https://example.invalid",
        config=Config(read_timeout=300, user_agent_extra="sdk-agent/1.0"),
    )
    client = single_attempt_client(sdk, session)
    assert client.meta.region_name == "us-west-2"
    assert client.meta.endpoint_url == "https://example.invalid"
    assert client.meta.config.user_agent_extra == "sdk-agent/1.0"
    assert client.meta.config.read_timeout == SDK_READ_TIMEOUT_SECONDS
    assert client.meta.config.retries["total_max_attempts"] == 1


def test_runner_keeps_the_sdk_client_for_the_session(offline_aws):
    runner = CodeInterpreterRunner("ci-1", "us-west-2", "us-west-2")
    sdk = runner.client.data_plane_client
    assert sdk.meta.config.retries.get("total_max_attempts") != 1  # SDK's retries kept
    command = runner.command_client
    assert command is not sdk and command.meta.config.retries["total_max_attempts"] == 1
    assert command.meta.region_name == "us-west-2"
    assert command.meta.endpoint_url == sdk.meta.endpoint_url
    assert runner.max_call_seconds == SDK_READ_TIMEOUT_SECONDS


class SessionCI(FakeCI):
    """The SDK client after start(): it knows its interpreter and session."""

    identifier, session_id = "ci-1", "session-1"


class FakeCommandClient:
    def __init__(self):
        self.calls = []

    def invoke_code_interpreter(self, **kw):
        self.calls.append(kw)
        content = {"stdout": "done", "stderr": "", "exitCode": 0}
        return {"stream": [{"result": {"structuredContent": content}}]}


def test_only_the_agents_commands_use_the_single_attempt_client():
    sdk, command = SessionCI(), FakeCommandClient()
    runner = CodeInterpreterRunner(
        "ci-1", "us-west-2", "eu-west-1", client=sdk, command_client=command, cli_tools=["kubectl"]
    )
    result = runner.run(["aws", "s3", "ls"], 60)
    runner.write_file("a.txt", b"a")
    runner.close()
    assert result.exit_code == 0 and result.stdout == "done"
    assert len(command.calls) == 1
    call = command.calls[0]
    assert call["codeInterpreterIdentifier"] == "ci-1" and call["sessionId"] == "session-1"
    assert (
        call["name"] == "executeCommand" and "AWS_REGION=eu-west-1" in call["arguments"]["command"]
    )
    # session start/stop, the tool install, and writeFiles stay on the SDK client
    assert sdk.started == 1 and sdk.stopped == 1
    assert [m for m, _ in sdk.calls] == ["executeCommand", "writeFiles"]


def test_a_read_timeout_is_not_sent_again(tmp_path):
    from botocore.exceptions import ReadTimeoutError

    class TimingOut(FakeCommandClient):
        def invoke_code_interpreter(self, **kw):
            self.calls.append(kw)
            raise ReadTimeoutError(endpoint_url="https://example.invalid")

    command = TimingOut()
    runner = CodeInterpreterRunner(
        "ci-1", "us-west-2", "us-west-2", client=SessionCI(), command_client=command
    )
    store = EvidenceStore(tmp_path, "r1")
    out = make_script_tool(runner, store)(language="bash", code="sleep 400", purpose="poll")
    assert len(command.calls) == 1
    assert out["status"] == "error" and "ReadTimeoutError" in out["reason"]
    assert _saved(store, out)["error"] == out["reason"]


def test_command_client_is_rebuilt_after_a_long_idle_gap(monkeypatch):
    """A pooled connection dropped by a NAT gateway while idle is not reused (#62)."""
    from customer_agent_lab.tools import agentcore_backends

    clock = [1000.0]
    monkeypatch.setattr(agentcore_backends.time, "monotonic", lambda: clock[0])
    built = []

    def factory():
        built.append(FakeCommandClient())
        return built[-1]

    first = FakeCommandClient()
    runner = CodeInterpreterRunner(
        "ci-1",
        "us-west-2",
        "us-west-2",
        client=SessionCI(),
        command_client=first,
        command_client_factory=factory,
    )
    runner.run(["aws", "s3", "ls"], 60)
    clock[0] += agentcore_backends.IDLE_RECONNECT_SECONDS - 1
    runner.run(["aws", "s3", "ls"], 60)
    assert len(first.calls) == 2 and not built  # short gaps reuse the client
    clock[0] += agentcore_backends.IDLE_RECONNECT_SECONDS + 1
    runner.run(["aws", "s3", "ls"], 60)
    assert len(built) == 1 and len(built[0].calls) == 1 and len(first.calls) == 2


def test_runner_builds_a_command_client_factory(offline_aws):
    runner = CodeInterpreterRunner("ci-1", "us-west-2", "us-west-2")
    rebuilt = runner.command_client_factory()
    assert rebuilt is not runner.command_client
    assert rebuilt.meta.config.retries["total_max_attempts"] == 1
