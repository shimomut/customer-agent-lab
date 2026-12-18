"""Interactive shells (ADR 0028). Local shells run for real; AgentCore is faked."""

import json
import shutil
import time

import pytest
from fakes import FAKE_SECRET_ACCESS_KEY

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools import shells
from customer_agent_lab.tools.agentcore_backends import task_of
from customer_agent_lab.tools.api_exec import CommandResult, LocalSubprocessRunner

pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")


@pytest.fixture
def local(tmp_path):
    store = EvidenceStore(tmp_path, "r1", Masker({"111122223333": "<account-id>"}))
    runner = LocalSubprocessRunner(
        store.workspace_dir,
        lambda: {"SECRET_FOR_TEST": f"aws_secret_access_key={FAKE_SECRET_ACCESS_KEY}"},
        "us-west-2",
    )
    tools, close_all = shells.make_shell_tools(runner, store, "local")
    yield store, {t.tool_name: t for t in tools}
    close_all()


def test_a_shell_keeps_its_state_between_calls(local):
    store, t = local
    opened = t["open_shell"](command="bash --norc --noprofile -i", purpose="work")
    assert opened["status"] == "open" and opened["shell_id"] == "s1"
    sid = opened["shell_id"]
    t["shell_send"](shell_id=sid, input="cd /tmp && X=42", wait_for=r"\$ $")
    out = t["shell_send"](shell_id=sid, input='echo "x=$X in $(pwd)"', wait_for=r"x=\d+ in")
    assert out["matched"] and "x=42 in" in out["output"]
    # Placeholders typed by the agent are filled in; output is masked again.
    out = t["shell_send"](
        shell_id=sid, input="echo 111122223333 $SECRET_FOR_TEST", wait_for="redacted|aws_secret"
    )
    assert "111122223333" not in out["output"] and FAKE_SECRET_ACCESS_KEY not in out["output"]
    out = t["shell_send"](shell_id=sid, input="exit 7", wait_for="")
    for _ in range(20):
        if out.get("exited"):
            break
        time.sleep(0.2)
        out = t["shell_send"](shell_id=sid, input="")
    assert out["exited"] and out["exit_code"] == 7
    evidence = (store.run_dir / "journal.jsonl").read_text()
    assert FAKE_SECRET_ACCESS_KEY not in evidence
    assert '"action": "send"' in evidence


def test_wait_for_does_not_match_the_echoed_input(local):
    _, t = local
    sid = t["open_shell"](command="bash --norc --noprofile -i", purpose="p")["shell_id"]
    out = t["shell_send"](
        shell_id=sid, input="sleep 1; echo READY", wait_for="READY", timeout_seconds=10
    )
    assert out["matched"] and out["output"].rstrip().splitlines()[-2].strip() == "READY"


def test_ctrl_c_and_close(local):
    _, t = local
    sid = t["open_shell"](command="bash --norc --noprofile -i", purpose="p")["shell_id"]
    t["shell_send"](shell_id=sid, input="sleep 60", wait_for="", timeout_seconds=2)
    out = t["shell_send"](shell_id=sid, input="", key="ctrl-c", wait_for=r"\$ $", timeout_seconds=5)
    assert out["matched"]
    closed = t["close_shell"](shell_id=sid)
    assert closed["status"] == "closed"
    assert t["shell_send"](shell_id=sid, input="echo hi")["status"] == "exited"


def test_programs_and_limits(local, monkeypatch):
    _, t = local
    assert t["open_shell"](command="python3", purpose="p")["status"] == "rejected"
    assert t["open_shell"](command="aws sts get-session-token", purpose="p")["status"] == "rejected"
    assert (
        t["open_shell"](command="aws --profile x ssm start-session", purpose="p")["status"]
        == "rejected"
    )
    assert t["shell_send"](shell_id="nope", input="x")["status"] == "rejected"
    monkeypatch.setattr(shells, "MAX_SHELLS", 1)
    t["open_shell"](command="bash --norc --noprofile -i", purpose="p")
    assert "at most 1" in t["open_shell"](command="bash", purpose="p")["reason"]


def test_check_program():
    assert shells.check_program("aws ssm start-session --target i-1") == [
        "aws",
        "ssm",
        "start-session",
        "--target",
        "i-1",
    ]
    assert shells.check_program("kubectl exec -it p -- bash", ["kubectl"])[0] == "kubectl"
    with pytest.raises(shells.ShellRejected):
        shells.check_program("kubectl exec --token t p", ["kubectl"])
    with pytest.raises(shells.ShellRejected):
        shells.check_program("kubectl get pods")  # not one of the product's tools


class FakeCodeInterpreter:
    """A runner with start_background/stop_background, as CodeInterpreterRunner has."""

    max_call_seconds = 300

    def __init__(self):
        self.written, self.started, self.stopped, self.calls = {}, [], [], []

    def write_file(self, path, data):
        self.written[path] = data

    def start_background(self, argv, max_seconds):
        self.started.append(argv)
        return "task-1"

    def stop_background(self, handle):
        self.stopped.append(handle)

    def run(self, argv, timeout_seconds):
        self.calls.append((argv, timeout_seconds))
        if argv[3] == "close":
            return CommandResult(argv, 0, '{"closed": true}', "", 0.1)
        out = {
            "output": "sh-5.2$ ",
            "offset": 8,
            "matched": False,
            "exited": False,
            "exit_code": None,
            "more": False,
        }
        return CommandResult(argv, 0, json.dumps(out), "", 0.1)


def test_agentcore_shells_use_the_sandbox_helper(tmp_path):
    store = EvidenceStore(tmp_path, "r1", Masker())
    runner = FakeCodeInterpreter()
    tools, close_all = shells.make_shell_tools(runner, store, "agentcore")
    t = {x.tool_name: x for x in tools}
    out = t["open_shell"](
        command="aws ssm start-session --target i-1 --document-name AWS-StartPortForwardingSession",
        purpose="p",
    )
    assert out["status"] == "open" and "AgentCore Browser cannot reach" in out["note"]
    assert shells.HELPER_FILE in runner.written
    assert runner.started[0][:4] == ["python3", "-I", shells.HELPER_FILE, "host"]
    out = t["shell_send"](shell_id="s1", input="ls", timeout_seconds=1000)
    # One call stays below the Code Interpreter client's read timeout.
    assert runner.calls[-1][1] <= runner.max_call_seconds and "waited at most" in out["note"]
    close_all()
    assert runner.stopped == ["task-1"]


def test_task_id_from_the_response():
    response = {
        "stream": [{"result": {"structuredContent": {"taskId": "t-9", "taskStatus": "submitted"}}}]
    }
    assert task_of(response) == "t-9"
    assert task_of({"stream": []}) is None
