"""AgentCore backends and cloud plumbing, tested with fakes (no AWS calls)."""

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from customer_agent_lab import config
from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt
from customer_agent_lab.cloud import app as cloud_app
from customer_agent_lab.cloud.s3sync import download_dir, upload_dir
from customer_agent_lab.tools.agentcore_backends import (
    CodeInterpreterRunner,
    build_shell_command,
    parse_command_result,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "products" / "example"


def test_shell_command_quotes_every_argument():
    argv = ["aws", "s3", "cp", "a b.txt", "s3://x/$(rm -rf ~)", "--metadata", "k=v;echo"]
    cmd = build_shell_command(argv, "us-west-2", 300)
    parts = shlex.split(cmd)
    assert parts[:5] == [
        "env",
        "AWS_REGION=us-west-2",
        "AWS_DEFAULT_REGION=us-west-2",
        "AWS_PAGER=",
        "timeout",
    ]
    assert parts[6:] == argv  # the shell sees exactly argv: nothing is expanded or chained


def test_parse_structured_and_text_results():
    structured = {
        "stream": [
            {"result": {"structuredContent": {"stdout": "out", "stderr": "err", "exitCode": 3}}}
        ]
    }
    assert parse_command_result(structured) == ("out", "err", 3)
    text_error = {"stream": [{"result": {"isError": True, "content": [{"text": "boom"}]}}]}
    assert parse_command_result(text_error) == ("", "boom", 1)
    assert parse_command_result({"stream": []}) == ("", "", None)


class FakeCI:
    def __init__(self):
        self.calls = []
        self.started = 0
        self.stopped = 0

    def start(self, **kw):
        self.started += 1

    def stop(self):
        self.stopped += 1

    def invoke(self, method, params):
        self.calls.append((method, params))
        if method == "executeCommand":
            return {
                "stream": [
                    {
                        "result": {
                            "structuredContent": {
                                "stdout": '{"Account": "123456789012", "Arn": "arn:x"}',
                                "stderr": "",
                                "exitCode": 0,
                            }
                        }
                    }
                ]
            }
        return {"stream": [{"result": {"content": []}}]}


def test_code_interpreter_runner_session_and_files():
    fake = FakeCI()
    runner = CodeInterpreterRunner("ci-1", "us-west-2", "eu-west-1", client=fake)
    result = runner.run(["aws", "sts", "get-caller-identity"], 60)
    runner.write_file("hello.txt", b"hi")
    runner.write_file("bin.dat", b"\xff\xfe")
    runner.close()
    runner.close()
    assert result.exit_code == 0 and "123456789012" in result.stdout
    assert fake.started == 1 and fake.stopped == 1
    assert "AWS_REGION=eu-west-1" in fake.calls[0][1]["command"]
    assert fake.calls[1] == ("writeFiles", {"content": [{"path": "hello.txt", "text": "hi"}]})
    assert fake.calls[2][1]["content"][0]["blob"] == b"\xff\xfe"


def test_code_interpreter_runner_reports_the_client_read_timeout():
    """#51: tools that run long commands stay below the client's read timeout."""
    from types import SimpleNamespace

    from customer_agent_lab.tools.agentcore_backends import SDK_READ_TIMEOUT_SECONDS

    runner = CodeInterpreterRunner("ci-1", "us-west-2", "eu-west-1", client=FakeCI())
    assert runner.max_call_seconds == SDK_READ_TIMEOUT_SECONDS
    config = SimpleNamespace(read_timeout=120)
    client = SimpleNamespace(data_plane_client=SimpleNamespace(meta=SimpleNamespace(config=config)))
    runner = CodeInterpreterRunner("ci-1", "us-west-2", "eu-west-1", client=client)
    assert runner.max_call_seconds == 120


class FakeS3:
    def __init__(self):
        self.objects = {}

    def upload_file(self, filename, bucket, key):
        self.objects[key] = Path(filename).read_bytes()

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])

    def get_paginator(self, name):
        objects = self.objects

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(objects) if k.startswith(Prefix)]}

        return P()


