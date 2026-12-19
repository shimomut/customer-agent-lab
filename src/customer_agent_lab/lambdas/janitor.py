"""Janitor (D5): delete resources a test run created. Deterministic; no model involved.

Safety rules (ADR 0006, 0007): a resource is deleted only if it belongs to the run
(``run_id`` tag; for buckets also the run id in a ``<prefix>-`` name; for stacks also the
run's short id in a name with a ``cal`` token, the fixture stack prefix, ADR 0008), or,
in a TTL sweep,
it carries a ``run_id`` tag and is older than the TTL. Buckets must also start with
``<prefix>-``. Untagged resources are reported, never deleted.

Several platform deployments may share a test account. Each one deletes only resources
whose ``deployment`` tag equals its own ``CAL_DEPLOYMENT`` (no tag for the default
deployment), so one deployment's sweep never removes another one's resources.

Order: EC2 instances, SageMaker inference components, endpoints, endpoint configs and
models, HyperPod clusters not owned by a stack, then CloudFormation stacks (deletion is
started, not awaited), then S3 buckets. Resources a CloudFormation stack owns are left to
the stack.

Finally, the Resource Groups Tagging API lists everything else tagged with the run's
``run_id`` (any run older than the TTL in a sweep). Nothing found this way is deleted.
CloudWatch Logs log groups are reported as ``kept`` (evidence for feature teams, ADR 0007),
and the rest as ``leftovers`` to check by hand.

Lambda event: {"run_id": "..."} | {"sweep": true, "ttl_hours": 24}; optional "dry_run",
"region", and "account_id" (a test account listed in CAL_TARGET_ACCOUNTS, whose Janitor
role is assumed; never a role taken from the event).
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from customer_agent_lab.lambdas import endpoints, service_models

RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")
DEPLOYMENT_RE = re.compile(r"^[a-z][a-z0-9]{0,11}$")
DEFAULT_TTL_HOURS = 24


def _bucket_tags(s3: Any, bucket: str) -> dict[str, str]:
    try:
        tag_set = s3.get_bucket_tagging(Bucket=bucket)["TagSet"]
    except Exception as e:  # NoSuchTagSet and friends
        if (
            "NoSuchTagSet" in str(e)
            or getattr(e, "response", {}).get("Error", {}).get("Code") == "NoSuchTagSet"
        ):
            return {}
        raise
    return {t["Key"]: t["Value"] for t in tag_set}


def plan_s3(
    s3: Any,
    prefix: str,
    run_id: str | None = None,
    ttl_hours: float | None = None,
    now: datetime | None = None,
    deployment: str | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Decide which buckets to delete. Returns (delete, skipped) lists of {bucket, reason}."""
    if (run_id is None) == (ttl_hours is None):
        raise ValueError("pass exactly one of run_id or ttl_hours")
    now = now or datetime.now(UTC)
    delete, skipped = [], []
    for b in s3.list_buckets().get("Buckets", []):
        name = b["Name"]
        if not name.startswith(prefix + "-"):
            continue
        tags = _bucket_tags(s3, name)
        if not _ours(tags, deployment):
            continue
        if run_id is not None:
            if tags.get("run_id") == run_id:
                delete.append({"bucket": name, "reason": "run_id tag matches"})
            elif run_id.lower() in name:
                delete.append({"bucket": name, "reason": "run id in name"})
            continue
        created = b["CreationDate"]
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        old = created < now - timedelta(hours=ttl_hours or 0)
        if not old:
            continue
        if "run_id" in tags:
            delete.append(
                {"bucket": name, "reason": f"older than {ttl_hours} h, run {tags['run_id']}"}
            )
        else:
            skipped.append(
                {"bucket": name, "reason": "old but untagged: not deleted, check manually"}
            )
    return delete, skipped


def empty_and_delete_bucket(s3: Any, bucket: str) -> int:
    """Delete all object versions, delete markers, and multipart uploads, then the bucket."""
    removed = 0
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        keys = [
            {"Key": v["Key"], "VersionId": v["VersionId"]}
            for v in page.get("Versions", []) + page.get("DeleteMarkers", [])
        ]
        for i in range(0, len(keys), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys[i : i + 1000], "Quiet": True})
            removed += len(keys[i : i + 1000])
    for page in s3.get_paginator("list_multipart_uploads").paginate(Bucket=bucket):
        for up in page.get("Uploads", []):
            s3.abort_multipart_upload(Bucket=bucket, Key=up["Key"], UploadId=up["UploadId"])
    s3.delete_bucket(Bucket=bucket)
    return removed


