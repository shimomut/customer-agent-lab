"""Janitor (D5) safety rules, with a fake S3 client."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest

from customer_agent_lab import fixtures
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
    """Clusters plus hosting resources: {kind: [summary + "tags"]}."""

    KEYS: ClassVar[dict[str, tuple[str, str]]] = {
        "list_clusters": ("ClusterSummaries", "ClusterArn"),
        "list_inference_components": ("InferenceComponents", "InferenceComponentArn"),
        "list_endpoints": ("Endpoints", "EndpointArn"),
        "list_endpoint_configs": ("EndpointConfigs", "EndpointConfigArn"),
        "list_models": ("Models", "ModelArn"),
    }

    def __init__(self, clusters, hosting=None):
        self.clusters, self.deleted = clusters, []  # summary + "tags"
        self.hosting = hosting or {}
        self.calls: list[str] = []

    def _items(self, op):
        return self.clusters if op == "list_clusters" else self.hosting.get(op, [])

    def get_paginator(self, op):
        return FakePaginator([{self.KEYS[op][0]: self._items(op)}])

    def list_tags(self, ResourceArn):
        for op, (_, arn_key) in self.KEYS.items():
            for c in self._items(op):
                if c[arn_key] == ResourceArn:
                    return {"Tags": [{"Key": k, "Value": v} for k, v in c["tags"].items()]}
        raise KeyError(ResourceArn)

    def delete_cluster(self, ClusterName):
        self.deleted.append(ClusterName)
        return {}

    def __getattr__(self, name):
        if not name.startswith("delete_"):
            raise AttributeError(name)

        def delete(**kw):
            value = next(iter(kw.values()))
            self.calls.append(f"{name}:{value}")
            if name == "delete_inference_component":  # gone at once
                ics = self.hosting["list_inference_components"]
                ics[:] = [i for i in ics if i["InferenceComponentName"] != value]
            return {}

        return delete


class FakeEC2:
    def __init__(self, instances):
        self.instances, self.terminated = instances, []

    def get_paginator(self, op):
        return FakePaginator([{"Reservations": [{"Instances": self.instances}]}])

    def terminate_instances(self, InstanceIds):
        self.terminated += InstanceIds
        return {}


class FakeTagging:
    """Resource Groups Tagging API: get_resources with TagFilters on run_id."""

    def __init__(self, resources):
        self.resources = resources  # [(arn, tags)]

    def get_paginator(self, name):
        assert name == "get_resources"
        resources = self.resources

        class P:
            def paginate(self, TagFilters):
                [f] = TagFilters
                want = f.get("Values")
                yield {
                    "ResourceTagMappingList": [
                        {"ResourceARN": arn, "Tags": [{"Key": k, "Value": v} for k, v in t.items()]}
                        for arn, t in resources
                        if f["Key"] in t and (want is None or t[f["Key"]] in want)
                    ]
                }

        return P()


class FakeSession:
    def __init__(self, s3, cfn=None, sm=None, ec2=None, tagging=None):
        self.clients = {
            "ec2": ec2 or FakeEC2([]),
            "s3": s3,
            "cloudformation": cfn or FakeCfn([]),
            "sagemaker": sm or FakeSageMaker([]),
            "resourcegroupstaggingapi": tagging or FakeTagging([]),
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
    assert janitor.named_for_run(f"cal-{short}-x", RUN)
    assert not janitor.named_for_run(f"console-cal-hp-a-{short}0-addon", RUN)


def test_named_deployment_finds_console_stacks_of_its_fixtures():
    # The bucket prefix differs per deployment; fixture stack names do not.
    short = RUN.rsplit("-", 1)[-1]
    mine = {"run_id": RUN, "deployment": "perf"}
    cfn = FakeCfn(
        [
            _stack(fixtures.stack_name("hp", RUN), mine, 1),
            _stack(f"console-cal-hp-{short}-addon", {}, 1),
        ]
    )
    sess = FakeSession(FakeS3({}), cfn, FakeSageMaker([]))
    janitor.run(sess, "calperf", run_id=RUN, deployment="perf")
    assert cfn.deleted == [
        f"arn:stack/console-cal-hp-{short}-addon",
        f"arn:stack/cal-hp-{short}",
    ]


def test_deployments_sharing_an_account_only_touch_their_own_resources():
    other = "20261201T000000Z-ffffff"
    cfn = FakeCfn(
        [
            _stack("default-old", {"run_id": other}, 48),
            _stack("perf-old", {"run_id": other, "deployment": "perf"}, 48),
            _stack("perf-untagged", {"deployment": "perf"}, 48),
        ]
    )
    sm = FakeSageMaker(
        [
            _cluster("default-cluster", {"run_id": other}, 48),
            _cluster("perf-cluster", {"run_id": other, "deployment": "perf"}, 48),
        ]
    )
    s3 = FakeS3(
        {
            "cal-default": {"tags": {"run_id": other}, "age_h": 48},
            "cal-perf": {"tags": {"run_id": other, "deployment": "perf"}, "age_h": 48},
        }
    )
    perf = janitor.run(FakeSession(s3, cfn, sm), "cal", ttl_hours=24, deployment="perf")
    assert sorted(r["name"] for r in perf["resources"]) == ["cal-perf", "perf-cluster", "perf-old"]
    assert [s["name"] for s in perf["skipped"]] == ["perf-untagged"]

    cfn.deleted.clear()
    sm.deleted.clear()
    default = janitor.run(FakeSession(FakeS3({}), cfn, sm), "cal", ttl_hours=24, dry_run=True)
    names = sorted(r["name"] for r in default["resources"])
    assert names == ["default-cluster", "default-old"]
    assert default["skipped"] == []


def test_handler_passes_its_deployment(monkeypatch):
    import boto3

    s3 = FakeS3({"cal-perf": {"tags": {"run_id": RUN, "deployment": "perf"}, "age_h": 1}})
    monkeypatch.setenv("CAL_RESOURCE_PREFIX", "cal")
    monkeypatch.setattr(boto3, "Session", lambda **kw: FakeSession(s3))
    assert janitor.handler({"run_id": RUN, "dry_run": True}, None)["resources"] == []
    monkeypatch.setenv("CAL_DEPLOYMENT", "perf")
    out = janitor.handler({"run_id": RUN, "dry_run": True}, None)
    assert [r["name"] for r in out["resources"]] == ["cal-perf"]
    with pytest.raises(ValueError, match="deployment"):
        janitor.run(FakeSession(s3), "cal", run_id=RUN, deployment="Perf!")


def _hosting(name, kind, tags, age_h=1):
    key = {
        "ic": ("InferenceComponentName", "InferenceComponentArn"),
        "ep": ("EndpointName", "EndpointArn"),
        "epc": ("EndpointConfigName", "EndpointConfigArn"),
        "model": ("ModelName", "ModelArn"),
    }[kind]
    return {
        key[0]: name,
        key[1]: f"arn:{kind}/{name}",
        "CreationTime": NOW - timedelta(hours=age_h),
        "tags": tags,
    }


def test_gpu_resources_of_the_run_are_removed_in_dependency_order():
    mine = {"run_id": RUN, "deployment": "perf"}
    sm = FakeSageMaker(
        [],
        {
            "list_inference_components": [
                _hosting("ic-a", "ic", mine),
                _hosting("ic-other", "ic", {"run_id": "20261201T000000Z-ffffff"}),
            ],
            "list_endpoints": [_hosting("ep", "ep", mine)],
            "list_endpoint_configs": [_hosting("epc", "epc", mine)],
            "list_models": [_hosting("m", "model", mine), _hosting("m-untagged", "model", {})],
        },
    )
    ec2 = FakeEC2(
        [
            {
                "InstanceId": "i-1",
                "LaunchTime": NOW,
                "Tags": [{"Key": "run_id", "Value": RUN}, {"Key": "deployment", "Value": "perf"}],
            },
            {"InstanceId": "i-2", "LaunchTime": NOW, "Tags": [{"Key": "run_id", "Value": RUN}]},
        ]
    )
    out = janitor.run(FakeSession(FakeS3({}), sm=sm, ec2=ec2), "cal", run_id=RUN, deployment="perf")
    assert ec2.terminated == ["i-1"]  # i-2 belongs to the default deployment
    assert sm.calls == [
        "delete_inference_component:ic-a",
        "delete_endpoint:ep",
        "delete_endpoint_config:epc",
        "delete_model:m",
    ]
    kinds = [r["type"] for r in out["resources"]]
    assert kinds[0] == "ec2-instance" and "sagemaker-endpoint" in kinds


def test_platform_account_cleanup_skips_ec2_sagemaker_and_stacks(monkeypatch):
    import boto3

    ec2 = FakeEC2(
        [{"InstanceId": "i-1", "LaunchTime": NOW, "Tags": [{"Key": "run_id", "Value": RUN}]}]
    )
    session = FakeSession(FakeS3({}), ec2=ec2)
    # #29: the Janitor has no CloudFormation permissions in the platform account.
    session.clients.pop("cloudformation")
    monkeypatch.setattr(boto3, "Session", lambda **kw: session)
    out = janitor.handler({"run_id": RUN}, None)
    assert ec2.terminated == [] and out["resources"] == []


OLD_RUN = "20261101T000000Z-dddddd"  # started long before any TTL
ACCT = "123456789012"
TAGGED = [
    (f"arn:aws:ec2:us-west-2:{ACCT}:volume/vol-1", {"run_id": RUN}),
    (f"arn:aws:ec2:us-west-2:{ACCT}:security-group/sg-1", {"run_id": RUN}),
    (f"arn:aws:logs:us-west-2:{ACCT}:log-group:/aws/eks/cal/cluster", {"run_id": RUN}),
    (f"arn:aws:ec2:us-west-2:{ACCT}:instance/i-1", {"run_id": RUN}),  # planner handles it
    (f"arn:aws:sagemaker:us-west-2:{ACCT}:endpoint/e", {"run_id": RUN}),
    ("arn:aws:s3:::cal-x", {"run_id": RUN}),
    (f"arn:aws:cloudformation:us-west-2:{ACCT}:stack/s/1", {"run_id": RUN}),
    (
        f"arn:aws:ec2:us-west-2:{ACCT}:subnet/subnet-1",
        {"run_id": RUN, "aws:cloudformation:stack-id": "x"},  # goes with its stack
    ),
    (f"arn:aws:ec2:us-west-2:{ACCT}:volume/vol-2", {"run_id": RUN, "deployment": "perf"}),
    (f"arn:aws:ec2:us-west-2:{ACCT}:volume/vol-old", {"run_id": OLD_RUN}),
]


def test_tagged_scan_reports_leftovers_and_keeps_log_groups():
    """#11: everything else tagged for the run is reported, never deleted."""
    leftovers, kept = janitor.scan_tagged(FakeTagging(TAGGED), run_id=RUN)
    assert [(x["type"], x["name"].rsplit(":", 1)[-1]) for x in leftovers] == [
        ("ec2:volume", "volume/vol-1"),
        ("ec2:security-group", "security-group/sg-1"),
    ]
    assert [(k["type"], "ADR 0007" in k["reason"]) for k in kept] == [("logs:log-group", True)]