def test_s3_sync_roundtrip_and_traversal_guard(tmp_path):
    src = tmp_path / "src"
    (src / "charters").mkdir(parents=True)
    (src / "product.yaml").write_text("x")
    (src / "charters" / "c.yaml").write_text("y")
    s3 = FakeS3()
    assert upload_dir(s3, src, "b", "products/demo") == 2
    assert set(s3.objects) == {"products/demo/product.yaml", "products/demo/charters/c.yaml"}
    assert download_dir(s3, "b", "products/demo", tmp_path / "dst") == 2
    assert (tmp_path / "dst" / "charters" / "c.yaml").read_text() == "y"
    s3.objects["products/demo/../../evil"] = b"x"
    with pytest.raises(ValueError, match="refusing to write outside"):
        download_dir(s3, "b", "products/demo", tmp_path / "dst2")


def test_entrypoint_validates_payload(monkeypatch):
    monkeypatch.setenv("CAL_ROLE", "customer")
    monkeypatch.setenv("CAL_BUCKET", "bucket")
    bad = cloud_app.invoke({})
    assert bad["status"] == "error" and "run_id" in bad["error"]
    bad = cloud_app.invoke({"run_id": "nope"})
    assert bad["status"] == "error" and "run_id" in bad["error"]
    bad = cloud_app.invoke({"run_id": RUN_ID, "approval": ""})
    assert bad["status"] == "error" and "approval" in bad["error"]
    monkeypatch.setenv("CAL_ROLE", "judge")
    assert "run_id" in cloud_app.invoke({"run_id": "../../x"})["error"]


RUN_ID = "20261209T000000Z-abcdef"


def test_customer_start_returns_run_id(monkeypatch):
    monkeypatch.setenv("CAL_ROLE", "customer")
    monkeypatch.setenv("CAL_BUCKET", "bucket")
    puts, started = [], []
    monkeypatch.setattr(
        cloud_app.boto3,
        "client",
        lambda name: SimpleNamespace(put_object=lambda **kw: puts.append(kw)),
    )
    monkeypatch.setattr(
        cloud_app.threading,
        "Thread",
        lambda **kw: SimpleNamespace(start=lambda: started.append(kw["args"])),
    )
    out = cloud_app.invoke({"run_id": RUN_ID, "approval": "ok by me"})
    assert out == {"run_id": RUN_ID, "status": "started"}
    assert puts[0]["Key"] == f"runs/{RUN_ID}/status.json"
    assert started[0][0] == RUN_ID and started[0][3] == "ok by me"
    cloud_app.app.complete_async_task(started[0][2])


def test_customer_run_uses_the_uploaded_inputs_bundle(tmp_path, monkeypatch):
    """ADR 0013: the runtime runs from runs/<run_id>/inputs/, not from a product copy."""
    from customer_agent_lab import lab, runner

    monkeypatch.setenv("CAL_BUCKET", "bucket")
    monkeypatch.setenv("CAL_CODE_INTERPRETER_ID", "ci")
    monkeypatch.setattr(cloud_app, "WORK", tmp_path / "work")
    monkeypatch.setattr(cloud_app, "PROGRESS_SECONDS", 3600)
    monkeypatch.setattr(cloud_app.boto3, "client", lambda name: SimpleNamespace())
    uploaded, ran, done = [], [], []

    def fake_download(s3, bucket, prefix, dest):
        assert prefix == f"runs/{RUN_ID}/inputs"
        lab.bundle(lab.load(EXAMPLE / "first-time-setup"), dest)
        return 3

    monkeypatch.setattr(cloud_app, "download_dir", fake_download)
    monkeypatch.setattr(cloud_app, "upload_dir", lambda s3, d, b, prefix: uploaded.append(prefix))
    monkeypatch.setattr(cloud_app, "_put_json", lambda *a: done.append(a))
    monkeypatch.setattr(runner, "run_test", lambda opts: ran.append(opts))
    monkeypatch.setattr(cloud_app.app, "complete_async_task", lambda task_id: None)
    cloud_app._customer_run(RUN_ID, None, 1)
    assert not done, done  # no error.json
    [opts] = ran
    assert opts.test_dir.name == "inputs" and opts.test_dir.parent.name == RUN_ID
    assert opts.run_id == RUN_ID and opts.runs_root == opts.test_dir.parent.parent
    assert uploaded == [f"runs/{RUN_ID}"]


