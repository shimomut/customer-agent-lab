"""open_presigned_url (ADR 0026): the URL reaches the browser only."""

import json

import pytest

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools import presigned
from customer_agent_lab.tools.api_exec import CommandResult, make_api_tool

TOKEN = "eyJhbGciOi" + "FAKE.TOKEN-VALUE_x"  # assembled so scanners do not flag it
STUDIO = f"https://d-example.studio.us-west-2.sagemaker.aws/auth?token={TOKEN}"
DOMAINS = ["sagemaker.aws"]
CMD = "aws sagemaker create-presigned-domain-url --domain-id d-example --user-profile-name u"


class FakeRunner:
    def __init__(self, stdout="", exit_code=0, stderr="", timed_out=False):
        self.result = CommandResult([], exit_code, stdout, stderr, 0.2, timed_out)
        self.calls = []

    def run(self, argv, timeout_seconds):
        self.calls.append(argv)
        return self.result


class FakeBrowser:
    def __init__(self, state=None):
        self.visited = []
        self.state = state

    def goto(self, url):
        self.visited.append(url)
        if self.state is not None:
            return self.state
        return {
            "url": "https://d-example.studio.us-west-2.sagemaker.aws/jupyterlab",
            "title": "Studio",
        }

    def screenshot(self):
        return b"png"


def _tool(tmp_path, runner, browser, specs=None, domains=DOMAINS):
    store = EvidenceStore(tmp_path, "r1", Masker())
    tool = presigned.make_presigned_url_tool(
        runner, browser, store, domains, presigned.presign_commands(specs)
    )
    return store, tool


def _everything(store):
    """All text the run recorded: the journal and every evidence file."""
    texts = [(store.run_dir / "journal.jsonl").read_text()]
    texts += [p.read_text(errors="ignore") for p in store.evidence_dir.iterdir()]
    return "\n".join(texts)


def test_opens_the_url_without_returning_or_recording_it(tmp_path):
    runner = FakeRunner(json.dumps({"AuthorizedUrl": STUDIO}))
    browser = FakeBrowser()
    store, tool = _tool(tmp_path, runner, browser)
    out = tool(command=CMD, purpose="open Studio")
    assert browser.visited == [STUDIO]
    assert runner.calls[0][-2:] == ["--output", "json"]
    assert out["status"] == "opened" and out["title"] == "Studio"
    assert TOKEN not in json.dumps(out)
    assert TOKEN not in _everything(store)
    assert "create-presigned-domain-url" in _everything(store)
    assert out["screenshot"].endswith(".png")


def test_scrubs_the_url_from_what_the_page_returns(tmp_path):
    runner = FakeRunner(json.dumps({"AuthorizedUrl": STUDIO}))
    browser = FakeBrowser({"url": STUDIO, "title": f"Loading {STUDIO}"})
    store, tool = _tool(tmp_path, runner, browser)
    out = tool(command=CMD, purpose="p")
    assert TOKEN not in json.dumps(out) and TOKEN not in _everything(store)
    assert out["url"] == presigned.URL_PLACEHOLDER


def test_browser_errors_do_not_leak_the_url(tmp_path):
    runner = FakeRunner(json.dumps({"AuthorizedUrl": STUDIO}))
    browser = FakeBrowser({"error": f"net::ERR_FAILED at {STUDIO}"})
    store, tool = _tool(tmp_path, runner, browser)
    out = tool(command=CMD, purpose="p")
    assert out["status"] == "error"
    assert TOKEN not in json.dumps(out) and TOKEN not in _everything(store)


def test_rejects_unknown_commands_before_running_them(tmp_path):
    runner = FakeRunner()
    _, tool = _tool(tmp_path, runner, FakeBrowser())
    out = tool(command="aws s3 presign s3://b/k", purpose="p")
    assert out["status"] == "rejected" and "target.presigned_url_commands" in out["reason"]
    assert runner.calls == []


