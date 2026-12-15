"""Janitor (D5): delete resources a test run created. Deterministic; no model involved.

Safety rules (ADR 0006, 0007): a resource is deleted only if it belongs to the run
(``run_id`` tag; for buckets also the run id in a ``<prefix>-`` name; for stacks also the
run's short id in a name with a ``<prefix>`` token, ADR 0008), or, in a TTL sweep,
it carries a ``run_id`` tag and is older than the TTL. Buckets must also start with
``<prefix>-``. Untagged resources are reported, never deleted.

Order: HyperPod clusters not owned by a stack, then CloudFormation stacks (deletion is
started, not awaited), then S3 buckets.

Lambda event: {"run_id": "..."} | {"sweep": true, "ttl_hours": 24}; optional "dry_run",
"region", and "account_id" (a test account listed in CAL_TARGET_ACCOUNTS, whose Janitor
role is assumed; never a role taken from the event).
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

RUN_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")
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


def _decide(
    tags: dict[str, str], created: datetime, run_id: str | None, ttl_hours: float | None, now
) -> str | None:
    """Reason to delete, "untagged" to report, or None to leave alone."""
    if run_id is not None:
        return "run_id tag matches" if tags.get("run_id") == run_id else None
    if not _older(created, ttl_hours or 0, now):
        return None
    if "run_id" in tags:
        return f"older than {ttl_hours} h, run {tags['run_id']}"
    return "untagged"


def named_for_run(name: str, prefix: str | None, run_id: str) -> bool:
    """True if a stack name carries the run: ``<prefix>-`` and the run's short id as a
    dash-separated token (e.g. ``console-cal-hp-a-2026ce-addon``, a stack a product
    console created for a fixture cluster named ``cal-hp-a-2026ce``; ADR 0008)."""
    if not prefix:
        return False
    tokens = name.lower().split("-")
    short = run_id.rsplit("-", 1)[-1]
    return prefix in tokens[:-1] and short in tokens


def plan_stacks(
    cfn: Any, run_id=None, ttl_hours=None, now=None, prefix: str | None = None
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
            reason = _decide(tags, st["CreationTime"], run_id, ttl_hours, now)
            item = {"name": st["StackName"], "id": st["StackId"]}
            if (
                reason is None
                and run_id is not None
                and "run_id" not in tags
                and named_for_run(st["StackName"], prefix, run_id)
            ):
                derived.append({**item, "reason": "run id in name (untagged)"})
            elif reason == "untagged":
                skipped.append({**item, "reason": "untagged: not deleted, check manually"})
            elif reason:
                delete.append({**item, "reason": reason})
    return derived + delete, skipped


def plan_clusters(sm: Any, run_id=None, ttl_hours=None, now=None) -> tuple[list, list]:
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
            reason = _decide(tags, c["CreationTime"], run_id, ttl_hours, now)
            item = {"name": c["ClusterName"], "id": c["ClusterArn"]}
            if reason == "untagged":
                skipped.append({**item, "reason": "untagged: not deleted, check manually"})
            elif reason:
                delete.append({**item, "reason": reason})
    return delete, skipped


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


def run(
    session: Any,
    prefix: str | None,
    run_id: str | None = None,
    ttl_hours: float | None = None,
    dry_run: bool = False,
    region: str | None = None,
    types: tuple[str, ...] = ("sagemaker-cluster", "cloudformation-stack", "s3-bucket"),
) -> dict[str, Any]:
    if (run_id is None) == (ttl_hours is None):
        raise ValueError("pass exactly one of run_id or ttl_hours")
    if run_id is not None and not RUN_ID_RE.match(run_id):
        raise ValueError("invalid run_id")
    if prefix is not None and not re.match(r"^[a-z][a-z0-9]{0,15}$", prefix):
        raise ValueError("invalid prefix")
    kw = {"region_name": region} if region else {}
    results: list[dict] = []
    skipped: list[dict] = []

    if "sagemaker-cluster" in types:
        sm = session.client("sagemaker", **kw)
        d, sk = plan_clusters(sm, run_id, ttl_hours)
        results += _execute(
            d,
            "sagemaker-cluster",
            dry_run,
            lambda i: _started(sm.delete_cluster(ClusterName=i["name"])),
        )
        skipped += [{"type": "sagemaker-cluster", **x} for x in sk]

    if "cloudformation-stack" in types:
        cfn = session.client("cloudformation", **kw)
        d, sk = plan_stacks(cfn, run_id, ttl_hours, prefix=prefix)
        results += _execute(
            d,
            "cloudformation-stack",
            dry_run,
            lambda i: _started(cfn.delete_stack(StackName=i["id"])),
        )
        skipped += [{"type": "cloudformation-stack", **x} for x in sk]

    if "s3-bucket" in types and prefix:
        s3 = session.client("s3")
        d, sk = plan_s3(s3, prefix, run_id=run_id, ttl_hours=ttl_hours)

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

    return {
        "mode": "run" if run_id else "sweep",
        "run_id": run_id,
        "ttl_hours": ttl_hours,
        "prefix": prefix,
        "region": region,
        "dry_run": dry_run,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "resources": results,
        "skipped": skipped,
    }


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


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    prefix = os.environ.get("CAL_RESOURCE_PREFIX") or None
    dry_run = bool(event.get("dry_run", False))
    region = event.get("region") or os.environ.get("AWS_REGION")
    session = _target_session(boto3, event.get("account_id"))
    if event.get("sweep"):
        ttl = float(event.get("ttl_hours", DEFAULT_TTL_HOURS))
        return run(session, prefix, ttl_hours=ttl, dry_run=dry_run, region=region)
    return run(session, prefix, run_id=event.get("run_id"), dry_run=dry_run, region=region)