def test_cloud_run_uploads_inputs_before_starting(tmp_path, monkeypatch):
    from customer_agent_lab import lab
    from customer_agent_lab.cloud import client

    bundle = tmp_path / "inputs"
    lab.bundle(lab.load(EXAMPLE / "first-time-setup"), bundle)
    calls = []
    monkeypatch.setattr(client, "new_run_id", lambda: RUN_ID)
    monkeypatch.setattr(
        client, "upload_dir", lambda s3, d, b, prefix: calls.append(("upload", d, prefix)) or 2
    )

    def fake_invoke(session, arn, payload, run_id):
        calls.append(("invoke", payload))
        raise client.CloudError("stop here")

    monkeypatch.setattr(client, "_invoke", fake_invoke)
    s3 = SimpleNamespace(put_object=lambda **kw: calls.append(("put", kw["Key"])))
    session = SimpleNamespace(client=lambda name: s3)
    platform = client.Platform("bucket", "arn:c", "arn:j")
    with pytest.raises(client.CloudError, match="stop here"):
        client.cloud_run(session, platform, bundle, None, 10, tmp_path, log=lambda m: None)
    assert calls[0] == ("upload", bundle, f"runs/{RUN_ID}/inputs")
    assert calls[1] == ("put", f"runs/{RUN_ID}/client.json")  # for `finish` (ADR 0018)
    assert calls[2] == ("invoke", {"run_id": RUN_ID})


def test_prompt_includes_naming_prefix():
    from customer_agent_lab import lab

    settings = lab.test_settings(lab.load(EXAMPLE / "first-time-setup"))
    product, charter = lab.product_view(settings), lab.charter_view(settings)
    prompt = build_system_prompt(product, charter, "20261209T000000Z-ABCDEF")
    assert "Start every resource name with 'cal-'" in prompt
    assert "'cal-20261209t000000z-abcdef'" in prompt


def test_manifest_accepts_agentcore_backend():
    schema = json.loads(
        (Path(config.__file__).parents[2] / "schemas/manifest.schema.json").read_text()
    )
    assert "agentcore" in schema["properties"]["conditions"]["properties"]["backend"]["enum"]


def test_tail_run_prints_new_journal_lines():
    import io

    from botocore.exceptions import ClientError

    from customer_agent_lab import tail
    from customer_agent_lab.cloud import client

    lines = [
        {
            "seq": 1,
            "kind": "note",
            "summary": "fixture: rig: CREATE_IN_PROGRESS",
            "recorded_at": "2026-12-14T10:00:01Z",
        }
    ]

    lines.append(
        {
            "seq": 2,
            "kind": "screenshot",
            "summary": "console page",
            "recorded_at": "2026-12-14T10:00:02Z",
            "path": "evidence/0002-screenshot.png",
        }
    )

    class S3:
        def get_object(self, Bucket, Key):
            if Key.endswith("progress/journal.jsonl"):
                body = "\n".join(json.dumps(x) for x in lines).encode()
                return {"Body": io.BytesIO(body)}
            if Key.endswith("manifest.json"):
                return {"Body": io.BytesIO(b"{}")}
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")

    out = []
    session = type("S", (), {"client": lambda self, n: S3()})()
    utc = tail.TimeFormat(utc=True)
    platform = client.Platform("b", "c", "j")
    client.tail_run(session, platform, "r", out=out.append, poll_seconds=0, fmt=utc)
    assert out[0].startswith("10:00:01Z #   1 note") and out[-1].startswith("-- run finished")
    assert out[2] == " " * 16 + "s3://b/runs/r/evidence/0002-screenshot.png"


class _RecordingS3:
    def __init__(self, fail=()):
        self.uploads, self.puts, self.fail = [], {}, set(fail)

    def upload_file(self, filename, bucket, key):
        if key in self.fail:
            raise OSError("boom")
        self.uploads.append(key)

    def put_object(self, Bucket, Key, Body, **kw):
        self.puts[Key] = Body


def _journal(*paths):
    return "".join(
        json.dumps({"seq": i, "kind": "screenshot", "path": p}) + "\n"
        for i, p in enumerate(paths, 1)
    ).encode()


