"""Identity Center sign-in (ADR 0030): TOTP, form steps, and nothing secret in evidence."""

import base64
import json

import pytest

from customer_agent_lab.evidence import EvidenceStore, Masker
from customer_agent_lab.tools import idc_signin
from customer_agent_lab.tools.idc_signin import IdcUser, classify, totp

# RFC 6238 test secret (ASCII "12345678901234567890"), base32-encoded.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()
PASSWORD = "Correct-Horse-Battery-9"


@pytest.mark.parametrize(
    ("at", "code"),
    [(59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924")],
)
def test_totp_matches_rfc_6238(at, code):
    assert totp(RFC_SECRET, at, digits=8) == code


def test_totp_accepts_app_formatting():
    spaced = " ".join(RFC_SECRET[i : i + 4] for i in range(0, len(RFC_SECRET), 4)).lower()
    assert totp(spaced, 59) == totp(RFC_SECRET, 59) == "287082"


def test_user_from_secret_checks_the_shape():
    s = json.dumps({"username": "u", "password": "p", "totp_secret": RFC_SECRET})
    assert IdcUser.from_secret(s).username == "u"
    with pytest.raises(ValueError, match="username, password"):
        IdcUser.from_secret('{"username": "u"}')
    with pytest.raises(ValueError, match="base32"):
        IdcUser.from_secret(json.dumps({"username": "u", "password": "p", "totp_secret": "1!"}))


def inp(index, type="text", **kw):
    return {"index": index, "type": type, "name": "", "id": "", "label": "", **kw}


def test_classify_pages():
    assert classify([inp(0, label="Username")], "Sign in") == [("username", 0)]
    assert classify([inp(0, type="password")], "") == [("password", 0)]
    both = [inp(0, name="username"), inp(1, type="password")]
    assert classify(both, "") == [("username", 0), ("password", 1)]
    assert classify([inp(0, name="username", filled=True), inp(1, type="password")], "") == [
        ("password", 1)
    ]
    assert classify([inp(0, autocomplete="one-time-code")], "") == [("mfa", 0)]
    assert classify([inp(0)], "Enter the MFA code from your authenticator app") == [("mfa", 0)]
    assert classify([], "Choose a new password") == []


class FakeBrowser:
    """An Identity Center sign-in: username page, password page, MFA page, product."""

    def __init__(self, pages):
        self.pages = pages
        self.at = 0
        self.filled: list[tuple[int, str, bool]] = []

    def goto(self, url):
        return {"url": self.pages[0]["url"], "title": "Sign in"}

    def form_inputs(self):
        page = self.pages[min(self.at, len(self.pages) - 1)]
        return {"url": page["url"], "title": page.get("title", ""), **page}

    def fill_input(self, index, text, submit):
        self.filled.append((index, text, submit))
        if submit:
            self.at += 1
        return {"url": "x"}

    def screenshot(self):
        return b"png"


SIGN_IN = [
    {
        "url": "https://us-west-2.signin.aws/platform/login",
        "inputs": [inp(0, label="Username")],
        "text": "Sign in",
    },
    {
        "url": "https://us-west-2.signin.aws/platform/login",
        "inputs": [inp(0, type="password")],
        "text": "Password",
    },
    {
        "url": "https://us-west-2.signin.aws/platform/login",
        "inputs": [inp(0)],
        "text": "Enter the MFA code from your authenticator app",
    },
    {
        "url": "https://example.grafana.example.com/",
        "title": "Home",
        "inputs": [inp(0)],
        "text": "Search dashboards",
    },
]


@pytest.fixture
def store(tmp_path):
    return EvidenceStore(tmp_path, "r1", Masker())


def make(browser, store, at=1000.0):
    user = IdcUser("test-user", PASSWORD, RFC_SECRET)
    return idc_signin.make_idc_signin_tool(
        browser, store, user, clock=lambda: at, sleep=lambda s: None
    )


def test_signs_in_and_keeps_secrets_out_of_everything(store, tmp_path):
    browser = FakeBrowser(SIGN_IN)
    out = make(browser, store)(start_url="https://example.grafana.example.com/", purpose="p")
    assert out["status"] == "signed_in" and out["steps"] == ["username", "password", "mfa"]
    assert [f[1] for f in browser.filled] == ["test-user", PASSWORD, totp(RFC_SECRET, 1000.0)]
    # The product's own search box was not typed into.
    assert len(browser.filled) == 3
    blob = json.dumps(out) + "".join(p.read_text() for p in tmp_path.rglob("*.json"))
    assert PASSWORD not in blob and RFC_SECRET not in blob
    assert totp(RFC_SECRET, 1000.0) not in blob
    # Registered with the masker for everything else the run records.
    assert store.masker.mask(f"x {PASSWORD} y") == "x <idc-password> y"


def test_waits_for_a_fresh_code_near_the_end_of_a_period(store):
    slept = []
    user = IdcUser("u", PASSWORD, RFC_SECRET)
    now = [58.0]
    tool = idc_signin.make_idc_signin_tool(
        FakeBrowser(SIGN_IN),
        store,
        user,
        clock=lambda: now[0],
        sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)),
    )
    tool(start_url="https://example.grafana.example.com/", purpose="p")
    assert slept and slept[0] == pytest.approx(2.5)


def test_a_rejected_password_stops_without_looping(store):
    pages = [SIGN_IN[1]]  # the password page comes back every time
    out = make(FakeBrowser(pages), store)(start_url="https://x.signin.aws/", purpose="p")
    assert out["status"] == "failed" and "repeated" in out["reason"]


def test_a_page_it_cannot_fill_needs_attention(store):
    pages = [{"url": "https://x.signin.aws/", "inputs": [], "text": "Register an MFA device"}]
    out = make(FakeBrowser(pages), store)(start_url="https://x.signin.aws/", purpose="p")
    assert out["status"] == "needs_attention" and "MFA device" in out["reason"]


def test_load_user_reads_secrets_manager():
    class Client:
        def get_secret_value(self, SecretId):
            assert SecretId == "cal/idc-user"
            return {
                "SecretString": json.dumps(
                    {"username": "u", "password": "p", "totp_secret": RFC_SECRET}
                )
            }

    class Session:
        def client(self, name, region_name):
            assert (name, region_name) == ("secretsmanager", "us-west-2")
            return Client()

    assert idc_signin.load_user(Session(), "cal/idc-user", "us-west-2").password == "p"
