"""Scheduled cloud runs (ADR 0014): orchestrator steps and schedule management."""

import io
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from customer_agent_lab.cloud import schedules
from customer_agent_lab.cloud.client import Platform
from customer_agent_lab.lambdas import scheduled_run

BUCKET = "bucket"


class NoSuchKey(Exception):
    pass


class FakeS3:
    exceptions = SimpleNamespace(NoSuchKey=NoSuchKey)

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.copies = []
        self.deleted = []

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise NoSuchKey(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = Body

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]
        self.copies.append(Key)

    def upload_file(self, path, bucket, key):
        with open(path, "rb") as f:
            self.objects[key] = f.read()

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.deleted.append(o["Key"])
            self.objects.pop(o["Key"], None)

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        s3 = self

        class P:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in s3.objects if k.startswith(Prefix))
                return [{"Contents": [{"Key": k} for k in keys]}]

        return P()


class FakeAgentCore:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or {"status": "started"}

    def invoke_agent_runtime(self, **kw):
        self.calls.append((kw["agentRuntimeArn"], json.loads(kw["payload"])))
        return {"response": io.BytesIO(json.dumps(self.reply).encode())}


class FakeSfn:
    def __init__(self, running=1):
        self.running = running

    def get_paginator(self, name):
        n = self.running

        class P:
            def paginate(self, **kw):
                return [{"executions": [{}] * n}]

        return P()


class FakeLambda:
    def __init__(self, result=None, error=False):
        self.events = []
        self.result = result or {"resources": [{"type": "s3-bucket"}], "leftovers": []}
        self.error = error

    def invoke(self, FunctionName, Payload):
        self.events.append(json.loads(Payload))
        out = {"Payload": io.BytesIO(json.dumps(self.result).encode())}
        if self.error:
            out["FunctionError"] = "Unhandled"
        return out


ENV = {
    "CAL_BUCKET": BUCKET,
    "CAL_CUSTOMER_RUNTIME_ARN": "arn:customer",
    "CAL_JUDGE_RUNTIME_ARN": "arn:judge",
    "CAL_JANITOR_FUNCTION": "janitor",
}
META = {
    "model": "m",
    "approval": "ok",
    "timeout_minutes": 45,
    "janitor_target": {"region": "us-west-2"},
}


def orchestrator(s3=None, agentcore=None, lambda_=None, sfn=None):
    s3 = s3 or FakeS3(
        {
            "schedules/nightly/schedule.json": json.dumps(META).encode(),
            "schedules/nightly/inputs/lab.yaml": b"root: true\n",
            "schedules/nightly/inputs/sources.json": b"{}",
        }
    )
    return scheduled_run.Orchestrator(
        s3, agentcore or FakeAgentCore(), lambda_ or FakeLambda(), sfn or FakeSfn(), ENV
    )


def test_start_copies_the_snapshot_and_starts_the_customer_runtime(monkeypatch):
    monkeypatch.setattr(scheduled_run, "_now", lambda: 1000.0)
    o = orchestrator()
    state = o.start({"schedule": "nightly", "state_machine_arn": "arn:sm"})
    run_id = state["run_id"]
    assert state["status"] == "running" and state["deadline"] == 1000.0 + 45 * 60
    assert sorted(o.s3.copies) == [
        f"runs/{run_id}/inputs/lab.yaml",
        f"runs/{run_id}/inputs/sources.json",
    ]
    assert o.agentcore.calls == [
        ("arn:customer", {"run_id": run_id, "model": "m", "approval": "ok"})
    ]


def test_start_skips_when_too_many_runs_are_in_progress():
    o = orchestrator(sfn=FakeSfn(running=scheduled_run.MAX_CONCURRENT_RUNS + 1))
    state = o.start({"schedule": "nightly", "state_machine_arn": "arn:sm"})
    assert state["status"] == "skipped" and "run_id" not in state
    assert o.agentcore.calls == []


@pytest.mark.parametrize("name", ["../x", "Nightly", "", "a" * 49])
def test_start_rejects_bad_names(name):
    with pytest.raises(scheduled_run.ScheduleError):
        orchestrator().start({"schedule": name})


