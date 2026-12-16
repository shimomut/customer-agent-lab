"""Service models for APIs the public SDK and CLI do not ship yet (``target.service_models``, #28).

A test points to a model file as service teams provide it,
``<service>-<api-version>.normal.json`` (for example ``sagemaker-2017-07-24.normal.json``;
``<service>`` is the AWS CLI service name), or to a directory that holds such files
and/or the botocore data layout::

    <service>/<api-version>/service-2.json     (one or more per service)
    <service>/<api-version>/paginators-1.json  (optional, and other botocore data files)

Run inputs always hold the botocore layout. The models are copied into the run's
inputs bundle and applied through ``AWS_DATA_PATH``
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
# A model file as service teams provide it, e.g. sagemaker-2017-07-24.normal.json.
_PROVIDED_FILE = re.compile(
    r"^(?P<service>[a-z0-9][a-z0-9-]*)-(?P<version>\d{4}-\d{2}-\d{2})(?:\.normal)?\.json$"
)


class ServiceModelError(ValueError):
    pass


def _model_file(name: str) -> tuple[str, str] | None:
    m = _PROVIDED_FILE.match(name)
    return (m["service"], m["version"]) if m else None


def layout(source: Path) -> dict[str, Path]:
    """The botocore data layout of ``source`` (a provided model file or a directory):
    ``<service>/<api-version>/<file>.json`` to the file it comes from."""
    source = Path(source)
    if source.is_symlink():
        raise ServiceModelError(f"service_models: symlinks are not allowed: {source.name}")
    if source.is_file():
        found = _model_file(source.name)
        if found is None:
            raise ServiceModelError(
                f"service_models: {source.name} is not <service>-<YYYY-MM-DD>.normal.json"
            )
        return {f"{found[0]}/{found[1]}/{MODEL_FILE}": source}
    if not source.is_dir():
        raise ServiceModelError(f"service_models: not found: {source}")
    out: dict[str, Path] = {}
    for path in sorted(source.rglob("*")):
        rel = path.relative_to(source)
        if path.is_symlink():
            raise ServiceModelError(f"service_models: symlinks are not allowed: {rel}")
        if path.is_dir():
            if len(rel.parts) > 2:
                raise ServiceModelError(f"service_models: unexpected directory {rel}")
            continue
        if len(rel.parts) == 1 and (found := _model_file(rel.name)):
            key = f"{found[0]}/{found[1]}/{MODEL_FILE}"
        elif len(rel.parts) == 3:
            key = rel.as_posix()
        else:
            raise ServiceModelError(
                f"service_models: {rel} is neither <service>-<YYYY-MM-DD>.normal.json nor "
                "<service>/<api-version>/<file>.json"
            )
        if key in out:
            raise ServiceModelError(f"service_models: two files for {key}")
        out[key] = path
    return out


def check(source: Path) -> list[dict[str, str]]:
    """Validate the models. Returns one entry per model: service, api_version, sha256 of
    the model file, and the serviceId from its metadata."""
    models: list[dict[str, str]] = []
    total = 0
    for key, path in layout(Path(source)).items():
        service, version, name = key.split("/")
        if not _SERVICE.match(service):
            raise ServiceModelError(f"service_models: invalid service name {service!r}")
        if not _API_VERSION.match(version):
            raise ServiceModelError(
                f"service_models: {service}/{version}: the API version must be YYYY-MM-DD"
            )
        if not _DATA_FILE.match(name):
            raise ServiceModelError(f"service_models: unexpected file {key}")
        data = path.read_bytes()
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ServiceModelError(
                f"service_models: more than {MAX_TOTAL_BYTES // (1024 * 1024)} MB in total"
            )
        try:
            doc = json.loads(data)
        except ValueError as e:
            raise ServiceModelError(f"service_models: {path.name} is not valid JSON: {e}") from e
        if name == MODEL_FILE:
            meta = doc.get("metadata") if isinstance(doc, dict) else None
            if not isinstance(meta, dict) or not meta.get("serviceId"):
                raise ServiceModelError(f"service_models: {path.name} has no metadata.serviceId")
            if not isinstance(doc.get("operations"), dict):
                raise ServiceModelError(f"service_models: {path.name} has no operations")
            if meta.get("apiVersion", version) != version:
                raise ServiceModelError(
                    f"service_models: {path.name} has apiVersion {meta['apiVersion']}, "
                    f"not {version}"
                )
            models.append(
                {
                    "service": service,
                    "api_version": version,
                    "service_id": str(meta["serviceId"]),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    if not models:
        raise ServiceModelError(f"service_models: no model found in {Path(source).name}")
    return models


def write_layout(source: Path, dest: Path) -> list[Path]:
    """Copy ``source`` into ``dest`` in the botocore layout. Returns the files written."""
    check(source)
    written = []
    for key, path in layout(Path(source)).items():
        target = Path(dest) / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        written.append(target)
    return written


def files(source: Path) -> dict[str, bytes]:
    """Every data file in the botocore layout (posix paths) with its content."""
    return {key: path.read_bytes() for key, path in layout(Path(source)).items()}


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
