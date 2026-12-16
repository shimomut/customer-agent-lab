"""Copy directory trees between the local filesystem and the platform S3 bucket."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any


def upload_dir(s3: Any, local: Path, bucket: str, prefix: str) -> int:
    """Upload every file under ``local`` to ``s3://bucket/prefix/...``. Returns file count."""
    count = 0
    for path in sorted(p for p in local.rglob("*") if p.is_file()):
        key = str(PurePosixPath(prefix) / path.relative_to(local).as_posix())
        s3.upload_file(str(path), bucket, key)
        count += 1
    return count


def download_dir(
    s3: Any, bucket: str, prefix: str, local: Path, exclude: frozenset[str] = frozenset()
) -> int:
    """Download every object under ``s3://bucket/prefix/`` into ``local``, except the
    relative paths in ``exclude``. Returns file count."""
    prefix = prefix.rstrip("/") + "/"
    count = 0
    paginator = s3.get_paginator("list_objects_v2")
    root = local.resolve()
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(prefix) :]
            if not rel or rel.endswith("/") or rel in exclude:
                continue
            target = (local / rel).resolve()
            if root not in target.parents:
                raise ValueError(f"refusing to write outside {local}: {obj['Key']}")
            target.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, obj["Key"], str(target))
            count += 1
    return count
