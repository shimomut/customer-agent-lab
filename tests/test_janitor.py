"""Janitor (D5) safety rules, with a fake S3 client."""

from datetime import UTC, datetime, timedelta

import pytest

from customer_agent_lab.lambdas import janitor

RUN = "20261209T120000Z-abc123"
NOW = datetime.now(UTC)  # the handler uses the real clock


class NoTags(Exception):
    def __init__(self):
        super().__init__("NoSuchTagSet")
        self.response = {"Error": {"Code": "NoSuchTagSet"}}


class FakeS3:
    def __init__(self, buckets):
        # name -> {"tags": {...} | None, "age_h": float, "objects": [(key, version)]}
        self.buckets = buckets
        self.deleted, self.object_deletes = [], []

    def list_buckets(self):
        return {
            "Buckets": [
                {"Name": n, "CreationDate": NOW - timedelta(hours=b["age_h"])}
                for n, b in self.buckets.items()
            ]
        }

    def get_bucket_tagging(self, Bucket):
        tags = self.buckets[Bucket]["tags"]
        if tags is None:
            raise NoTags()
        return {"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]}

    def get_bucket_location(self, Bucket):
        return {"LocationConstraint": "us-west-2"}

    def get_paginator(self, op):
        s3 = self

        class P:
            def paginate(self, Bucket):
                if op == "list_object_versions":
                    objs = s3.buckets[Bucket].get("objects", [])
                    return [{"Versions": [{"Key": k, "VersionId": v} for k, v in objs]}]
                return [{"Uploads": []}]

        return P()

    def delete_objects(self, Bucket, Delete):
        self.object_deletes.extend(Delete["Objects"])

    def delete_bucket(self, Bucket):
        self.deleted.append(Bucket)


class FakeSession:
    def __init__(self, s3):
        self.s3 = s3

    def client(self, name, region_name=None):
        return self.s3


BUCKETS = {
    "cal-tagged": {"tags": {"run_id": RUN, "product": "x"}, "age_h": 1},
    f"cal-{RUN.lower()}-named": {"tags": None, "age_h": 1},
    "cal-other-run": {"tags": {"run_id": "20261201T000000Z-ffffff"}, "age_h": 48},
    "cal-untagged-old": {"tags": None, "age_h": 48},
    "cal-other-fresh": {"tags": {"run_id": "20261209T230000Z-eeeeee"}, "age_h": 1},
    "someone-elses": {"tags": {"run_id": RUN}, "age_h": 48},
}


def _names(items):
    return sorted(i["bucket"] for i in items)


def test_run_mode_deletes_only_this_runs_prefixed_buckets():
    delete, skipped = janitor.plan_s3(FakeS3(BUCKETS), "cal", run_id=RUN, now=NOW)
    assert _names(delete) == sorted(["cal-tagged", f"cal-{RUN.lower()}-named"])
    assert skipped == []


def test_sweep_deletes_old_tagged_and_reports_untagged():
    delete, skipped = janitor.plan_s3(FakeS3(BUCKETS), "cal", ttl_hours=24, now=NOW)
    assert _names(delete) == ["cal-other-run"]
    assert _names(skipped) == ["cal-untagged-old"]


def test_plan_requires_exactly_one_mode():
    with pytest.raises(ValueError):
        janitor.plan_s3(FakeS3({}), "cal")


def test_run_empties_then_deletes_and_supports_dry_run():
    s3 = FakeS3({"cal-tagged": {"tags": {"run_id": RUN}, "age_h": 1, "objects": [("a", "v1")]}})
    dry = janitor.run(FakeSession(s3), "cal", run_id=RUN, dry_run=True)
    assert dry["resources"][0]["status"] == "would delete" and s3.deleted == []
    result = janitor.run(FakeSession(s3), "cal", run_id=RUN)
    assert result["resources"][0]["status"] == "deleted"
    assert s3.deleted == ["cal-tagged"]
    assert s3.object_deletes == [{"Key": "a", "VersionId": "v1"}]


@pytest.mark.parametrize("run_id,prefix", [("../x", "cal"), (RUN, ""), (RUN, "Cal")])
def test_run_validates_inputs(run_id, prefix):
    with pytest.raises(ValueError):
        janitor.run(FakeSession(FakeS3({})), prefix, run_id=run_id)


def test_handler_uses_env_prefix(monkeypatch):
    import boto3

    s3 = FakeS3(BUCKETS)
    monkeypatch.setenv("CAL_RESOURCE_PREFIX", "cal")
    monkeypatch.setattr(boto3, "Session", lambda: FakeSession(s3))
    out = janitor.handler({"sweep": True, "ttl_hours": 24, "dry_run": True}, None)
    assert out["mode"] == "sweep" and _names(out["resources"]) == ["cal-other-run"]
