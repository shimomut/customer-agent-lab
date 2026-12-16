"""Service models for APIs the public SDK and CLI do not ship yet (``target.service_models``, #28).

A test can point to a directory in the botocore data layout::

    <service>/<api-version>/service-2.json     (required, one or more per service)
    <service>/<api-version>/paginators-1.json  (optional, and other botocore data files)

The models are copied into the run's inputs bundle and applied through ``AWS_DATA_PATH``
to the agent's ``aws`` CLI and fault scripts, and through the botocore loader's search
path to the harness's boto3 clients in the test account (fixtures, Janitor). Platform
clients never load them. Reports name only the services and API versions.

Standard library and boto3 only (ADR 0006): the Janitor Lambda imports this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

DATA_PATH_ENV = "AWS_DATA_PATH"
BUNDLE_DIR = "service_models"  # in a run's inputs (lab.BUNDLE_SERVICE_MODELS)
MODEL_FILE = "service-2.json"
MAX_TOTAL_BYTES = 64 * 1024 * 1024
_SERVICE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_API_VERSION = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATA_FILE = re.compile(r"^[a-z0-9-]+-\d+\.json$")  # service-2.json, paginators-1.json, ...


class ServiceModelError(ValueError):
    pass


def check(directory: Path) -> list[dict[str, str]]:
    """Validate the layout. Returns one entry per model: service, api_version, sha256 of
    its service-2.json, and the serviceId from its metadata."""
    directory = Path(directory)
    if not directory.is_dir():
        raise ServiceModelError(f"service_models: not a directory: {directory}")
    models: list[dict[str, str]] = []
    total = 0
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(directory)
        if path.is_symlink():
            raise ServiceModelError(f"service_models: symlinks are not allowed: {rel}")
        if path.is_dir():
            if len(rel.parts) > 2:
                raise ServiceModelError(f"service_models: unexpected directory {rel}")
            continue
        if len(rel.parts) != 3:
            raise ServiceModelError(
                f"service_models: {rel} is not <service>/<api-version>/<file>.json"
            )
        service, version, name = rel.parts
        if not _SERVICE.match(service):
            raise ServiceModelError(f"service_models: invalid service name {service!r}")
        if not _API_VERSION.match(version):
            raise ServiceModelError(
                f"service_models: {service}/{version}: the API version must be YYYY-MM-DD"
            )
        if not _DATA_FILE.match(name):
            raise ServiceModelError(f"service_models: unexpected file {rel}")
        data = path.read_bytes()
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ServiceModelError(
                f"service_models: more than {MAX_TOTAL_BYTES // (1024 * 1024)} MB in total"
            )
        try:
            doc = json.loads(data)
        except ValueError as e:
            raise ServiceModelError(f"service_models: {rel} is not valid JSON: {e}") from e
        if name == MODEL_FILE:
            meta = doc.get("metadata") if isinstance(doc, dict) else None
            if not isinstance(meta, dict) or not meta.get("serviceId"):
                raise ServiceModelError(f"service_models: {rel} has no metadata.serviceId")
            if not isinstance(doc.get("operations"), dict):
                raise ServiceModelError(f"service_models: {rel} has no operations")
            models.append(
                {
                    "service": service,
                    "api_version": version,
                    "service_id": str(meta["serviceId"]),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    if not models:
        raise ServiceModelError(f"service_models: no <service>/<api-version>/{MODEL_FILE} found")
    return models


def files(directory: Path) -> dict[str, bytes]:
    """Every data file, keyed by its path relative to ``directory`` (posix)."""
    directory = Path(directory)
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*.json"))
        if p.is_file()
    }


def add_to_session(session: Any, directory: str | Path) -> Any:
    """Make a boto3 session's clients load models from ``directory`` first."""
    loader = session._session.get_component("data_loader")
    path = str(directory)
    if path not in loader.search_paths:
        loader.search_paths.insert(0, path)
    return session


def fetch(s3: Any, bucket: str, prefix: str, keys: list[str], dest: Path) -> Path:
    """Download model files ``prefix + key`` into ``dest`` (for the Janitor Lambda)."""
    for key in keys:
        rel = Path(key)
        if rel.is_absolute() or ".." in rel.parts or len(rel.parts) != 3:
            raise ServiceModelError(f"service_models: unexpected key {key!r}")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        s3.download_file(bucket, prefix + key, str(target))
    check(dest)
    return dest
