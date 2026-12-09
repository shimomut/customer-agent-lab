import json
import re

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
    text = (
        '{"AccessKeyId": "ASIAABCDEFGHIJKLMNOP", '
        '"SecretAccessKey": "abcdEFGH1234/+abcdEFGH1234abcdEFGH1234ab", '
        '"SessionToken": "IQoJb3JpZ2luX2VjEXAMPLETOKENVALUE"}'
    )
    out = m.mask(text)
    assert "ASIAABCDEFGHIJKLMNOP" not in out
    assert "abcdEFGH1234/+" not in out
    assert "IQoJb3JpZ2luX2VjEXAMPLETOKENVALUE" not in out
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
