import json
import re

from fakes import FAKE_SECRET_ACCESS_KEY, FAKE_SESSION_TOKEN, FAKE_TEMP_ACCESS_KEY_ID

from customer_agent_lab.evidence import EvidenceStore, Masker, new_run_id

RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")


def test_run_id_format_and_uniqueness():
    ids = {new_run_id() for _ in range(20)}
    assert len(ids) == 20
    assert all(RUN_ID_RE.match(i) for i in ids)


def test_masker_known_values_roundtrip():
    m = Masker({"123456789012": "<account-id>"})
    masked = m.mask("arn:aws:iam::123456789012:role/x")
    assert masked == "arn:aws:iam::<account-id>:role/x"
    assert m.unmask(masked) == "arn:aws:iam::123456789012:role/x"


def test_masker_redacts_credentials():
    m = Masker()
    text = json.dumps(
        {
            "AccessKeyId": FAKE_TEMP_ACCESS_KEY_ID,
            "SecretAccessKey": FAKE_SECRET_ACCESS_KEY,
            "SessionToken": FAKE_SESSION_TOKEN,
        }
    )
    out = m.mask(text)
    for value in (FAKE_TEMP_ACCESS_KEY_ID, FAKE_SECRET_ACCESS_KEY, FAKE_SESSION_TOKEN):
        assert value not in out
    assert '"SecretAccessKey": "<redacted>"' in out


def test_store_records_masked_files_and_journal(tmp_path):
    store = EvidenceStore(tmp_path, "r1", Masker({"123456789012": "<account-id>"}))
    a = store.record("command", "ran for 123456789012", json_data={"out": "123456789012"})
    b = store.record("screenshot", "shot", binary=b"\x89PNG", suffix=".png")
    c = store.record("note", "plain note", data={"kind": "observation"})
    assert (a.seq, b.seq, c.seq) == (1, 2, 3)
    assert a.path == "evidence/0001-command.json"
    assert "123456789012" not in (tmp_path / "r1" / a.path).read_text()
    assert a.summary == "ran for <account-id>"
    assert (tmp_path / "r1" / b.path).read_bytes() == b"\x89PNG"
    assert c.path is None
    lines = (tmp_path / "r1" / "journal.jsonl").read_text().splitlines()
    assert [json.loads(line)["seq"] for line in lines] == [1, 2, 3]
    assert (tmp_path / "r1" / "workspace").is_dir()


def test_store_rejects_unknown_kind(tmp_path):
    import pytest

    store = EvidenceStore(tmp_path, "r1")
    with pytest.raises(ValueError):
        store.record("thoughts", "x")


def test_masker_masks_console_account_id_format():
    m = Masker()
    m.add_account("123456789012")
    out = m.mask("Account ID: 1234-5678-9012 / arn:aws:iam::123456789012:role/r")
    assert "1234-5678-9012" not in out and "123456789012" not in out
    assert "<account-id-dashed>" in out and "<account-id>" in out


FAKE_SIG = "0123456789abcdef" * 4
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl-_x"


def test_masker_redacts_sigv4_presigned_url():
    m = Masker()
    url = (
        "https://example-bucket.s3.us-east-1.amazonaws.com/data/file.csv"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        f"&X-Amz-Credential={FAKE_TEMP_ACCESS_KEY_ID}%2F20261218%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20261218T000000Z&X-Amz-Expires=3600"
        f"&X-Amz-SignedHeaders=host&X-Amz-Security-Token={FAKE_SESSION_TOKEN}"
        f"&X-Amz-Signature={FAKE_SIG}"
    )
    out = m.mask(url)
    for value in (FAKE_SIG, FAKE_SESSION_TOKEN, FAKE_TEMP_ACCESS_KEY_ID):
        assert value not in out
    assert "X-Amz-Signature=<redacted>" in out
    assert "X-Amz-Security-Token=<redacted>" in out
    # The rest of the URL stays readable.
    assert out.startswith("https://example-bucket.s3.us-east-1.amazonaws.com/data/file.csv?")
    assert "X-Amz-Expires=3600" in out and "X-Amz-SignedHeaders=host" in out


def test_masker_redacts_sigv2_presigned_url():
    out = Masker().mask(f"https://b.s3.amazonaws.com/k?Expires=1&Signature={FAKE_SIG}%3D")
    assert FAKE_SIG not in out
    assert out == "https://b.s3.amazonaws.com/k?Expires=1&Signature=<redacted>"


def test_masker_redacts_sagemaker_presigned_urls():
    m = Masker()
    urls = {
        "studio": f"https://d-example.studio.us-east-1.sagemaker.aws/auth?token={FAKE_JWT}",
        "notebook": f"https://nb.notebook.us-east-1.sagemaker.aws?authToken={FAKE_JWT}&view=lab",
        "mlflow": f"https://t-example.us-east-1.experiments.sagemaker.aws/auth?authToken={FAKE_JWT}",
    }
    for name, url in urls.items():
        out = m.mask(url)
        assert FAKE_JWT not in out, name
        assert "=<redacted>" in out, name
    assert m.mask(urls["notebook"]).endswith("?authToken=<redacted>&view=lab")


def test_masker_redacts_presigned_url_in_json_output():
    m = Masker()
    url = f"https://d-example.studio.us-east-1.sagemaker.aws/auth?token={FAKE_JWT}&x=1"
    # AWS CLI JSON output, and a JSON-in-JSON escaped form (\u0026 for &).
    plain = json.dumps({"AuthorizedUrl": url})
    escaped = json.dumps({"stdout": plain.replace("&", "\\u0026")})
    for text in (plain, escaped):
        out = m.mask(text)
        assert FAKE_JWT not in out
        assert "token=<redacted>" in out
    assert json.loads(m.mask(plain))["AuthorizedUrl"].endswith("token=<redacted>&x=1")
    assert "\\\\u0026x=1" in m.mask(escaped)


def test_masker_redacts_url_encoded_inner_url():
    inner = f"https://b.s3.amazonaws.com/k%3FX-Amz-Signature%3D{FAKE_SIG}%26X-Amz-Expires%3D60"
    out = Masker().mask(f"https://example.com/redirect?next={inner}")
    assert FAKE_SIG not in out
    assert "X-Amz-Signature%3D<redacted>%26X-Amz-Expires%3D60" in out


def test_masker_keeps_unrelated_tokens_and_is_idempotent():
    m = Masker()
    text = '{"NextToken": "abc", "tokens=": 1} See ?token=<your-token> in the guide.'
    assert m.mask(text) == text
    once = m.mask(f"?SigninToken={FAKE_SIG}&token={FAKE_JWT}")
    assert once == "?SigninToken=<redacted>&token=<redacted>"
    assert m.mask(once) == once
