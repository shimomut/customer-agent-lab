import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from customer_agent_lab import config, lab

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_FILES = sorted((REPO_ROOT / "products").rglob("lab.yaml"))
SAMPLE_TESTS = [f.parent for f in SAMPLE_FILES if lab.load(f.parent).is_test]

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


def test_every_field_is_described():
    """Users (and their agents) learn the format from the schema (issue #1)."""
    schema = json.loads((REPO_ROOT / "schemas" / "lab.schema.json").read_text())
    assert _undescribed(schema, "") == []


@pytest.mark.parametrize("path", SAMPLE_FILES, ids=lambda p: str(p.parent.name))
def test_samples_point_at_the_schema(path):
    first = path.read_text().splitlines()[0]
    assert first.startswith("# yaml-language-server: $schema=")
    target = (path.parent / first.split("=", 1)[1]).resolve()
    assert target == (REPO_ROOT / "schemas" / "lab.schema.json").resolve()


def test_samples_exist():
    assert SAMPLE_TESTS, "expected at least one sample test"


@pytest.mark.parametrize("test_dir", SAMPLE_TESTS, ids=lambda p: p.name)
def test_sample_tests_validate(test_dir):
    settings = lab.test_settings(lab.load(test_dir))
    assert settings["name"] == test_dir.name
    assert settings["tags"]["product"] == "example"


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


def _sample():
    return lab.test_settings(lab.load(SAMPLE_TESTS[0]))


def test_charter_requires_exit_criteria():
    settings = _sample()
    del settings["charter"]["exit_criteria"]
    with pytest.raises(config.ValidationError, match="exit_criteria"):
        config.validate("lab", settings)


def test_charter_rejects_unknown_purpose():
    settings = _sample()
    settings["charter"]["purpose"] = "load-test"
    with pytest.raises(config.ValidationError, match="purpose"):
        config.validate("lab", settings)


def test_requires_product_tag():
    settings = _sample()
    settings["tags"] = {"team": "x"}
    with pytest.raises(config.ValidationError, match="product"):
        config.validate("lab", settings)


def test_rejects_unknown_fields():
    settings = _sample()
    settings["secret_key"] = "x"
    with pytest.raises(config.ValidationError):
        config.validate("lab", settings)
