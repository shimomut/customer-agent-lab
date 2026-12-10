"""Console sign-in (D11): the login URL never reaches the model or the evidence."""

import io
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.lambdas import signin_url
from customer_agent_lab.tools import console

RUN = "20261209T120000Z-abc123"
TOKEN = "SIGNIN" + "TOKEN-FAKE-VALUE"  # assembled so scanners do not flag it


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_opener(seen):
    def opener(req, timeout):
        seen.append(req)
        return FakeResp(json.dumps({"SigninToken": TOKEN}).encode())

    return opener


def test_validate():
    assert signin_url.validate(RUN, None)[1] == "https://console.aws.amazon.com/"
    ok = "https://us-west-2.console.aws.amazon.com/s3/home?region=us-west-2"
    assert signin_url.validate(RUN, ok) == (RUN, ok)
    for bad_run, bad_dest in [
        ("x", ok),
        (RUN, "https://evil.example.com/"),
        (RUN, "http://console.aws.amazon.com/"),
        (RUN, "https://console.aws.amazon.com.evil.example/"),
    ]:
        with pytest.raises(ValueError):
            signin_url.validate(bad_run, bad_dest)


def test_build_posts_credentials_without_session_duration():
    seen = []
    sts = SimpleNamespace(
        assume_role=lambda **kw: (
            seen.append(kw)
            or {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T"}}
        )
    )
    out = signin_url.build(
        sts, "arn:aws:iam::1:role/r", RUN, "https://console.aws.amazon.com/", fake_opener(seen)
    )
    assert seen[0]["RoleSessionName"] == f"cal-{RUN}"
    req = seen[1]
    assert req.get_method() == "POST" and req.full_url == signin_url.FEDERATION_URL
    body = parse_qs(req.data.decode())
    assert "SessionDuration" not in body and json.loads(body["Session"][0])["sessionToken"] == "T"
    q = parse_qs(urlparse(out["login_url"]).query)
    assert q["SigninToken"] == [TOKEN] and q["Action"] == ["login"]


def test_handler_rejects_bad_input(monkeypatch):
    monkeypatch.setenv("CAL_CUSTOMER_ROLE_ARN", "arn:aws:iam::1:role/r")
    assert "error" in signin_url.handler({"run_id": "nope"}, None)


def test_masker_redacts_signin_tokens():
    url = signin_url.login_url(TOKEN, "https://console.aws.amazon.com/")
    masked = Masker().mask(f"error at {url}")
    assert TOKEN not in masked and "SigninToken=<redacted>" in masked


class FakeBrowser:
    def __init__(self, fail=False):
        self.visited, self.fail = [], fail

    def goto(self, url):
        self.visited.append(url)
        if self.fail:
            return {"error": f"net::ERR at {url}"}
        return {"url": "https://us-west-2.console.aws.amazon.com/console/home", "title": "Home"}

    def screenshot(self):
        return b"png"


class FakeProvider:
    def login_url(self, run_id, destination):
        return signin_url.login_url(TOKEN, destination)


@pytest.mark.parametrize("fail", [False, True])
def test_console_tool_never_leaks_the_url(tmp_path, fail):
    store = EvidenceStore(tmp_path, RUN, Masker())
    browser = FakeBrowser(fail)
    tool = console.make_console_tool(FakeProvider(), browser, store, RUN, "us-west-2")
    out = tool()
    assert TOKEN in browser.visited[0]
    assert out["status"] == ("error" if fail else "signed_in")
    assert TOKEN not in json.dumps(out)
    for f in store.run_dir.rglob("*"):
        if f.is_file():
            assert TOKEN.encode() not in f.read_bytes()


def test_lambda_provider_hides_payload_on_error():
    payload = json.dumps({"error": "invalid run_id"}).encode()
    client = SimpleNamespace(invoke=lambda **kw: {"Payload": io.BytesIO(payload)})
    p = console.LambdaSigninProvider("fn", "us-west-2", client=client)
    with pytest.raises(RuntimeError, match="invalid run_id"):
        p.login_url(RUN, "https://console.aws.amazon.com/")


def test_credentials_provider_needs_temporary_credentials():
    p = console.CredentialsSigninProvider(
        lambda: {"AWS_ACCESS_KEY_ID": "A", "AWS_SECRET_ACCESS_KEY": "S"}
    )
    with pytest.raises(RuntimeError, match="temporary"):
        p.login_url(RUN, "https://console.aws.amazon.com/")
