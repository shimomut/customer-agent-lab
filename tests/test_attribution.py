"""CloudTrail attribution of what a run created (ADR 0027). No AWS calls: fakes only."""

import json
from datetime import UTC, datetime

from customer_agent_lab.lambdas import attribution, janitor

RUN = "20261209T120000Z-abc123"
OTHER = "20261209T110000Z-def456"
ACCT = "111122223333"
CUSTOMER = f"arn:aws:sts::{ACCT}:assumed-role/cal-test-customer/cal-{RUN}"


def ev(name, arn=CUSTOMER, response=None, issuer=None, eid=None, **extra):
    identity = {"type": "AssumedRole", "arn": arn, "accountId": ACCT}
    if issuer:
        identity["sessionContext"] = {"sessionIssuer": {"type": "Role", "arn": issuer}}
    return {
        "eventID": eid or f"{name}-{arn[-6:]}-{json.dumps(response, sort_keys=True)[:40]}",
        "eventName": name,
        "eventSource": "x.amazonaws.com",
        "eventTime": "2026-12-09T12:05:00Z",
        "awsRegion": "us-west-2",
        "recipientAccountId": ACCT,
        "userIdentity": identity,
        "responseElements": response,
        **extra,
    }


def sm_arn(kind, name):
    return f"arn:aws:sagemaker:us-west-2:{ACCT}:{kind}/{name}"


def test_session_names_carry_the_run_id():
    assert attribution.run_of(ev("CreateX")) == RUN
    assert (
        attribution.run_of(ev("CreateX", arn=f"arn:aws:sts::{ACCT}:assumed-role/r/other")) is None
    )
    assert attribution.run_of({"userIdentity": {"type": "AWSService"}}) is None


def test_created_arns_take_only_the_created_resource():
    job = sm_arn("training-job", "j")
    response = {"TrainingJobArn": job, "RoleArn": f"arn:aws:iam::{ACCT}:role/exec"}
    assert attribution.created_arns(ev("CreateTrainingJob", response=response)) == [job]
    nodegroup = {
        "nodegroup": {
            "nodegroupArn": f"arn:aws:eks:us-west-2:{ACCT}:nodegroup/c/n/1",
            "clusterArn": f"arn:aws:eks:us-west-2:{ACCT}:cluster/c",  # the parent: never
            "nodeRole": f"arn:aws:iam::{ACCT}:role/node",
        }
    }
    assert attribution.created_arns(ev("CreateNodegroup", response=nodegroup)) == [
        f"arn:aws:eks:us-west-2:{ACCT}:nodegroup/c/n/1"
    ]
    role = {"role": {"arn": f"arn:aws:iam::{ACCT}:role/mine", "roleName": "mine"}}
    assert attribution.created_arns(ev("CreateRole", response=role)) == [
        f"arn:aws:iam::{ACCT}:role/mine"
    ]
    stack = {"stackId": f"arn:aws:cloudformation:us-west-2:{ACCT}:stack/s/1"}
    assert attribution.created_arns(ev("CreateStack", response=stack)) == [stack["stackId"]]
    tracking = {"TrackingServerArn": sm_arn("mlflow-tracking-server", "t")}
    assert attribution.created_arns(ev("CreateMlflowTrackingServer", response=tracking)) == [
        tracking["TrackingServerArn"]
    ]


def test_created_arns_of_instances_and_buckets():
    run = ev("RunInstances", response={"instancesSet": {"items": [{"instanceId": "i-1"}]}})
    assert attribution.created_arns(run) == [f"arn:aws:ec2:us-west-2:{ACCT}:instance/i-1"]
    bucket = ev("CreateBucket", requestParameters={"bucketName": "b"})
    assert attribution.created_arns(bucket) == ["arn:aws:s3:::b"]


