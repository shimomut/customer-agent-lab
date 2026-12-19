"""Find what a run created from CloudTrail, without relying on create-time tags (ADR 0027).

Customers often create resources through flows that have no tag fields (console wizards,
one-click setup). The harness lets them, and attributes resources after the fact:

- A run acts through role sessions named ``cal-<run_id>`` (the customer role, and the
  console sign-in). Every write event of such a session belongs to the run.
- Roles the run created (``CreateRole``) act for the run too: events whose session issuer
  is such a role belong to it as well, transitively.
- From those events, create calls name the resources: ARNs in ``responseElements`` and
  the event's ``resources``, and instance IDs of ``RunInstances``.

The Janitor tags what it finds with the run's ``run_id``, so its tag-based planners delete
it, and deletes IAM roles the run created itself. Events of roles that existed before the
run (a shared execution role a service assumes) cannot be tied to one run and are not
attributed; resources that services create on their own are left to their parents.

CloudTrail delivers events in about 5 minutes on average, without a guarantee, so the TTL
sweep attributes again over a longer window. Standard library and boto3 only (ADR 0006).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

SESSION_RE = re.compile(r":assumed-role/[^/]+/cal-([0-9]{8}T[0-9]{6}Z-[0-9a-f]{6})$")
ARN_RE = re.compile(r"^arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:[0-9]{12}:.+")
# Event names of calls that create something. Others (updates, deletes) name nothing new.
CREATE_PREFIXES = ("Create", "Run", "Allocate", "Copy", "Import", "Register", "Request")
# Calls named like creates that leave nothing behind: sign-in URLs, tokens, sessions.
# Log streams belong to log groups, which are kept as evidence (ADR 0007).
NOT_CREATES = re.compile(r"Presigned|^Create(Token|Session|AuthToken|OAuth2Token|LogStream)$")
LOOKUP_INTERVAL_SECONDS = 0.5  # LookupEvents allows 2 requests per second per region
# Pages read per region and call (50 events each), so the Janitor stays within its Lambda
# timeout in a busy account; a sweep reads the rest later.
MAX_PAGES = 300


# How far before the run id's time a run's sessions may act (fixtures, sign-in).
LEAD_MINUTES = 10


@dataclass
class Attribution:
    """What one run did and created, per CloudTrail."""

    run_id: str
    events: int = 0
    roles: set[str] = field(default_factory=set)  # IAM role ARNs the run created
    arns: dict[str, str] = field(default_factory=dict)  # resource ARN -> creating event
    unresolved: list[dict[str, str]] = field(default_factory=list)  # creates without an ARN


def lookup_write_events(
    cloudtrail: Any,
    start: datetime,
    end: datetime,
    sleep: Callable[[float], None] = time.sleep,
    max_pages: int = MAX_PAGES,
    truncated: list[bool] | None = None,
) -> Iterator[dict[str, Any]]:
    """Write management events between start and end, parsed (``CloudTrailEvent``),
    newest first. Stops after ``max_pages`` and appends True to ``truncated``."""
    start = min(start, end)  # a run id with a clock ahead of CloudTrail's
    kw: dict[str, Any] = {
        "LookupAttributes": [{"AttributeKey": "ReadOnly", "AttributeValue": "false"}],
        "StartTime": start,
        "EndTime": end,
        "MaxResults": 50,
    }
    for _ in range(max_pages):
        page = cloudtrail.lookup_events(**kw)
        for e in page.get("Events", []):
            try:
                yield json.loads(e["CloudTrailEvent"])
            except (KeyError, ValueError):
                continue
        token = page.get("NextToken")
        if not token:
            return
        kw["NextToken"] = token
        sleep(LOOKUP_INTERVAL_SECONDS)
    if truncated is not None:
        truncated.append(True)


def run_of(event: dict[str, Any]) -> str | None:
    """The run id of the session that made the event, if it is a run session."""
    m = SESSION_RE.search(event.get("userIdentity", {}).get("arn", ""))
    return m.group(1) if m else None


def _issuer(event: dict[str, Any]) -> str:
    return (
        event.get("userIdentity", {})
        .get("sessionContext", {})
        .get("sessionIssuer", {})
        .get("arn", "")
    )


def _noun(event_name: str) -> str:
    """``trainingjob`` from ``CreateTrainingJob``."""
    for p in CREATE_PREFIXES:
        if event_name.startswith(p):
            return event_name[len(p) :].lower()
    return event_name.lower()


def _key_noun(key: str) -> str:
    k = key.lower()
    for suffix in ("arn", "id"):
        if k.endswith(suffix):
            return k[: -len(suffix)]
    return k


def _named(value: Any, noun: str, path: tuple[str, ...] = ()) -> Iterator[str]:
    """ARNs in a response whose key names the created thing: ``TrainingJobArn`` for
    CreateTrainingJob, ``role.arn`` for CreateRole, ``StackId`` for CreateStack. Other
    ARNs in a response (a parent cluster, a role passed in) are never taken."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _named(v, noun, (*path, k))
    elif isinstance(value, list):
        for v in value:
            yield from _named(v, noun, path)
    elif isinstance(value, str) and ARN_RE.match(value) and path:
        last = path[-1].lower()
        # {"role": {"arn": ...}}: a bare arn/id key is named by its parent key.
        nouns = [path[-2].lower()] if last in ("arn", "id") and len(path) > 1 else []
        nouns.append(_key_noun(last))
        if any(n and len(n) >= 3 and (n == noun or noun.endswith(n)) for n in nouns):
            yield value


