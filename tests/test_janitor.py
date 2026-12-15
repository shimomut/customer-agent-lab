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


class FakePaginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_):
        return self.pages


class FakeCfn:
    def __init__(self, stacks):
        self.stacks, self.deleted = stacks, []

    def get_paginator(self, op):
        return FakePaginator([{"Stacks": self.stacks}])

    def delete_stack(self, StackName):
        self.deleted.append(StackName)
        return {}


class FakeSageMaker:
    def __init__(self, clusters):
        self.clusters, self.deleted = clusters, []  # summary + "tags"

    def get_paginator(self, op):
        return FakePaginator([{"ClusterSummaries": self.clusters}])

    def list_tags(self, ResourceArn):
        c = next(c for c in self.clusters if c["ClusterArn"] == ResourceArn)
        return {"Tags": [{"Key": k, "Value": v} for k, v in c["tags"].items()]}

    def delete_cluster(self, ClusterName):
        self.deleted.append(ClusterName)
        return {}


class FakeSession:
    def __init__(self, s3, cfn=None, sm=None):
        self.clients = {
            "s3": s3,
            "cloudformation": cfn or FakeCfn([]),
            "sagemaker": sm or FakeSageMaker([]),
        }

    def client(self, name, region_name=None):
        return self.clients[name]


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
    assert result["resources"][0]["name"] == "cal-tagged"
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
    monkeypatch.setattr(boto3, "Session", lambda **kw: FakeSession(s3))
    out = janitor.handler({"sweep": True, "ttl_hours": 24, "dry_run": True}, None)
    assert out["mode"] == "sweep"
    assert [r["name"] for r in out["resources"]] == ["cal-other-run"]


def _stack(name, tags, age_h, **kw):
    return {
        "StackName": name,
        "StackId": f"arn:stack/{name}",
        "StackStatus": "CREATE_COMPLETE",
        "CreationTime": NOW - timedelta(hours=age_h),
        "Tags": [{"Key": k, "Value": v} for k, v in tags.items()],
        **kw,
    }


def _cluster(name, tags, age_h, status="InService"):
    return {
        "ClusterName": name,
        "ClusterArn": f"arn:cluster/{name}",
        "ClusterStatus": status,
        "CreationTime": NOW - timedelta(hours=age_h),
        "tags": tags,
    }


def test_stacks_and_clusters_follow_the_run_id_tag():
    cfn = FakeCfn(
        [
            _stack("hp-rig", {"run_id": RUN}, 1),
            _stack("hp-rig-nested", {"run_id": RUN}, 1, ParentId="arn:stack/hp-rig"),
            _stack("other", {"run_id": "20261201T000000Z-ffffff"}, 1),
            _stack("old-tagged", {"run_id": "20261201T000000Z-ffffff"}, 48),
            _stack("old-untagged", {}, 48),
            _stack("cal-test-account", {"customer-agent-lab": "test-account"}, 480),
        ]
    )
    sm = FakeSageMaker(
        [
            _cluster("direct", {"run_id": RUN}, 1),
            _cluster("from-stack", {"run_id": RUN, "aws:cloudformation:stack-id": "x"}, 1),
            _cluster("gone", {"run_id": RUN}, 1, status="Deleting"),
        ]
    )
    out = janitor.run(FakeSession(FakeS3({}), cfn, sm), "cal", run_id=RUN, region="us-west-2")
    assert sm.deleted == ["direct"] and cfn.deleted == ["arn:stack/hp-rig"]
    assert {r["status"] for r in out["resources"]} == {"deleting"}

    cfn.deleted.clear()
    sweep = janitor.run(FakeSession(FakeS3({}), cfn, FakeSageMaker([])), "cal", ttl_hours=24)
    assert cfn.deleted == ["arn:stack/old-tagged"]
    assert [s["name"] for s in sweep["skipped"]] == ["old-untagged"]


def test_handler_rejects_unlisted_accounts(monkeypatch):
    import boto3

    monkeypatch.setenv(
        "CAL_TARGET_ACCOUNTS", '{"111122223333": "arn:aws:iam::111122223333:role/j"}'
    )
    monkeypatch.setattr(boto3, "Session", lambda **kw: FakeSession(FakeS3({})))
    with pytest.raises(ValueError, match="not a configured test account"):
        janitor.handler({"run_id": RUN, "account_id": "444455556666"}, None)


def test_janitor_results_are_masked_before_saving():
    from customer_agent_lab.cloud.client import mask_janitor

    out = mask_janitor(
        {"resources": [{"id": "arn:aws:cloudformation:us-west-2:111122223333:stack/x/1"}]}
    )
    assert out["resources"][0]["id"] == "arn:aws:cloudformation:us-west-2:<account-id>:stack/x/1"


def test_untagged_stacks_named_for_the_run_are_deleted_first():
    short = RUN.rsplit("-", 1)[-1]
    cfn = FakeCfn(
        [
            _stack(f"cal-hp-a-{short}", {"run_id": RUN}, 1),
            _stack(f"console-cal-hp-a-{short}-addon", {}, 1),
            _stack("console-other-addon", {}, 1),
            _stack(f"console-x-{short}-addon", {}, 1),  # no prefix token
            _stack(f"{short}-cal", {}, 1),  # prefix must not be the last token
        ]
    )
    janitor.run(FakeSession(FakeS3({}), cfn, FakeSageMaker([])), "cal", run_id=RUN)
    assert cfn.deleted == [
        f"arn:stack/console-cal-hp-a-{short}-addon",
        f"arn:stack/cal-hp-a-{short}",
    ]
    assert janitor.named_for_run(f"cal-{short}-x", "cal", RUN)
    assert not janitor.named_for_run(f"console-cal-hp-a-{short}0-addon", "cal", RUN)
    assert not janitor.named_for_run(f"console-cal-hp-a-{short}", None, RUN)