def _older(created: datetime, ttl_hours: float, now: datetime) -> bool:
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return created < now - timedelta(hours=ttl_hours)


def _ours(tags: dict[str, str], deployment: str | None) -> bool:
    """Whether a resource belongs to this platform deployment (see module docstring)."""
    return tags.get("deployment", "") == (deployment or "")


def _decide(
    tags: dict[str, str],
    created: datetime,
    run_id: str | None,
    ttl_hours: float | None,
    now,
    deployment: str | None = None,
) -> str | None:
    """Reason to delete, "untagged" to report, or None to leave alone."""
    if not _ours(tags, deployment):
        return None
    if run_id is not None:
        return "run_id tag matches" if tags.get("run_id") == run_id else None
    if not _older(created, ttl_hours or 0, now):
        return None
    if "run_id" in tags:
        return f"older than {ttl_hours} h, run {tags['run_id']}"
    return "untagged"


# Fixture stacks are named ``cal-<fixture>-<run short id>`` in every platform deployment
# (fixtures.py). Unlike the bucket prefix, this does not change per deployment.
FIXTURE_STACK_PREFIX = "cal"


def named_for_run(name: str, run_id: str) -> bool:
    """True if a stack name carries the run: the fixture stack prefix and the run's short
    id as dash-separated tokens (e.g. ``console-cal-hp-a-2026ce-addon``, a stack a product
    console created for a fixture cluster named ``cal-hp-a-2026ce``; ADR 0008)."""
    tokens = name.lower().split("-")
    short = run_id.rsplit("-", 1)[-1]
    return FIXTURE_STACK_PREFIX in tokens[:-1] and short in tokens


def plan_stacks(
    cfn: Any, run_id=None, ttl_hours=None, now=None, deployment=None
) -> tuple[list, list]:
    """Root stacks to delete. In run mode, untagged stacks named for the run come first:
    they were created on top of the run's tagged stacks (e.g. add-ons of a fixture
    cluster) and must go before what they depend on."""
    now = now or datetime.now(UTC)
    delete, skipped, derived = [], [], []
    for page in cfn.get_paginator("describe_stacks").paginate():
        for st in page.get("Stacks", []):
            if st.get("ParentId") or st["StackStatus"] == "DELETE_IN_PROGRESS":
                continue  # nested stacks go with their root
            tags = {t["Key"]: t["Value"] for t in st.get("Tags", [])}
            if tags.get("customer-agent-lab") == "test-account":
                continue  # the test-account stack itself
            reason = _decide(tags, st["CreationTime"], run_id, ttl_hours, now, deployment)
            item = {"name": st["StackName"], "id": st["StackId"]}
            if (
                reason is None
                and run_id is not None
                and "run_id" not in tags
                and named_for_run(st["StackName"], run_id)
            ):
                derived.append({**item, "reason": "run id in name (untagged)"})
            elif reason == "untagged":
                skipped.append({**item, "reason": "untagged: not deleted, check manually"})
            elif reason:
                delete.append({**item, "reason": reason})
    return derived + delete, skipped


def plan_clusters(
    sm: Any, run_id=None, ttl_hours=None, now=None, deployment=None
) -> tuple[list, list]:
    now = now or datetime.now(UTC)
    delete, skipped = [], []
    for page in sm.get_paginator("list_clusters").paginate():
        for c in page.get("ClusterSummaries", []):
            if c["ClusterStatus"] == "Deleting":
                continue
            tag_list = sm.list_tags(ResourceArn=c["ClusterArn"]).get("Tags", [])
            tags = {t["Key"]: t["Value"] for t in tag_list}
            if "aws:cloudformation:stack-id" in tags:
                continue  # owned by a stack; deleted with it
            reason = _decide(tags, c["CreationTime"], run_id, ttl_hours, now, deployment)
            item = {"name": c["ClusterName"], "id": c["ClusterArn"]}
            if reason == "untagged":
                skipped.append({**item, "reason": "untagged: not deleted, check manually"})
            elif reason:
                delete.append({**item, "reason": reason})
    return delete, skipped


