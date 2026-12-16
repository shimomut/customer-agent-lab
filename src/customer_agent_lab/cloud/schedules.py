"""Scheduled cloud runs (ADR 0014): create, list, show, and delete schedules.

A schedule is an EventBridge Scheduler schedule in the platform's schedule group. It
starts the platform's ``ScheduledRun`` state machine with ``{"schedule": "<name>"}``.
The test's inputs bundle, taken when the schedule is created, and its run options live in
``s3://<bucket>/schedules/<name>/``. Recent runs are recorded under
``schedules/<name>/runs/``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3

from customer_agent_lab.cloud.s3sync import upload_dir

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
MIN_RATE_HOURS = 6
MAX_RUNS_PER_DAY = 4
DEFAULT_DAYS = 30
MAX_DAYS = 90
MAX_SCHEDULES = 10

_RATE = re.compile(r"^rate\((\d+) (minute|minutes|hour|hours|day|days)\)$")
_CRON = re.compile(r"^cron\((.+)\)$")
_AT = re.compile(r"^at\(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\)$")


class ScheduleError(ValueError):
    pass


def check_expression(expression: str) -> None:
    """At most MAX_RUNS_PER_DAY runs per day (ADR 0014). Raises ScheduleError."""
    expression = expression.strip()
    if _AT.match(expression):
        return  # one run
    if m := _RATE.match(expression):
        n, unit = int(m.group(1)), m.group(2)
        hours = n / 60 if unit.startswith("minute") else n if unit.startswith("hour") else n * 24
        if hours < MIN_RATE_HOURS:
            raise ScheduleError(f"rate() must be {MIN_RATE_HOURS} hours or longer")
        return
    if m := _CRON.match(expression):
        fields = m.group(1).split()
        if len(fields) != 6:
            raise ScheduleError("cron() needs 6 fields: minutes hours day month weekday year")
        minutes, hours = fields[0], fields[1]
        if not minutes.isdigit():
            raise ScheduleError("cron() minutes must be one number")
        values = hours.split(",")
        if not all(v.isdigit() for v in values):
            raise ScheduleError("cron() hours must be numbers (no *, /, or ranges)")
        if len(values) > MAX_RUNS_PER_DAY:
            raise ScheduleError(f"cron() may run at most {MAX_RUNS_PER_DAY} times a day")
        return
    raise ScheduleError("expression must be rate(...), cron(...), or at(...)")


def check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise ScheduleError(f"schedule name must match {NAME_RE.pattern}")
    return name


def default_name(test_name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", test_name.lower()).strip("-")[:48]
    return check_name(slug or "test")


def _require(platform: Any) -> None:
    if not (platform.state_machine_arn and platform.schedule_group and platform.scheduler_role):
        raise ScheduleError("the platform stack has no scheduled runs (redeploy with ADR 0014)")


def _delete_prefix(s3: Any, bucket: str, prefix: str) -> None:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
        if keys:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys, "Quiet": True})


def create(
    session: boto3.Session,
    platform: Any,
    name: str,
    bundle_dir: Path,
    expression: str,
    *,
    meta: dict[str, Any],
    days: int = DEFAULT_DAYS,
    timezone: str | None = None,
    replace: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Upload the bundle and its run options, then create (or replace) the schedule."""
    _require(platform)
    check_name(name)
    check_expression(expression)
    if not 1 <= days <= MAX_DAYS:
        raise ScheduleError(f"--days must be between 1 and {MAX_DAYS}")
    sched = session.client("scheduler")
    existing = {s["Name"] for s in list_schedules(session, platform)}
    if name in existing and not replace:
        raise ScheduleError(f"schedule {name} exists; pass --replace to update it")
    if name not in existing and len(existing) >= MAX_SCHEDULES:
        raise ScheduleError(f"at most {MAX_SCHEDULES} schedules per platform (ADR 0014)")

    s3 = session.client("s3")
    prefix = f"schedules/{name}"
    _delete_prefix(s3, platform.bucket, f"{prefix}/inputs/")
    n = upload_dir(s3, bundle_dir, platform.bucket, f"{prefix}/inputs")
    now = now or datetime.now(UTC)
    record = {
        **meta,
        "name": name,
        "expression": expression,
        "timezone": timezone,
        "created_at": now.isoformat(timespec="seconds"),
    }
    s3.put_object(
        Bucket=platform.bucket,
        Key=f"{prefix}/schedule.json",
        Body=json.dumps(record, indent=2).encode(),
        ContentType="application/json",
    )
    request: dict[str, Any] = {
        "Name": name,
        "GroupName": platform.schedule_group,
        "ScheduleExpression": expression,
        "EndDate": now + timedelta(days=days),
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "State": "ENABLED",
        "Description": f"customer-agent-lab scheduled run of {meta.get('test', {}).get('name')}",
        "Target": {
            "Arn": platform.state_machine_arn,
            "RoleArn": platform.scheduler_role,
            "Input": json.dumps({"schedule": name}),
            "RetryPolicy": {"MaximumRetryAttempts": 0},
        },
    }
    if timezone:
        request["ScheduleExpressionTimezone"] = timezone
    (sched.update_schedule if name in existing else sched.create_schedule)(**request)
    return {"name": name, "files": n, "end_date": request["EndDate"].isoformat()}


def list_schedules(session: boto3.Session, platform: Any) -> list[dict[str, Any]]:
    _require(platform)
    sched = session.client("scheduler")
    out = []
    for page in sched.get_paginator("list_schedules").paginate(GroupName=platform.schedule_group):
        out += page.get("Schedules", [])
    return out


def show(session: boto3.Session, platform: Any, name: str, recent: int = 10) -> dict[str, Any]:
    _require(platform)
    check_name(name)
    sched = session.client("scheduler").get_schedule(Name=name, GroupName=platform.schedule_group)
    s3 = session.client("s3")
    prefix = f"schedules/{name}/runs/"
    keys: list[str] = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=platform.bucket, Prefix=prefix):
        keys += [o["Key"] for o in page.get("Contents", [])]
    runs = [
        json.loads(s3.get_object(Bucket=platform.bucket, Key=k)["Body"].read())
        for k in sorted(keys)[-recent:]
    ]
    return {
        "name": name,
        "expression": sched.get("ScheduleExpression"),
        "timezone": sched.get("ScheduleExpressionTimezone"),
        "state": sched.get("State"),
        "end_date": str(sched.get("EndDate")),
        "runs": runs,
    }


def delete(session: boto3.Session, platform: Any, name: str) -> None:
    """Delete the schedule. Its inputs and run records stay in S3 (runs are evidence)."""
    _require(platform)
    check_name(name)
    session.client("scheduler").delete_schedule(Name=name, GroupName=platform.schedule_group)
