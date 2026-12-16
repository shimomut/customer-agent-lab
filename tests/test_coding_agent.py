"""The CLI driven by a coding agent: no terminal, JSON output, detached runs (ADR 0018)."""

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from customer_agent_lab import cli, runner
from customer_agent_lab.cli import main
from customer_agent_lab.cloud import client
from customer_agent_lab.tools.journal import StandingApproval

EXAMPLE = Path(__file__).resolve().parents[1] / "products" / "example"
IDENTITY = SimpleNamespace(account="111122223333", arn="arn:aws:sts::111122223333:assumed/x")


@pytest.fixture
def no_tty(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))


# -- #36 target confirmation ------------------------------------------------------------


def test_confirm_account_must_match_the_target(no_tty, capsys):
    assert cli._confirm_target(False, "111122223333")(IDENTITY) is True
    assert cli._confirm_target(False, "444455556666")(IDENTITY) is False
    assert "not 444455556666" in capsys.readouterr().err


def test_without_a_terminal_the_refusal_points_to_check(no_tty, capsys):
    assert cli._confirm_target(False)(IDENTITY) is False
    assert "--confirm-account" in capsys.readouterr().err


def _fake_target(monkeypatch):
    sts = SimpleNamespace(
        get_caller_identity=lambda: {"Account": IDENTITY.account, "Arn": IDENTITY.arn}
    )
    customer = SimpleNamespace(session=lambda: SimpleNamespace(client=lambda name: sts))
    monkeypatch.setattr(runner, "local_customer", lambda *a: customer)
    monkeypatch.setattr(runner, "apply_target", lambda c, p, b: c)


def test_run_check_prints_target_and_plan_without_running(monkeypatch, capsys):
    _fake_target(monkeypatch)
    monkeypatch.setattr(runner, "run_test", lambda opts: pytest.fail("must not run"))
    test = EXAMPLE / "first-time-setup"
    args = ["run", str(test), "--target-profile", "p", "--check", "--json"]
    assert main(args) == 1  # the example's model IDs are placeholders
    assert "placeholders" in capsys.readouterr().err
    assert main([*args, "--model", "m"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["target"]["account"] == IDENTITY.account
    plan = info["plan"]
    assert plan["test"] == "first-time-setup" and plan["repeat"] >= 1
    assert plan["at_most_minutes_total"] >= plan["per_run"]["max_minutes"]
    assert plan["models"]["customer_agent"] == "m"


# -- #37 approvals in advance -----------------------------------------------------------


def _capture_run(monkeypatch, tmp_path):
    seen = []
    run_dir = tmp_path / "20261216T000000Z-abcdef"
    run_dir.mkdir()
    manifest = {
        "run_id": run_dir.name,
        "test": {"name": "t", "product": "p"},
        "outcome": {"status": "achieved"},
        "elapsed_seconds": 12,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))

    def fake(opts):
        print("agent stream text")  # must not end up in the JSON on stdout
        seen.append(opts)
        return [run_dir]

    monkeypatch.setattr(runner, "run_test", fake)
    return seen


def test_run_approve_gives_a_standing_approval(monkeypatch, tmp_path, capsys, no_tty):
    seen = _capture_run(monkeypatch, tmp_path)
    test = str(EXAMPLE / "first-time-setup")
    args = ["run", test, "--target-profile", "p", "--json"]
    assert main([*args, "--approve", "the user approved deleting buckets"]) == 0
    assert isinstance(seen[0].approvals, StandingApproval)
    out = capsys.readouterr()
    assert json.loads(out.out)[0]["outcome"] == "achieved"
    assert "agent stream text" in out.err
    assert main([*args, "--approve", "  "]) == 1
    assert main(args) == 0
    assert "approval requests will be denied" in capsys.readouterr().err


# -- #39 machine-readable output --------------------------------------------------------


def test_validate_json(capsys):
    assert main(["validate", str(EXAMPLE), "--json"]) == 0
    results = json.loads(capsys.readouterr().out)
    assert all(r["ok"] for r in results)
    assert {"shared", "test"} == {r["kind"] for r in results}


def test_show_json(capsys):
    assert main(["show", str(EXAMPLE / "first-time-setup"), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["complete"] and info["name"] == "first-time-setup"
    assert "charter" in info["settings"] and info["missing"] == []


def test_runs_lists_local_runs(tmp_path, capsys):
    run = tmp_path / "20261216T000000Z-abcdef"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": run.name,
                "test": {"name": "t", "product": "p"},
                "outcome": {"status": "stuck"},
                "elapsed_seconds": 5,
            }
        )
    )
    (run / "report.json").write_text(
        json.dumps(
            {
                "goal_achieved": False,
                "findings": [{"severity": "high"}, {"severity": "low"}],
                "needs_human_confirmation": ["F1"],
            }
        )
    )
    (run / "janitor.json").write_text(json.dumps({"resources": [{}], "leftovers": []}))
    (tmp_path / "aggregates").mkdir()  # not a run
    assert main(["runs", "--runs-dir", str(tmp_path), "--json"]) == 0
    (only,) = json.loads(capsys.readouterr().out)
    assert only["state"] == "judged" and only["findings"]["high"] == 1
    assert only["cleanup"] == {"deleted": 1, "leftovers": 0, "error": None}
    assert main(["runs", "--runs-dir", str(tmp_path)]) == 0
    assert "findings:high:1,low:1  cleanup:ok" in capsys.readouterr().out