def test_poll_run_states(monkeypatch):
    monkeypatch.setattr(scheduled_run, "_now", lambda: 10.0)
    o = orchestrator()
    state = {"schedule": "nightly", "run_id": "r", "deadline": 20.0, "status": "running"}
    assert o.poll_run(state)["status"] == "running"
    o.s3.objects["runs/r/error.json"] = b'{"error": "boom"}'
    assert o.poll_run(state) | {} == {**state, "status": "failed", "error": "boom"}
    del o.s3.objects["runs/r/error.json"]
    o.s3.objects["runs/r/manifest.json"] = b"{}"
    assert o.poll_run(state)["status"] == "ran"
    del o.s3.objects["runs/r/manifest.json"]
    monkeypatch.setattr(scheduled_run, "_now", lambda: 30.0)
    assert o.poll_run(state)["status"] == "failed"


def test_judge_is_asynchronous_and_polled():
    o = orchestrator(agentcore=FakeAgentCore({"status": "judging"}))
    state = o.judge({"schedule": "nightly", "run_id": "r", "meta": META})
    assert o.agentcore.calls == [("arn:judge", {"run_id": "r", "async": True, "model": "m"})]
    assert o.poll_judge(state)["status"] == "judging"
    o.s3.objects["runs/r/report.json"] = json.dumps(
        {"goal_achieved": "yes", "findings": [{}, {}]}
    ).encode()
    judged = o.poll_judge(state)
    assert (judged["status"], judged["goal_achieved"], judged["findings"]) == ("judged", "yes", 2)


def test_runtime_errors_raise():
    o = orchestrator(agentcore=FakeAgentCore({"status": "error", "error": "bad payload"}))
    with pytest.raises(scheduled_run.ScheduleError, match="bad payload"):
        o.start({"schedule": "nightly"})


def test_cleanup_invokes_the_janitor_and_record_writes_history():
    o = orchestrator()
    state = {"schedule": "nightly", "run_id": "r", "meta": META, "status": "judged"}
    state = o.cleanup(state)
    assert o.lambda_.events == [{"run_id": "r", "region": "us-west-2"}]
    assert state["cleanup"] == "1 resource(s) deleted, 0 leftover(s)"
    o.record({**state, "findings": 2})
    entry = json.loads(o.s3.objects["schedules/nightly/runs/r.json"])
    assert entry["status"] == "judged" and entry["findings"] == 2 and "meta" not in entry


def test_a_caught_failure_is_recorded_as_failed():
    o = orchestrator(lambda_=FakeLambda(error=True, result={"errorMessage": "denied"}))
    state = {
        "schedule": "nightly",
        "run_id": "r",
        "meta": META,
        "status": "running",
        "error": {"Error": "States.TaskFailed", "Cause": "Lambda crashed"},
    }
    state = o.record(o.cleanup(state))
    entry = json.loads(o.s3.objects["schedules/nightly/runs/r.json"])
    assert entry["status"] == "failed" and entry["error"] == "Lambda crashed"
    assert entry["cleanup"].startswith("janitor failed: denied")


def test_handler_rejects_unknown_actions():
    with pytest.raises(scheduled_run.ScheduleError):
        scheduled_run.handler({"action": "delete_everything"}, None)


# --- schedule management (CLI side) ---------------------------------------------------


@pytest.mark.parametrize(
    "expression",
    [
        "rate(6 hours)",
        "rate(1 day)",
        "rate(360 minutes)",
        "cron(0 3 * * ? *)",
        "cron(30 0,6,12,18 ? * MON-FRI *)",
        "at(2027-01-01T03:00:00)",
    ],
)
def test_allowed_expressions(expression):
    schedules.check_expression(expression)


@pytest.mark.parametrize(
    "expression, match",
    [
        ("rate(5 hours)", "6 hours"),
        ("rate(30 minutes)", "6 hours"),
        ("cron(* 3 * * ? *)", "minutes"),
        ("cron(0 */2 * * ? *)", "hours"),
        ("cron(0 1-5 * * ? *)", "hours"),
        ("cron(0 1,2,3,4,5 * * ? *)", "at most 4"),
        ("cron(0 3 * *)", "6 fields"),
        ("every night", "rate"),
    ],
)
def test_rejected_expressions(expression, match):
    with pytest.raises(schedules.ScheduleError, match=match):
        schedules.check_expression(expression)