def test_progress_uploads_only_new_evidence(tmp_path):
    """#16: screenshots appear in S3 while the run is in progress, each uploaded once."""
    run_dir = tmp_path / "20261215T000000Z-abcdef"
    (run_dir / "evidence").mkdir(parents=True)
    for n in ("0001-screenshot.png", "0002-command.json"):
        (run_dir / "evidence" / n).write_bytes(b"x")
    s3, uploaded = _RecordingS3(), set()
    journal = _journal("evidence/0001-screenshot.png", None, "evidence/0002-command.json")
    done = cloud_app._upload_new_evidence(s3, "b", run_dir, journal + b'{"seq": 4, "pa', uploaded)
    assert done == ["evidence/0001-screenshot.png", "evidence/0002-command.json"]
    assert s3.uploads[0] == f"runs/{run_dir.name}/evidence/0001-screenshot.png"
    assert cloud_app._upload_new_evidence(s3, "b", run_dir, journal, uploaded) == []
    assert len(s3.uploads) == 2


def test_progress_skips_unsafe_and_missing_paths_and_retries_failures(tmp_path):
    run_dir = tmp_path / "20261215T000000Z-abcdef"
    (run_dir / "evidence").mkdir(parents=True)
    (run_dir / "evidence" / "0001-a.png").write_bytes(b"x")
    (run_dir / "secret.txt").write_text("x")
    bad = f"runs/{run_dir.name}/evidence/0001-a.png"
    s3, uploaded = _RecordingS3(fail={bad}), set()
    journal = _journal("evidence/../secret.txt", "evidence/9999-missing.png", "evidence/0001-a.png")
    assert cloud_app._upload_new_evidence(s3, "b", run_dir, journal, uploaded) == []
    s3.fail.clear()  # a failed upload is retried next cycle
    assert cloud_app._upload_new_evidence(s3, "b", run_dir, journal, uploaded) == [
        "evidence/0001-a.png"
    ]
    assert s3.uploads == [bad]


def test_progress_once_copies_journal_and_evidence(tmp_path):
    run_dir = tmp_path / "20261215T000000Z-abcdef"
    (run_dir / "evidence").mkdir(parents=True)
    (run_dir / "evidence" / "0001-screenshot.png").write_bytes(b"x")
    (run_dir / "journal.jsonl").write_bytes(_journal("evidence/0001-screenshot.png"))
    s3, state = _RecordingS3(), {"last_size": -1, "uploaded": set()}
    cloud_app._progress_once(s3, "b", run_dir, state)
    prefix = f"runs/{run_dir.name}"
    assert f"{prefix}/progress/journal.jsonl" in s3.puts
    assert s3.uploads == [f"{prefix}/evidence/0001-screenshot.png"]
    beat = json.loads(s3.puts[f"{prefix}/progress/heartbeat.json"])
    assert beat["evidence_uploaded"] == 1


def test_progress_once_copies_the_transcript_when_it_grows(tmp_path):
    """ADR 0023: the Customer Agent's conversation survives a lost session."""
    run_dir = tmp_path / "20261215T000000Z-abcdef"
    run_dir.mkdir()
    s3, state = _RecordingS3(), {"last_size": -1, "uploaded": set()}
    cloud_app._progress_once(s3, "b", run_dir, state)
    assert s3.uploads == []
    (run_dir / "agent_transcript.jsonl").write_text('{"seq": 1}\n')
    cloud_app._progress_once(s3, "b", run_dir, state)
    cloud_app._progress_once(s3, "b", run_dir, state)  # unchanged: not uploaded again
    assert s3.uploads == [f"runs/{run_dir.name}/agent_transcript.jsonl"]


def test_judge_async_mode_returns_at_once_and_records_failures(monkeypatch):
    """ADR 0014: scheduled runs start the Judge without waiting for it."""
    monkeypatch.setenv("CAL_ROLE", "judge")
    monkeypatch.setenv("CAL_BUCKET", "bucket")
    started, puts = [], []
    monkeypatch.setattr(
        cloud_app.threading,
        "Thread",
        lambda **kw: SimpleNamespace(start=lambda: started.append(kw["args"])),
    )
    assert cloud_app.invoke({"run_id": RUN_ID, "async": True}) == {
        "run_id": RUN_ID,
        "status": "judging",
    }
    payload, task_id = started[0]

    def failing_judge(p):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(cloud_app, "_judge", failing_judge)
    monkeypatch.setattr(cloud_app, "_put_json", lambda s3, bucket, key, data: puts.append(key))
    monkeypatch.setattr(cloud_app.boto3, "client", lambda name: SimpleNamespace())
    cloud_app._judge_in_background(payload, task_id)
    assert puts == [f"runs/{RUN_ID}/judge_error.json"]
