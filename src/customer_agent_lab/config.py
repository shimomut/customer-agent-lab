"""Load and validate settings (lab.yaml), manifests, and reports against JSON Schema."""

from __future__ import annotations

import json
import os
from functools import cache
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

# yaml and jsonschema are imported where they are used: the CLI imports this module on
# every TAB completion (#46), so it stays light.
if TYPE_CHECKING:
    from jsonschema import Draft202012Validator

SchemaKind = Literal["lab", "finding", "manifest", "report", "aggregate", "review"]
SCHEMA_KINDS: tuple[SchemaKind, ...] = (
    "lab",
    "finding",
    "manifest",
    "report",
    "aggregate",
    "review",
)


class ValidationError(ValueError):
    """Raised when a document does not match its schema."""

    def __init__(self, kind: str, source: str, errors: list[str]) -> None:
        self.kind = kind
        self.source = source
        self.errors = errors
        super().__init__(f"invalid {kind} ({source}):\n  " + "\n  ".join(errors))


def _schema_dir() -> Path:
    # Installed wheel: schemas are force-included into the package.
    packaged = resources.files("customer_agent_lab") / "schemas"
    if packaged.is_dir():
        return Path(str(packaged))
    # Source checkout / editable install: repository-root schemas/.
    return Path(__file__).resolve().parents[2] / "schemas"


def schema_path(kind: SchemaKind) -> Path:
    return _schema_dir() / f"{kind}.schema.json"


def load_schema(kind: SchemaKind) -> dict[str, Any]:
    return json.loads(schema_path(kind).read_text(encoding="utf-8"))


@cache
def _validator(kind: SchemaKind) -> Draft202012Validator:
    from jsonschema import Draft202012Validator, FormatChecker

    schema = load_schema(kind)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _path(parts: Any) -> str:
    return "/".join(str(p) for p in parts)


def validate(kind: SchemaKind, data: Any, source: str = "<data>") -> None:
    """Validate ``data`` against the schema for ``kind``; raise ValidationError on failure."""
    errors = sorted(_validator(kind).iter_errors(data), key=lambda e: _path(e.absolute_path))
    if errors:
        messages = [f"{_path(e.absolute_path) or '<root>'}: {e.message}" for e in errors]
        raise ValidationError(kind, source, messages)


def load(kind: SchemaKind, path: str | Path) -> dict[str, Any]:
    """Read a YAML (or JSON) file, validate it, and return the parsed document."""
    import yaml

    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    validate(kind, data, source=str(path))
    return data


def run_tags(product: dict[str, Any], run_id: str) -> dict[str, str]:
    """Tags for every resource a run creates (D12). A named platform deployment
    (``CAL_DEPLOYMENT``) adds ``deployment`` so its Janitor can tell its runs apart."""
    tags = {**product["tags"], "run_id": run_id}
    if deployment := os.environ.get("CAL_DEPLOYMENT"):
        tags["deployment"] = deployment
    return tags