def _plan_tagged(items: list[dict], run_id, ttl_hours, now, deployment) -> tuple[list, list]:
    """items: {name, id, created, tags}. Shared decision for the simple resource types."""
    delete, skipped = [], []
    for it in items:
        if "aws:cloudformation:stack-id" in it["tags"]:
            continue  # owned by a stack; deleted with it
        reason = _decide(it["tags"], it["created"], run_id, ttl_hours, now, deployment)
        item = {"name": it["name"], "id": it["id"]}
        if reason == "untagged":
            skipped.append({**item, "reason": "untagged: not deleted, check manually"})
        elif reason:
            delete.append({**item, "reason": reason})
    return delete, skipped


def _sm_tags(sm: Any, arn: str) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in sm.list_tags(ResourceArn=arn).get("Tags", [])}


# (paginator, result key, name key, arn key, skip statuses)
SAGEMAKER_TYPES = {
    "sagemaker-inference-component": (
        "list_inference_components",
        "InferenceComponents",
        "InferenceComponentName",
        "InferenceComponentArn",
        ("Deleting",),
    ),
    "sagemaker-endpoint": (
        "list_endpoints",
        "Endpoints",
        "EndpointName",
        "EndpointArn",
        ("Deleting",),
    ),
    "sagemaker-endpoint-config": (
        "list_endpoint_configs",
        "EndpointConfigs",
        "EndpointConfigName",
        "EndpointConfigArn",
        (),
    ),
    "sagemaker-model": ("list_models", "Models", "ModelName", "ModelArn", ()),
}
SAGEMAKER_DELETE = {
    "sagemaker-inference-component": ("delete_inference_component", "InferenceComponentName"),
    "sagemaker-endpoint": ("delete_endpoint", "EndpointName"),
    "sagemaker-endpoint-config": ("delete_endpoint_config", "EndpointConfigName"),
    "sagemaker-model": ("delete_model", "ModelName"),
}


def plan_sagemaker(
    sm: Any, kind: str, run_id=None, ttl_hours=None, now=None, deployment=None
) -> tuple[list, list]:
    now = now or datetime.now(UTC)
    paginator, key, name_key, arn_key, skip = SAGEMAKER_TYPES[kind]
    items = []
    for page in sm.get_paginator(paginator).paginate():
        for r in page.get(key, []):
            status = r.get("InferenceComponentStatus") or r.get("EndpointStatus")
            if status in skip:
                continue
            items.append(
                {
                    "name": r[name_key],
                    "id": r[arn_key],
                    "created": r["CreationTime"],
                    "tags": _sm_tags(sm, r[arn_key]),
                }
            )
    return _plan_tagged(items, run_id, ttl_hours, now, deployment)


def plan_instances(ec2: Any, run_id=None, ttl_hours=None, now=None, deployment=None):
    """EC2 instances (not terminated). Untagged instances are not listed at all: a test
    account may hold instances that no run created."""
    now = now or datetime.now(UTC)
    filters = [
        {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]},
        {"Name": "tag-key", "Values": ["run_id"]},
    ]
    items = []
    for page in ec2.get_paginator("describe_instances").paginate(Filters=filters):
        for res in page.get("Reservations", []):
            for i in res.get("Instances", []):
                tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
                items.append(
                    {
                        "name": tags.get("Name", i["InstanceId"]),
                        "id": i["InstanceId"],
                        "created": i["LaunchTime"],
                        "tags": tags,
                    }
                )
    return _plan_tagged(items, run_id, ttl_hours, now, deployment)


IC_WAIT_SECONDS = 240


def _wait_gone(sm: Any, names: set[str], sleep=None, clock=None) -> None:
    import time

    sleep, clock = sleep or time.sleep, clock or time.monotonic
    deadline = clock() + IC_WAIT_SECONDS
    while clock() < deadline:
        left = {
            r["InferenceComponentName"]
            for page in sm.get_paginator("list_inference_components").paginate()
            for r in page.get("InferenceComponents", [])
        }
        if not names & left:
            return
        sleep(10)