def test_tagged_scan_sweep_uses_the_run_start_time_and_deployment():
    an_hour_after_run = datetime(2026, 12, 9, 13, 0, tzinfo=UTC)
    leftovers, _ = janitor.scan_tagged(FakeTagging(TAGGED), ttl_hours=24, now=an_hour_after_run)
    assert [x["name"].rsplit("/", 1)[-1] for x in leftovers] == ["vol-old"]
    leftovers, _ = janitor.scan_tagged(FakeTagging(TAGGED), run_id=RUN, deployment="perf")
    assert [x["name"].rsplit("/", 1)[-1] for x in leftovers] == ["vol-2"]


def test_run_includes_scan_and_survives_scan_failure():
    out = janitor.run(FakeSession(FakeS3({}), tagging=FakeTagging(TAGGED)), "cal", run_id=RUN)
    assert len(out["leftovers"]) == 2 and len(out["kept"]) == 1

    class Broken:
        def get_paginator(self, name):
            raise RuntimeError("AccessDenied")

    out = janitor.run(FakeSession(FakeS3({}), tagging=Broken()), "cal", run_id=RUN)
    assert out["leftovers"][0]["type"] == "tagged-scan"
    assert "AccessDenied" in out["leftovers"][0]["reason"]


def test_arn_helpers():
    assert janitor._arn_type("arn:aws:s3:::bucket") == "s3"
    assert janitor._arn_type(f"arn:aws:iam::{ACCT}:role/x") == "iam:role"
    assert janitor.run_id_time(RUN) == datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    assert janitor.run_id_time("nope") is None