def created_arns(event: dict[str, Any]) -> list[str]:
    """ARNs of what a create event made. EC2 instances, S3 buckets, and SQS queues, whose
    create responses carry no ARN, are built from their IDs and names."""
    name = event.get("eventName", "")
    response = event.get("responseElements") or {}
    found = list(_named(response, _noun(name)))
    region = event.get("awsRegion", "")
    account = event.get("recipientAccountId") or event.get("userIdentity", {}).get("accountId", "")
    if name == "RunInstances":
        items = response.get("instancesSet", {}).get("items", [])
        found += [
            f"arn:aws:ec2:{region}:{account}:instance/{i['instanceId']}"
            for i in items
            if i.get("instanceId")
        ]
    if name == "CreateBucket":
        bucket = (event.get("requestParameters") or {}).get("bucketName")
        if bucket:
            found.append(f"arn:aws:s3:::{bucket}")
    if name == "CreateQueue":  # the response has the queue URL only
        queue = (event.get("requestParameters") or {}).get("queueName")
        if queue:
            found.append(f"arn:aws:sqs:{region}:{account}:{queue}")
    return list(dict.fromkeys(found))


def attribute(events: Iterable[dict[str, Any]], run_ids: set[str] | None = None) -> dict:
    """Attribute write events to runs. ``run_ids`` limits it to those runs (run mode);
    None attributes every run seen (sweep). Returns {run_id: Attribution}."""
    events = [e for e in events if not e.get("errorCode")]
    out: dict[str, Attribution] = {}
    owner: dict[str, str] = {}  # event id -> run id
    role_run: dict[str, str] = {}  # created role ARN -> run id
    changed = True
    while changed:  # roles the run created act for it too, transitively
        changed = False
        for e in events:
            eid = e.get("eventID", id(e))
            if eid in owner:
                continue
            run_id = run_of(e) or role_run.get(_issuer(e))
            if run_id is None or (run_ids is not None and run_id not in run_ids):
                continue
            owner[eid] = run_id
            changed = True
            att = out.setdefault(run_id, Attribution(run_id))
            att.events += 1
            name = e.get("eventName", "")
            if not name.startswith(CREATE_PREFIXES) or NOT_CREATES.search(name):
                continue
            arns = created_arns(e)
            for arn in arns:
                att.arns.setdefault(arn, name)
                if name == "CreateRole" and ":role/" in arn:
                    att.roles.add(arn)
                    role_run[arn] = run_id
            if not arns and name.startswith(("Create", "Run", "Allocate")):
                source, at = e.get("eventSource", ""), e.get("eventTime", "")
                att.unresolved.append({"event": name, "source": source, "at": at})
    return out


def window(run_id_time: datetime, now: datetime) -> tuple[datetime, datetime]:
    return run_id_time - timedelta(minutes=LEAD_MINUTES), now