def test_run_cli_policy_still_applies(tmp_path):
    runner = FakeRunner()
    _, tool = _tool(tmp_path, runner, FakeBrowser())
    out = tool(command=CMD + " --profile other", purpose="p")
    assert out["status"] == "rejected" and "--profile" in out["reason"]
    assert runner.calls == []


@pytest.mark.parametrize("option", ["--query AuthorizedUrl", "--output text", "--output=json"])
def test_rejects_output_options(tmp_path, option):
    runner = FakeRunner()
    _, tool = _tool(tmp_path, runner, FakeBrowser())
    out = tool(command=f"{CMD} {option}", purpose="p")
    assert out["status"] == "rejected" and runner.calls == []


def test_rejects_hosts_outside_allowed_domains(tmp_path):
    runner = FakeRunner(json.dumps({"AuthorizedUrl": STUDIO}))
    browser = FakeBrowser()
    store, tool = _tool(tmp_path, runner, browser, domains=["example.com"])
    out = tool(command=CMD, purpose="p")
    assert out["status"] == "rejected"
    assert "d-example.studio.us-west-2.sagemaker.aws" in out["reason"]
    assert browser.visited == []
    assert TOKEN not in _everything(store)


def test_command_failure_returns_masked_stderr(tmp_path):
    runner = FakeRunner(exit_code=254, stderr="An error occurred (ValidationException): no domain")
    browser = FakeBrowser()
    _, tool = _tool(tmp_path, runner, browser)
    out = tool(command=CMD, purpose="p")
    assert out["status"] == "error" and "ValidationException" in out["reason"]
    assert browser.visited == []


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        ("not json", "not JSON"),
        (json.dumps({"Other": 1}), "no AuthorizedUrl"),
        (json.dumps({"AuthorizedUrl": "http://x.sagemaker.aws/"}), "not an https"),
    ],
)
def test_bad_output(tmp_path, stdout, reason):
    _, tool = _tool(tmp_path, FakeRunner(stdout), FakeBrowser())
    out = tool(command=CMD, purpose="p")
    assert out["status"] == "error" and reason in out["reason"]


def test_product_commands_with_nested_fields(tmp_path):
    url = f"https://app.example.com/login?authToken={TOKEN}"
    runner = FakeRunner(json.dumps({"Session": {"Url": url}}))
    browser = FakeBrowser({"url": "https://app.example.com/home", "title": "App"})
    specs = [{"command": "aws example create-login-url", "url_field": "Session.Url"}]
    store, tool = _tool(tmp_path, runner, browser, specs, domains=["example.com"])
    out = tool(command="aws --region us-east-1 example create-login-url --app a", purpose="p")
    assert out["status"] == "opened" and browser.visited == [url]
    assert TOKEN not in _everything(store)


def test_match_skips_global_options():
    commands = presigned.presign_commands(None)
    argv = ["aws", "--region", "us-east-1", "sagemaker", "create-presigned-notebook-instance-url"]
    assert presigned.match(argv, commands).url_field == "AuthorizedUrl"
    assert presigned.match(["aws", "sagemaker", "list-domains"], commands) is None
    assert presigned.match(["aws", "sagemaker"], commands) is None


def test_run_cli_points_to_the_tool_when_a_url_was_redacted(tmp_path):
    store = EvidenceStore(tmp_path, "r1", Masker())
    run_cli = make_api_tool(FakeRunner(json.dumps({"AuthorizedUrl": STUDIO})), store)
    out = run_cli(command=CMD, purpose="p")
    assert TOKEN not in out["stdout"]
    assert "open_presigned_url" in out["hint"]
    plain = make_api_tool(FakeRunner('{"Domains": []}'), store)(command="aws s3 ls", purpose="p")
    assert "hint" not in plain


def test_docstring_lists_the_commands(tmp_path):
    specs = [{"command": "aws example create-login-url", "url_field": "Url"}]
    _, tool = _tool(tmp_path, FakeRunner(), FakeBrowser(), specs)
    doc = tool.tool_spec["description"]
    assert "aws example create-login-url" in doc and "create-presigned-domain-url" in doc