# ARN "service:resource-type" prefixes the planners above delete (or skip on purpose).
HANDLED_ARN_TYPES = (
    "ec2:instance/",
    "sagemaker:inference-component/",
    "sagemaker:endpoint/",
    "sagemaker:endpoint-config/",
    "sagemaker:model/",
    "sagemaker:cluster/",
    "cloudformation:stack/",
    "s3:",
)
KEPT_ARN_TYPES = {
    "logs:log-group:": "log group kept as evidence (ADR 0007)",
    # SageMaker creates lineage entities for endpoints, projects, and jobs, and copies the
    # resource's tags to them. They cost nothing (#65).
    "sagemaker:context/": "SageMaker lineage entity (created by SageMaker, no charge)",
    "sagemaker:action/": "SageMaker lineage entity (created by SageMaker, no charge)",
    "sagemaker:artifact/": "SageMaker lineage entity (created by SageMaker, no charge)",
    # Finished jobs are records: they cannot be deleted and cost nothing once stopped.
    "sagemaker:training-job/": "training job record (cannot be deleted, no charge when done)",
    "sagemaker:processing-job/": "processing job record (cannot be deleted, no charge when done)",
    "sagemaker:transform-job/": "transform job record (cannot be deleted, no charge when done)",
    "sagemaker:experiment-trial-component/": "SageMaker experiment record of a job (no charge)",
}


def _project_gone(sm: Any, arn: str) -> bool:
    """A deleted SageMaker project stays in the tagging API for a while (#65)."""
    name = arn.rsplit("/", 1)[-1]
    try:
        status = sm.describe_project(ProjectName=name).get("ProjectStatus", "")
    except Exception as e:
        return "does not exist" in str(e) or "not found" in str(e).lower()
    return status in ("DeleteCompleted", "Deleted")


def _service_resource(arn: str) -> str:
    """``service:resource`` of an ARN, e.g. ``ec2:volume/vol-1`` or ``logs:log-group:x``."""
    parts = arn.split(":", 5)
    return f"{parts[2]}:{parts[5]}" if len(parts) == 6 else arn


def _arn_type(arn: str) -> str:
    """Short type for reports, e.g. ``ec2:volume`` or ``logs:log-group``."""
    service, _, resource = _service_resource(arn).partition(":")
    kind = re.split(r"[/:]", resource, maxsplit=1)[0] if re.search(r"[/:]", resource) else ""
    return f"{service}:{kind}" if kind else service