def test_attribute_follows_roles_the_run_created():
    role = f"arn:aws:iam::{ACCT}:role/mine"
    via_role = f"arn:aws:sts::{ACCT}:assumed-role/mine/botocore-session-1"
    events = [
        # The service-role call comes first in the list: attribution iterates.
        ev(
            "CreateEndpoint",
            arn=via_role,
            issuer=role,
            response={"EndpointArn": sm_arn("endpoint", "e")},
        ),
        ev("CreateRole", response={"role": {"arn": role}}),
        ev(
            "CreateModel",
            arn=f"arn:aws:sts::{ACCT}:assumed-role/x/cal-{OTHER}",
            response={"ModelArn": sm_arn("model", "theirs")},
        ),
        ev(
            "CreateModel",
            response={"ModelArn": sm_arn("model", "failed")},
            errorCode="ValidationException",
        ),
        ev("CreateSecurityGroup", response={"groupId": "sg-1"}),
        ev("UpdateEndpoint", response={"EndpointArn": sm_arn("endpoint", "e")}),
    ]
    out = attribution.attribute(events, {RUN})
    assert set(out) == {RUN}
    att = out[RUN]
    assert att.roles == {role}
    assert att.arns == {role: "CreateRole", sm_arn("endpoint", "e"): "CreateEndpoint"}
    assert [u["event"] for u in att.unresolved] == ["CreateSecurityGroup"]
    assert att.events == 4  # failed calls do not count
    everyone = attribution.attribute(events)
    assert set(everyone) == {RUN, OTHER}


class FakeCloudTrail:
    def __init__(self, events, page=2):
        self.events, self.page, self.calls = events, page, []

    def lookup_events(self, **kw):
        self.calls.append(kw)
        start = int(kw.get("NextToken", 0))
        chunk = self.events[start : start + self.page]
        out = {"Events": [{"CloudTrailEvent": json.dumps(e)} for e in chunk]}
        if start + self.page < len(self.events):
            out["NextToken"] = str(start + self.page)
        return out


def test_lookup_pages_and_paces_requests():
    ct = FakeCloudTrail([ev("CreateA", eid="1"), ev("CreateB", eid="2"), ev("CreateC", eid="3")])
    slept = []
    t = datetime(2026, 12, 9, tzinfo=UTC)
    got = list(attribution.lookup_write_events(ct, t, t, sleep=slept.append))
    assert [e["eventName"] for e in got] == ["CreateA", "CreateB", "CreateC"]
    assert slept == [attribution.LOOKUP_INTERVAL_SECONDS]
    assert ct.calls[0]["LookupAttributes"] == [
        {"AttributeKey": "ReadOnly", "AttributeValue": "false"}
    ]


class FakeTagging:
    def __init__(self, tags):
        self.tags = tags  # arn -> tags
        self.tagged = []

    def get_resources(self, ResourceARNList):
        return {
            "ResourceTagMappingList": [
                {
                    "ResourceARN": a,
                    "Tags": [{"Key": k, "Value": v} for k, v in self.tags[a].items()],
                }
                for a in ResourceARNList
                if a in self.tags
            ]
        }

    def tag_resources(self, ResourceARNList, Tags):
        self.tagged.append((list(ResourceARNList), Tags))
        failed = {a: {"ErrorMessage": "unsupported"} for a in ResourceARNList if "unsupported" in a}
        return {"FailedResourcesMap": failed}


def _att(arns, roles=()):
    a = attribution.Attribution(RUN)
    a.arns = {arn: "CreateX" for arn in arns}
    a.roles = set(roles)
    return a


def test_tagging_never_takes_over_other_runs_or_deployments():
    mine, theirs, other_dep = sm_arn("model", "m"), sm_arn("model", "t"), sm_arn("model", "d")
    done, bad = sm_arn("model", "done"), sm_arn("unsupported", "u")
    role = f"arn:aws:iam::{ACCT}:role/r"
    tagging = FakeTagging(
        {
            mine: {},
            theirs: {"run_id": OTHER},
            other_dep: {"deployment": "perf"},
            done: {"run_id": RUN},
        }
    )
    report = janitor.tag_attributed(
        tagging, {RUN: _att([mine, theirs, other_dep, done, bad, role], [role])}, None, False
    )
    status = {r["arn"]: r["status"] for r in report}
    assert status[mine] == "tagged" and status[done] == "already tagged"
    assert status[theirs].startswith("skipped") and status[other_dep].startswith("skipped")
    assert status[bad] == "could not tag: unsupported"
    assert role not in status  # roles are deleted directly, not tagged
    assert tagging.tagged == [([mine, bad], {"run_id": RUN})]