# -- #40 what the Customer Agent sees ---------------------------------------------------


def test_show_as_customer_agent_leaves_out_judge_material(capsys):
    test = EXAMPLE / "share-with-teammate"
    assert main(["show", str(test), "--as", "customer-agent"]) == 0
    out = capsys.readouterr().out
    assert "## System prompt" in out and "# Who you are" in out
    assert "<run-id>" in out
    rubric = (test / "judge" / "rubric.md").read_text()
    notes = (test / "judge" / "s3-sharing-notes.md").read_text()
    for hidden in (rubric, notes):
        body = [line for line in hidden.splitlines() if len(line) > 30]
        assert not any(line in out for line in body)
    assert "## Not shown to the Customer Agent" in out
    assert main(["show", str(test), "--as", "customer-agent", "--json"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["hidden"]["references"] and "Rules" in view["system_prompt"]


# -- #38 detached cloud runs ------------------------------------------------------------


class FakeS3:
    def __init__(self, objects):
        self.objects = {k: json.dumps(v).encode() for k, v in objects.items()}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])

    def get_paginator(self, name):
        objects = self.objects

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(objects) if k.startswith(Prefix)]}

        return P()


R = "20261216T000000Z-abcdef"
PLATFORM = client.Platform("bucket", "arn:c", "arn:j", "janitor")


def test_finish_judges_downloads_and_cleans_up_once(tmp_path, monkeypatch):
    s3 = FakeS3(
        {
            f"runs/{R}/client.json": {
                "judge": True,
                "cleanup": True,
                "model": "m",
                "timeout_minutes": 5,
                "janitor_target": {"region": "us-west-2"},
                "mask_accounts": True,
            },
            f"runs/{R}/manifest.json": {"run_id": R},
        }
    )
    session = SimpleNamespace(client=lambda name: s3)
    calls = []

    def judge(session, arn, payload, run_id):
        calls.append(("judge", payload))
        s3.objects[f"runs/{R}/report.json"] = b'{"goal_achieved": true, "findings": []}'
        return {"goal_achieved": True, "findings": 0}

    def janitor(session, platform, event):
        calls.append(("janitor", event))
        return {"resources": [{"type": "bucket", "name": "x", "status": "deleted"}]}

    monkeypatch.setattr(client, "_invoke", judge)
    monkeypatch.setattr(client, "invoke_janitor", janitor)
    monkeypatch.setattr("customer_agent_lab.report.refresh_report", lambda d: None)
    local = client.finish_run(session, PLATFORM, R, tmp_path, log=lambda m: None)
    assert (local / "report.json").exists() and (local / "janitor.json").exists()
    assert not (local / "client.json").exists()  # unmasked account ID stays in S3
    assert calls == [
        ("judge", {"run_id": R, "model": "m"}),
        ("janitor", {"run_id": R, "region": "us-west-2"}),
    ]
    assert f"runs/{R}/janitor.json" in s3.objects
    client.finish_run(session, PLATFORM, R, tmp_path, log=lambda m: None)
    assert len(calls) == 2  # repeating it does nothing twice

    status = client.run_status(session, PLATFORM, R, tmp_path)
    assert status["state"] == "judged" and status["cleaned_up"] and status["downloaded"]
    assert "next" not in status


def test_status_of_a_running_and_a_failed_run(tmp_path):
    journal = "\n".join(json.dumps({"summary": f"step {i}"}) for i in range(3))
    s3 = FakeS3({f"runs/{R}/inputs/lab.yaml": {}})
    s3.objects[f"runs/{R}/progress/journal.jsonl"] = journal.encode()
    session = SimpleNamespace(client=lambda name: s3)
    status = client.run_status(session, PLATFORM, R, tmp_path)
    assert status["state"] == "running" and status["journal"]["last"] == "step 2"
    assert status["next"] == f"cloud finish {R}"
    s3.objects[f"runs/{R}/error.json"] = b'{"error": "boom"}'
    assert client.run_status(session, PLATFORM, R, tmp_path)["state"] == "failed"
    with pytest.raises(client.CloudError, match="no objects"):
        client.run_status(session, PLATFORM, "other", tmp_path)


def test_finish_reports_a_failed_run(tmp_path):
    s3 = FakeS3({f"runs/{R}/error.json": {"error": "no guide pages could be loaded"}})
    session = SimpleNamespace(client=lambda name: s3)
    with pytest.raises(client.CloudError, match="no guide pages"):
        client.finish_run(session, PLATFORM, R, tmp_path, log=lambda m: None, poll_seconds=0)