def test_default_name_is_a_slug():
    assert schedules.default_name("Share With_Teammate") == "share-with-teammate"


class FakeScheduler:
    def __init__(self, existing=()):
        self.existing = list(existing)
        self.created, self.updated, self.deleted = [], [], []

    def get_paginator(self, name):
        names = self.existing

        class P:
            def paginate(self, GroupName):
                return [{"Schedules": [{"Name": n, "State": "ENABLED"} for n in names]}]

        return P()

    def create_schedule(self, **kw):
        self.created.append(kw)

    def update_schedule(self, **kw):
        self.updated.append(kw)

    def delete_schedule(self, **kw):
        self.deleted.append(kw)


PLATFORM = Platform("bucket", "arn:c", "arn:j", "janitor", "arn:sm", "cal-group", "arn:role")


def _session(s3, sched):
    return SimpleNamespace(client=lambda name: {"s3": s3, "scheduler": sched}[name])


def test_create_uploads_snapshot_and_creates_a_bounded_schedule(tmp_path):
    bundle = tmp_path / "inputs"
    bundle.mkdir()
    (bundle / "lab.yaml").write_text("root: true\n")
    s3 = FakeS3({"schedules/nightly/inputs/stale.md": b"old"})
    sched = FakeScheduler()
    now = datetime(2026, 12, 16, tzinfo=UTC)
    schedules.create(
        _session(s3, sched),
        PLATFORM,
        "nightly",
        bundle,
        "cron(0 3 * * ? *)",
        meta={"test": {"name": "t"}, "model": None},
        days=7,
        timezone="UTC",
        now=now,
    )
    assert "schedules/nightly/inputs/stale.md" not in s3.objects
    assert s3.objects["schedules/nightly/inputs/lab.yaml"] == b"root: true\n"
    assert json.loads(s3.objects["schedules/nightly/schedule.json"])["expression"] == (
        "cron(0 3 * * ? *)"
    )
    (req,) = sched.created
    assert req["EndDate"] == datetime(2026, 12, 23, tzinfo=UTC)
    assert req["GroupName"] == "cal-group" and req["FlexibleTimeWindow"] == {"Mode": "OFF"}
    assert req["Target"]["Arn"] == "arn:sm" and req["Target"]["RoleArn"] == "arn:role"
    assert json.loads(req["Target"]["Input"]) == {"schedule": "nightly"}
    assert req["ScheduleExpressionTimezone"] == "UTC"


def test_create_limits(tmp_path):
    bundle = tmp_path / "inputs"
    bundle.mkdir()
    full = FakeScheduler([f"s{i}" for i in range(schedules.MAX_SCHEDULES)])
    with pytest.raises(schedules.ScheduleError, match="at most"):
        schedules.create(_session(FakeS3(), full), PLATFORM, "new", bundle, "rate(1 day)", meta={})
    existing = FakeScheduler(["nightly"])
    with pytest.raises(schedules.ScheduleError, match="--replace"):
        schedules.create(
            _session(FakeS3(), existing), PLATFORM, "nightly", bundle, "rate(1 day)", meta={}
        )
    schedules.create(
        _session(FakeS3(), existing),
        PLATFORM,
        "nightly",
        bundle,
        "rate(1 day)",
        meta={},
        replace=True,
    )
    assert existing.updated and not existing.created
    with pytest.raises(schedules.ScheduleError, match="days"):
        schedules.create(
            _session(FakeS3(), FakeScheduler()),
            PLATFORM,
            "x",
            bundle,
            "rate(1 day)",
            meta={},
            days=91,
        )


def test_old_platforms_have_no_schedules():
    old = Platform("bucket", "arn:c", "arn:j", "janitor")
    with pytest.raises(schedules.ScheduleError, match="redeploy"):
        schedules.list_schedules(_session(FakeS3(), FakeScheduler()), old)