def test_tagging_dry_run_tags_nothing():
    tagging = FakeTagging({})
    report = janitor.tag_attributed(tagging, {RUN: _att([sm_arn("model", "m")])}, "perf", True)
    assert report[0]["status"] == "would tag" and tagging.tagged == []


class FakeIAM:
    def __init__(self):
        self.calls = []

    def get_paginator(self, name):
        data = {
            "list_attached_role_policies": {"AttachedPolicies": [{"PolicyArn": "arn:p"}]},
            "list_role_policies": {"PolicyNames": ["inline"]},
            "list_instance_profiles_for_role": {
                "InstanceProfiles": [{"InstanceProfileName": "ip"}]
            },
        }[name]

        class P:
            def paginate(self, **kw):
                yield data

        return P()

    def __getattr__(self, name):
        return lambda **kw: self.calls.append((name, kw))


def test_delete_role_detaches_first():
    iam = FakeIAM()
    assert janitor.delete_role(iam, "r") == {"status": "deleted"}
    assert [c[0] for c in iam.calls] == [
        "get_role",
        "detach_role_policy",
        "delete_role_policy",
        "remove_role_from_instance_profile",
        "delete_role",
    ]


class Session:
    def __init__(self, events):
        self.ct = FakeCloudTrail(events, page=50)
        self.tagging = FakeTagging({})
        self.iam = FakeIAM()
        self.regions = []

    def client(self, name, region_name=None):
        if name == "cloudtrail":
            self.regions.append(region_name)
            return self.ct if region_name == "us-west-2" else FakeCloudTrail([])
        return {"resourcegroupstaggingapi": self.tagging, "iam": self.iam, "sagemaker": None}[name]


def test_run_tags_and_deletes_what_the_run_created():
    role = f"arn:aws:iam::{ACCT}:role/mine"
    events = [
        ev("CreateRole", response={"role": {"arn": role}}),
        ev("CreateModel", response={"ModelArn": sm_arn("model", "m")}),
    ]
    s = Session(events)
    out = janitor.run(s, "cal", run_id=RUN, region="us-west-2", types=("attribution",))
    assert s.regions == ["us-west-2", "us-east-1"]  # IAM events are in us-east-1
    assert [a["arn"] for a in out["attributed"]] == [sm_arn("model", "m")]
    assert out["resources"] == [
        {
            "type": "iam-role",
            "name": "mine",
            "arn": role,
            "reason": f"created by run {RUN}",
            "status": "deleted",
        }
    ]


def test_sweep_attributes_only_this_deployments_customer_role():
    theirs = f"arn:aws:sts::{ACCT}:assumed-role/cal-perf-customer/cal-{OTHER}"
    events = [
        ev("CreateModel", response={"ModelArn": sm_arn("model", "m")}),
        ev("CreateModel", arn=theirs, response={"ModelArn": sm_arn("model", "t")}),
    ]
    s = Session(events)
    out = janitor.run(
        s,
        "cal",
        ttl_hours=0,
        region="us-west-2",
        types=("attribution",),
        customer_roles={"cal-test-customer"},
    )
    assert [a["arn"] for a in out["attributed"]] == [sm_arn("model", "m")]
    # Without knowing its customer role, a sweep attributes nothing.
    s = Session(events)
    out = janitor.run(s, "cal", ttl_hours=0, region="us-west-2", types=("attribution",))
    assert out["attributed"] == [] and s.regions == []


def test_customer_role_comes_from_the_janitor_role(monkeypatch):
    targets = {ACCT: f"arn:aws:iam::{ACCT}:role/customer-agent-lab-test-account-janitor"}
    monkeypatch.setenv("CAL_TARGET_ACCOUNTS", json.dumps(targets))
    assert janitor._customer_roles(ACCT) == {"customer-agent-lab-test-account-customer"}
    assert janitor._customer_roles("123456789012") is None


def test_attribution_failure_does_not_stop_cleanup():
    class Broken(Session):
        def client(self, name, region_name=None):
            if name == "cloudtrail":
                raise RuntimeError("AccessDenied")
            return super().client(name, region_name)

    out = janitor.run(Broken([]), "cal", run_id=RUN, types=("attribution",))
    assert "attribution failed" in out["attributed"][0]["status"]