def test_cleanup_summary_and_report_show_leftovers(tmp_path):
    from customer_agent_lab.cloud.client import summarize_janitor
    from customer_agent_lab.report import _render_cleanup

    result = janitor.run(FakeSession(FakeS3({}), tagging=FakeTagging(TAGGED)), "cal", run_id=RUN)
    summary = summarize_janitor(result)
    assert "kept as evidence: 1" in summary and "2 leftover(s), check by hand" in summary
    out: list[str] = []
    _render_cleanup(out.append, result)
    text = "\n".join(out)
    assert "### Cleanup" in text and "leftover: tagged for the run" in text
    assert "kept: log group kept as evidence" in text and "Check the account by hand" in text


def test_tagged_scan_skips_deleted_projects_and_keeps_lineage_entities():
    """#65: deleted projects and SageMaker's own lineage entities are not leftovers."""

    class FakeProjects:
        def describe_project(self, ProjectName):
            if ProjectName == "gone":
                return {"ProjectStatus": "DeleteCompleted"}
            if ProjectName == "missing":
                raise RuntimeError("ValidationException: Project missing does not exist")
            return {"ProjectStatus": "CreateCompleted"}

    sm_arn = f"arn:aws:sagemaker:us-west-2:{ACCT}"
    tagged = [
        (f"{sm_arn}:project/gone", {"run_id": RUN}),
        (f"{sm_arn}:project/missing", {"run_id": RUN}),
        (f"{sm_arn}:project/live", {"run_id": RUN}),
        (f"{sm_arn}:context/cal-x-aws-endpoint", {"run_id": RUN}),
        (f"{sm_arn}:action/cal-x-1-aws-endpoint", {"run_id": RUN}),
    ]
    leftovers, kept = janitor.scan_tagged(FakeTagging(tagged), run_id=RUN, sm=FakeProjects())
    assert [x["name"].rsplit(":", 1)[-1] for x in leftovers] == ["project/live"]
    assert [k["type"] for k in kept] == ["sagemaker:context", "sagemaker:action"]
    assert all("no charge" in k["reason"] for k in kept)