def run_id_time(run_id: str) -> datetime | None:
    try:
        return datetime.strptime(run_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def scan_tagged(
    tagging: Any, run_id=None, ttl_hours=None, now=None, deployment=None, sm: Any = None
) -> tuple[list, list]:
    """Tagged resources the planners do not cover: (leftovers, kept). Never deletes.

    Run mode: resources tagged with this run_id. Sweep: any run_id whose run started
    more than ttl_hours ago (the run id encodes its start time).
    """
    now = now or datetime.now(UTC)
    tag_filter = {"Key": "run_id", **({"Values": [run_id]} if run_id else {})}
    leftovers, kept = [], []
    for page in tagging.get_paginator("get_resources").paginate(TagFilters=[tag_filter]):
        for r in page.get("ResourceTagMappingList", []):
            arn = r["ResourceARN"]
            tags = {t["Key"]: t["Value"] for t in r.get("Tags", [])}
            if not _ours(tags, deployment) or "aws:cloudformation:stack-id" in tags:
                continue  # another deployment's, or deleted with its stack
            service_resource = _service_resource(arn)
            if service_resource.startswith(HANDLED_ARN_TYPES):
                continue
            project = service_resource.startswith("sagemaker:project/")
            if project and sm is not None and _project_gone(sm, arn):
                continue
            if run_id is None:
                started = run_id_time(tags.get("run_id", ""))
                if started is None or not _older(started, ttl_hours or 0, now):
                    continue
            item = {"type": _arn_type(arn), "name": arn, "run_id": tags.get("run_id")}
            reason = next(
                (why for kind, why in KEPT_ARN_TYPES.items() if service_resource.startswith(kind)),
                None,
            )
            if reason:
                kept.append({**item, "reason": reason})
            else:
                leftovers.append(
                    {**item, "reason": "tagged for the run but not deleted: check manually"}
                )
    return leftovers, kept


STACK_SETTLE_SECONDS = 180


def delete_stack(cfn: Any, stack_id: str, sleep=None, clock=None) -> dict[str, str]:
    """Delete a stack once it is stable. Tagging a stack (ADR 0027 attribution) starts a
    stack update, and DeleteStack is refused until that update has finished."""
    import time

    sleep, clock = sleep or time.sleep, clock or time.monotonic
    deadline = clock() + STACK_SETTLE_SECONDS
    while clock() < deadline:
        try:
            status = cfn.describe_stacks(StackName=stack_id)["Stacks"][0]["StackStatus"]
        except Exception:  # let DeleteStack report the problem
            break
        if not status.endswith("_IN_PROGRESS"):
            break
        sleep(5)
    return _started(cfn.delete_stack(StackName=stack_id))


def _started(_response: Any) -> dict[str, str]:
    """Deletion was accepted and runs asynchronously; a later sweep reports what remains."""
    return {"status": "deleting"}


def _execute(items: list[dict], kind: str, dry_run: bool, action) -> list[dict]:
    results = []
    for item in items:
        entry = {"type": kind, **item}
        if dry_run:
            entry["status"] = "would delete"
        else:
            try:
                entry.update(action(item))
            except Exception as e:  # report and continue with the rest
                entry["status"] = f"error: {type(e).__name__}: {e}"
        results.append(entry)
    return results


TAG_BATCH = 20  # TagResources takes at most 20 ARNs per call
# Sweeps attribute runs that started up to this long before the TTL (late events, ADR 0027).
SWEEP_LOOKBACK_EXTRA_HOURS = 24


def _chunks(items: list[str], n: int) -> list[list[str]]:
    return [items[i : i + n] for i in range(0, len(items), n)]


def _role_of_session(arn: str) -> str:
    """``x-customer`` from ``arn:aws:sts::1:assumed-role/x-customer/cal-...``."""
    return arn.split(":assumed-role/", 1)[-1].split("/", 1)[0]


def attribute_runs(
    session: Any,
    region: str | None,
    run_id: str | None,
    ttl_hours: float | None,
    now: datetime,
    customer_roles: set[str] | None,
    sleep: Any = None,
) -> dict[str, Any]:
    """Runs' write events from CloudTrail (the run's region and us-east-1, where IAM is
    logged) -> {run_id: Attribution} (ADR 0027). Run mode: that run only. Sweep: every
    run whose session belongs to one of ``customer_roles`` (this deployment's), else none."""
    from customer_agent_lab.lambdas import attribution

    if run_id is not None:
        started = run_id_time(run_id) or now
        start, end = attribution.window(started, now)
        wanted: set[str] | None = {run_id}
    else:
        if not customer_roles:
            return {}
        start = now - timedelta(hours=(ttl_hours or 0) + SWEEP_LOOKBACK_EXTRA_HOURS)
        end, wanted = now, None
    regions = list(dict.fromkeys([region or "us-east-1", "us-east-1"]))
    events: list[dict[str, Any]] = []
    truncated: list[bool] = []
    for r in regions:
        ct = session.client("cloudtrail", region_name=r)
        kw: dict[str, Any] = {"sleep": sleep} if sleep is not None else {}
        events += list(attribution.lookup_write_events(ct, start, end, truncated=truncated, **kw))
    if customer_roles is not None:
        # Run sessions of this deployment's customer role, and events of roles they made.
        allowed = [
            e
            for e in events
            if attribution.run_of(e) is None
            or _role_of_session(e.get("userIdentity", {}).get("arn", "")) in customer_roles
        ]
        events = allowed
    found = attribution.attribute(events, wanted)
    if truncated:
        for att in found.values():
            att.unresolved.append(
                {"event": "(CloudTrail lookup stopped early; the next sweep reads the rest)"}
            )
    return found


# Tagging errors that mean the resource no longer exists.
_GONE = re.compile(r"does not exist|not found|NotFound|NoSuch", re.I)


def tag_attributed(
    tagging: Any, attributions: dict[str, Any], deployment: str | None, dry_run: bool
) -> list[dict[str, Any]]:
    """Tag what runs created with their run_id, so the planners below find it. Never
    re-tags a resource of another run or another deployment."""
    report: list[dict[str, Any]] = []
    for run_id, att in attributions.items():
        arns = [a for a in att.arns if ":iam::" not in a]  # roles are deleted directly
        current: dict[str, dict[str, str]] = {}
        for chunk in _chunks(arns, 100):
            try:
                page = tagging.get_resources(ResourceARNList=chunk)
            except Exception:  # a type the tagging API does not know; tag_resources reports it
                continue
            for r in page.get("ResourceTagMappingList", []):
                current[r["ResourceARN"]] = {t["Key"]: t["Value"] for t in r.get("Tags", [])}
        to_tag: list[str] = []
        for arn in arns:
            tags = current.get(arn, {})
            entry = {"run_id": run_id, "arn": arn, "event": att.arns[arn]}
            if tags.get("run_id") == run_id:
                entry["status"] = "already tagged"
            elif tags.get("run_id") or tags.get("deployment", deployment) != deployment:
                entry["status"] = "skipped: tagged for another run or deployment"
            else:
                entry["status"] = "would tag" if dry_run else "tagged"
                to_tag.append(arn)
            report.append(entry)
        if dry_run:
            continue
        tags = {"run_id": run_id, **({"deployment": deployment} if deployment else {})}
        failed: dict[str, Any] = {}
        for chunk in _chunks(to_tag, TAG_BATCH):
            try:
                failed.update(
                    tagging.tag_resources(ResourceARNList=chunk, Tags=tags).get(
                        "FailedResourcesMap", {}
                    )
                )
            except Exception as e:
                failed.update({a: {"ErrorMessage": str(e)} for a in chunk})
        for entry in report:
            if entry["arn"] in failed and entry["run_id"] == run_id:
                why = failed[entry["arn"]].get("ErrorMessage", "")
                code = failed[entry["arn"]].get("ErrorCode", "")
                if _GONE.search(f"{code} {why}"):
                    entry["status"] = "gone: already deleted"  # usually by the run itself
                else:
                    entry["status"] = f"could not tag: {why}"[:300]
    return report


def delete_role(iam: Any, name: str) -> dict[str, str]:
    """Delete an IAM role the run created: detach and delete its policies first. A role
    the run already deleted is reported as gone."""
    try:
        iam.get_role(RoleName=name)
    except Exception as e:
        if _GONE.search(f"{type(e).__name__} {e}"):
            return {"status": "gone: already deleted"}
        raise
    for page in iam.get_paginator("list_attached_role_policies").paginate(RoleName=name):
        for p in page.get("AttachedPolicies", []):
            iam.detach_role_policy(RoleName=name, PolicyArn=p["PolicyArn"])
    for page in iam.get_paginator("list_role_policies").paginate(RoleName=name):
        for policy in page.get("PolicyNames", []):
            iam.delete_role_policy(RoleName=name, PolicyName=policy)
    for page in iam.get_paginator("list_instance_profiles_for_role").paginate(RoleName=name):
        for ip in page.get("InstanceProfiles", []):
            iam.remove_role_from_instance_profile(
                InstanceProfileName=ip["InstanceProfileName"], RoleName=name
            )
    iam.delete_role(RoleName=name)
    return {"status": "deleted"}


def run(
    session: Any,
    prefix: str | None,
    run_id: str | None = None,
    ttl_hours: float | None = None,
    dry_run: bool = False,
    region: str | None = None,
    types: tuple[str, ...] = (
        "ec2-instance",
        *SAGEMAKER_TYPES,
        "sagemaker-cluster",
        "cloudformation-stack",
        "s3-bucket",
        "tagged-scan",
        "attribution",
    ),
    deployment: str | None = None,
    customer_roles: set[str] | None = None,
) -> dict[str, Any]:
    if (run_id is None) == (ttl_hours is None):
        raise ValueError("pass exactly one of run_id or ttl_hours")
    if run_id is not None and not RUN_ID_RE.match(run_id):
        raise ValueError("invalid run_id")
    if prefix is not None and not re.match(r"^[a-z][a-z0-9]{0,15}$", prefix):
        raise ValueError("invalid prefix")
    if deployment and not DEPLOYMENT_RE.match(deployment):
        raise ValueError("invalid deployment")
    kw = {"region_name": region} if region else {}
    results: list[dict] = []
    skipped: list[dict] = []
    now = datetime.now(UTC)

    # ADR 0027: what the run created without tags, from CloudTrail; tagged before planning.
    attributions: dict[str, Any] = {}
    attributed: list[dict] = []
    unattributed: list[dict] = []
    if "attribution" in types:
        try:
            attributions = attribute_runs(session, region, run_id, ttl_hours, now, customer_roles)
            attributed = tag_attributed(
                session.client("resourcegroupstaggingapi", **kw),
                attributions,
                deployment,
                dry_run,
            )
            unattributed = [
                {"run_id": rid, **u} for rid, att in attributions.items() for u in att.unresolved
            ]
        except Exception as e:  # best effort: tag-based cleanup still runs
            attributed = [{"arn": "-", "status": f"attribution failed: {type(e).__name__}: {e}"}]

    if "ec2-instance" in types:
        ec2 = session.client("ec2", **kw)
        d, sk = plan_instances(ec2, run_id, ttl_hours, deployment=deployment)
        results += _execute(
            d,
            "ec2-instance",
            dry_run,
            lambda i: (ec2.terminate_instances(InstanceIds=[i["id"]]), {"status": "terminating"})[
                1
            ],
        )
        skipped += [{"type": "ec2-instance", **x} for x in sk]

    sm = session.client("sagemaker", **kw)
    for kind in SAGEMAKER_TYPES:
        if kind not in types:
            continue
        method, param = SAGEMAKER_DELETE[kind]
        d, sk = plan_sagemaker(sm, kind, run_id, ttl_hours, deployment=deployment)

        def delete(i: dict, method: str = method, param: str = param) -> dict:
            return _started(getattr(sm, method)(**{param: i["name"]}))

        results += _execute(d, kind, dry_run, delete)
        skipped += [{"type": kind, **x} for x in sk]
        if kind == "sagemaker-inference-component" and d and not dry_run:
            # An endpoint cannot be deleted while it still has inference components.
            _wait_gone(sm, {i["name"] for i in d})

    if "sagemaker-cluster" in types:
        d, sk = plan_clusters(sm, run_id, ttl_hours, deployment=deployment)
        results += _execute(
            d,
            "sagemaker-cluster",
            dry_run,
            lambda i: _started(sm.delete_cluster(ClusterName=i["name"])),
        )
        skipped += [{"type": "sagemaker-cluster", **x} for x in sk]

    if "cloudformation-stack" in types:
        cfn = session.client("cloudformation", **kw)
        d, sk = plan_stacks(cfn, run_id, ttl_hours, deployment=deployment)
        results += _execute(
            d,
            "cloudformation-stack",
            dry_run,
            lambda i: delete_stack(cfn, i["id"]),
        )
        skipped += [{"type": "cloudformation-stack", **x} for x in sk]

    if "s3-bucket" in types and prefix:
        s3 = session.client("s3")
        d, sk = plan_s3(s3, prefix, run_id=run_id, ttl_hours=ttl_hours, deployment=deployment)

        def delete_bucket(item: dict) -> dict:
            loc = s3.get_bucket_location(Bucket=item["name"]).get("LocationConstraint")
            regional = session.client("s3", region_name=loc or "us-east-1")
            return {
                "status": "deleted",
                "objects_removed": empty_and_delete_bucket(regional, item["name"]),
            }

        results += _execute(
            [{"name": x["bucket"], "reason": x["reason"]} for x in d],
            "s3-bucket",
            dry_run,
            delete_bucket,
        )
        skipped += [{"type": "s3-bucket", "name": x["bucket"], "reason": x["reason"]} for x in sk]

    # IAM roles the run created, after the resources that may use them.
    roles = [
        (rid, arn)
        for rid, att in attributions.items()
        if run_id is not None or _older(run_id_time(rid) or now, ttl_hours or 0, now)
        for arn in sorted(att.roles)
    ]
    if roles:
        iam = session.client("iam")
        results += _execute(
            [
                {"name": arn.rsplit("/", 1)[-1], "arn": arn, "reason": f"created by run {rid}"}
                for rid, arn in roles
            ],
            "iam-role",
            dry_run,
            lambda i: delete_role(iam, i["name"]),
        )

    leftovers: list[dict] = []
    kept: list[dict] = []
    if "tagged-scan" in types:
        try:
            leftovers, kept = scan_tagged(
                session.client("resourcegroupstaggingapi", **kw),
                run_id,
                ttl_hours,
                deployment=deployment,
                sm=sm,
            )
        except Exception as e:  # discovery is best effort; deletions above already ran
            leftovers = [{"type": "tagged-scan", "name": "-", "reason": f"scan failed: {e}"}]

    return {
        "mode": "run" if run_id else "sweep",
        "run_id": run_id,
        "ttl_hours": ttl_hours,
        "prefix": prefix,
        "deployment": deployment,
        "region": region,
        "dry_run": dry_run,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "resources": results,
        "skipped": skipped,
        "leftovers": leftovers,
        "kept": kept,
        "attributed": attributed,
        "unattributed_creates": unattributed,
    }


def _load_run_models(boto3: Any, session: Any, run_id: str) -> None:
    """Load the run's target.service_models (#28) from its inputs in the platform bucket,
    so the Janitor can delete resources of a service the SDK does not ship yet. The keys
    come from the run's sources.json, under the run's own prefix only."""
    if not RUN_ID_RE.match(run_id):
        raise ValueError("invalid run_id")
    bucket = os.environ["CAL_BUCKET"]
    prefix = f"runs/{run_id}/inputs/"
    s3 = boto3.client("s3")
    sources = json.loads(s3.get_object(Bucket=bucket, Key=prefix + "sources.json")["Body"].read())
    models = f"{service_models.BUNDLE_DIR}/"
    keys = [
        f["path"][len(models) :]
        for f in sources.get("files", [])
        if f.get("path", "").startswith(models) and not f["path"].endswith("/")
    ]
    dest = service_models.fetch(
        s3, bucket, prefix + models, keys, Path(f"/tmp/cal-models/{run_id}")
    )
    service_models.add_to_session(session, dest)


def _target_session(boto3: Any, account_id: str | None) -> Any:
    if not account_id:
        return boto3.Session()
    targets = json.loads(os.environ.get("CAL_TARGET_ACCOUNTS") or "{}")
    role_arn = targets.get(str(account_id))
    if not role_arn:
        raise ValueError("account_id is not a configured test account")
    creds = boto3.client("sts").assume_role(
        RoleArn=role_arn, RoleSessionName="cal-janitor", DurationSeconds=900
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )


# In the platform account itself (same-account mode, ADR 0006) only these types are
# cleaned; it may hold unrelated EC2 and SageMaker resources with their own run_id tags.
# No stacks: the customer role there creates only <prefix>-* buckets, fixtures need a
# test account, and the Janitor has no CloudFormation permissions there (#29).
PLATFORM_ACCOUNT_TYPES = ("s3-bucket", "tagged-scan")


def _customer_roles(account_id: str) -> set[str] | None:
    """The customer role of this deployment's test-account stack: the Janitor role there is
    ``<NamePrefix>-janitor``, the customer role ``<NamePrefix>-customer`` (ADR 0007)."""
    targets = json.loads(os.environ.get("CAL_TARGET_ACCOUNTS") or "{}")
    name = str(targets.get(str(account_id), "")).rsplit("/", 1)[-1]
    if not name.endswith("-janitor"):
        return None
    return {name[: -len("janitor")] + "customer"}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    prefix = os.environ.get("CAL_RESOURCE_PREFIX") or None
    deployment = os.environ.get("CAL_DEPLOYMENT") or None
    dry_run = bool(event.get("dry_run", False))
    region = event.get("region") or os.environ.get("AWS_REGION")
    session = _target_session(boto3, event.get("account_id"))
    if event.get("service_models") and event.get("run_id"):
        _load_run_models(boto3, session, str(event["run_id"]))
    session = endpoints.wrap(session, endpoints.check(event.get("endpoint_overrides")))
    kw: dict[str, Any] = {"dry_run": dry_run, "region": region, "deployment": deployment}
    if not event.get("account_id"):
        kw["types"] = PLATFORM_ACCOUNT_TYPES
    else:
        kw["customer_roles"] = _customer_roles(event["account_id"])
    if event.get("sweep"):
        ttl = float(event.get("ttl_hours", DEFAULT_TTL_HOURS))
        return run(session, prefix, ttl_hours=ttl, **kw)
    return run(session, prefix, run_id=event.get("run_id"), **kw)