def test_lookup_stops_after_max_pages():
    ct = FakeCloudTrail([ev("CreateA", eid=str(i)) for i in range(5)], page=1)
    truncated = []
    t = datetime(2026, 12, 9, tzinfo=UTC)
    got = list(
        attribution.lookup_write_events(
            ct, t, t, sleep=lambda s: None, max_pages=2, truncated=truncated
        )
    )
    assert len(got) == 2 and truncated == [True]


def test_sign_in_urls_and_tokens_are_not_creates():
    """First cloud run: CreatePresignedDomainUrl was listed as an unattributed create."""
    from customer_agent_lab.lambdas.attribution import NOT_CREATES

    for name in ("CreatePresignedDomainUrl", "CreatePresignedMlflowAppUrl", "CreateToken"):
        assert NOT_CREATES.search(name)
    for name in ("CreateDomain", "CreateTrainingJob", "CreateSessionPolicy"):
        assert not NOT_CREATES.search(name)


def test_a_resource_the_run_already_deleted_is_reported_as_gone():
    """First cloud run: the agent deleted its ECR repository before the Janitor ran."""
    from customer_agent_lab.lambdas.attribution import Attribution
    from customer_agent_lab.lambdas.janitor import tag_attributed

    arn = "arn:aws:ecr:us-west-2:123456789012:repository/cal-x"

    class Tagging:
        def get_resources(self, ResourceARNList):
            return {"ResourceTagMappingList": []}

        def tag_resources(self, ResourceARNList, Tags):
            msg = "The repository with name 'cal-x' does not exist in the registry"
            return {
                "FailedResourcesMap": {
                    arn: {"ErrorCode": "InvalidParameterException", "ErrorMessage": msg}
                }
            }

    att = Attribution("r1")
    att.arns[arn] = "CreateRepository"
    [entry] = tag_attributed(Tagging(), {"r1": att}, None, dry_run=False)
    assert entry["status"] == "gone: already deleted"


def test_sqs_queue_arn_comes_from_its_name():
    from customer_agent_lab.lambdas.attribution import created_arns

    event = {
        "eventName": "CreateQueue",
        "awsRegion": "us-west-2",
        "recipientAccountId": "123456789012",
        "requestParameters": {"queueName": "cal-q"},
        "responseElements": {"queueUrl": "https://sqs.us-west-2.amazonaws.com/123456789012/cal-q"},
    }
    assert created_arns(event) == ["arn:aws:sqs:us-west-2:123456789012:cal-q"]


def test_a_stack_being_updated_by_tagging_is_deleted_after_the_update():
    """First cloud run: DeleteStack right after tagging failed (UPDATE_*_IN_PROGRESS)."""
    from customer_agent_lab.lambdas.janitor import delete_stack

    class Cfn:
        def __init__(self):
            self.statuses = [
                "UPDATE_IN_PROGRESS",
                "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
                "UPDATE_COMPLETE",
            ]
            self.deleted = []

        def describe_stacks(self, StackName):
            return {"Stacks": [{"StackStatus": self.statuses.pop(0)}]}

        def delete_stack(self, StackName):
            self.deleted.append(StackName)

    cfn, t = Cfn(), [0.0]
    out = delete_stack(cfn, "s1", sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    assert out == {"status": "deleting"} and cfn.deleted == ["s1"] and t[0] == 10


def test_findings_of_the_byoc_cloud_run():
    """Second cloud run: log streams, finished job records, and a role the run deleted."""
    from customer_agent_lab.lambdas.attribution import NOT_CREATES
    from customer_agent_lab.lambdas.janitor import KEPT_ARN_TYPES, delete_role

    assert NOT_CREATES.search("CreateLogStream") and not NOT_CREATES.search("CreateLogGroup")
    assert "sagemaker:training-job/" in KEPT_ARN_TYPES

    class Iam:
        def get_role(self, RoleName):
            raise type("NoSuchEntityException", (Exception,), {})(f"{RoleName} cannot be found")

    assert delete_role(Iam(), "cal-x") == {"status": "gone: already deleted"}
