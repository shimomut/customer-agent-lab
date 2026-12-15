import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from customer_agent_lab import config

REPO_ROOT = Path(__file__).resolve().parents[1]
PRODUCT_DIRS = sorted(p.parent for p in (REPO_ROOT / "products").glob("*/product.yaml"))
CHARTERS = sorted((REPO_ROOT / "products").glob("*/charters/*.yaml"))

SAMPLE_FINDING = {
    "id": "F-001",
    "severity": "high",
    "category": "documentation",
    "title": "Step 3 of the guide does not mention a required permission",
    "goal_impact": "workaround required",
    "steps_to_reproduce": ["Follow steps 1-3 of the guide"],
    "expected": "The bucket is created",
    "actual": "AccessDenied",
    "guide_reference": "Getting started > Step 3",
    "evidence": ["runs/<run_id>/screenshots/step-012.png"],
    "recommendation": "List the required permission in the prerequisites",
    "confidence": "medium",
}


@pytest.mark.parametrize("kind", config.SCHEMA_KINDS)
def test_schemas_are_valid_json_schema(kind):
    schema = json.loads((REPO_ROOT / "schemas" / f"{kind}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)


def _undescribed(node, path):
    """Paths of properties (and $defs) without a description, recursively."""
    missing = []
    if isinstance(node, dict):
        for group in ("properties", "$defs"):
            for name, sub in node.get(group, {}).items():
                here = f"{path}/{group}/{name}"
                if isinstance(sub, dict) and "description" not in sub:
                    missing.append(here)
                missing += _undescribed(sub, here)
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                missing += _undescribed(node[key], f"{path}/{key}")
    return missing


@pytest.mark.parametrize("kind", ["product", "charter"])
def test_every_field_is_described(kind):
    """Users (and their agents) learn the formats from the schema (issue #1)."""
    schema = json.loads((REPO_ROOT / "schemas" / f"{kind}.schema.json").read_text())
    assert _undescribed(schema, "") == []


@pytest.mark.parametrize("path", [*(d / "product.yaml" for d in PRODUCT_DIRS), *CHARTERS])
def test_samples_point_at_their_schema(path):
    kind = "product" if path.name == "product.yaml" else "charter"
    first = path.read_text().splitlines()[0]
    assert first.startswith("# yaml-language-server: $schema=")
    target = (path.parent / first.split("=", 1)[1]).resolve()
    assert target == (REPO_ROOT / "schemas" / f"{kind}.schema.json").resolve()


def test_samples_exist():
    assert PRODUCT_DIRS, "expected at least one sample product"
    assert CHARTERS, "expected at least one sample charter"


@pytest.mark.parametrize("product_dir", PRODUCT_DIRS, ids=lambda p: p.name)
def test_sample_products_validate(product_dir):
    product = config.load_product(product_dir / "product.yaml")
    assert product["id"] == product_dir.name
    assert product["tags"]["product"] == product["id"]


@pytest.mark.parametrize("charter_path", CHARTERS, ids=lambda p: p.stem)
def test_sample_charters_validate(charter_path):
    charter = config.load_charter(charter_path)
    assert charter["id"] == charter_path.stem


def test_sample_finding_validates():
    config.validate("finding", SAMPLE_FINDING)


@pytest.mark.parametrize(
    ("field", "value"),
    [("severity", "urgent"), ("category", "other"), ("id", "1"), ("evidence", [])],
)
def test_finding_rejects_bad_values(field, value):
    bad = copy.deepcopy(SAMPLE_FINDING)
    bad[field] = value
    with pytest.raises(config.ValidationError):
        config.validate("finding", bad)


def test_charter_requires_exit_criteria():
    charter = config.load_charter(CHARTERS[0])
    del charter["exit_criteria"]
    with pytest.raises(config.ValidationError, match="exit_criteria"):
        config.validate("charter", charter)


def test_charter_rejects_unknown_purpose():
    charter = config.load_charter(CHARTERS[0])
    charter["purpose"] = "load-test"
    with pytest.raises(config.ValidationError, match="purpose"):
        config.validate("charter", charter)


def test_product_requires_product_tag():
    product = config.load_product(PRODUCT_DIRS[0] / "product.yaml")
    product["tags"] = {"team": "x"}
    with pytest.raises(config.ValidationError, match="product"):
        config.validate("product", product)


def test_product_rejects_unknown_fields():
    product = config.load_product(PRODUCT_DIRS[0] / "product.yaml")
    product["secret_key"] = "x"
    with pytest.raises(config.ValidationError):
        config.validate("product", product)
