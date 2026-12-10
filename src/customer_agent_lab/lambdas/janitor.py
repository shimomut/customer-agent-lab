"""Janitor (D5): delete resources a test run created. Deterministic; no model involved.

Safety rules (ADR 0006): a resource is deleted only if its name starts with
``<prefix>-`` AND it belongs to the run (``run_id`` tag, or the run id in its name) — or,
in a TTL sweep, it carries a ``run_id`` tag and is older than the TTL. Untagged prefixed
resources are reported, never deleted by a sweep.

Lambda event: {"run_id": "..."} | {"sweep": true, "ttl_hours": 24}, optional "dry_run".
"""

from __future__ import annotations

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


def run(
    session: Any,
    prefix: str,
    run_id: str | None = None,
    ttl_hours: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if run_id is not None and not RUN_ID_RE.match(run_id):
        raise ValueError("invalid run_id")
    if not re.match(r"^[a-z][a-z0-9]{0,15}$", prefix):
        raise ValueError("invalid prefix")
    s3 = session.client("s3")
    delete, skipped = plan_s3(s3, prefix, run_id=run_id, ttl_hours=ttl_hours)
    results = []
    for item in delete:
        entry = {**item, "type": "s3-bucket"}
        if dry_run:
            entry["status"] = "would delete"
        else:
            try:
                region = s3.get_bucket_location(Bucket=item["bucket"]).get("LocationConstraint")
                regional = session.client("s3", region_name=region or "us-east-1")
                entry["objects_removed"] = empty_and_delete_bucket(regional, item["bucket"])
                entry["status"] = "deleted"
            except Exception as e:  # report and continue with the rest
                entry["status"] = f"error: {type(e).__name__}: {e}"
        results.append(entry)
    return {
        "mode": "run" if run_id else "sweep",
        "run_id": run_id,
        "ttl_hours": ttl_hours,
        "prefix": prefix,
        "dry_run": dry_run,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "resources": results,
        "skipped": [{**s, "type": "s3-bucket"} for s in skipped],
    }


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    import boto3

    prefix = os.environ["CAL_RESOURCE_PREFIX"]
    dry_run = bool(event.get("dry_run", False))
    if event.get("sweep"):
        ttl = float(event.get("ttl_hours", DEFAULT_TTL_HOURS))
        return run(boto3.Session(), prefix, ttl_hours=ttl, dry_run=dry_run)
    return run(boto3.Session(), prefix, run_id=event.get("run_id"), dry_run=dry_run)
