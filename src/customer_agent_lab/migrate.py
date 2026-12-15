"""Convert an old product directory (product.yaml + charters/) to lab.yaml files (ADR 0013).

- ``<product_dir>/lab.yaml`` gets what the charters share: product name, guide, target,
  budget, tags, model, evidence, workspace, working method, and product-wide references.
- Each ``charters/<id>.yaml`` becomes ``<product_dir>/<id>/lab.yaml`` with the charter,
  its budget overrides, its rubric, and the fixtures and faults it used (defined means
  used, so their definitions move into the test).
- Files found by convention before (``rubrics/``, ``references/``, ``agent_method.md``)
  become explicit paths. Nothing is deleted; remove product.yaml and charters/ yourself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from customer_agent_lab import lab

HEADER = (
    "# yaml-language-server: $schema={schema}\n"
    "# Converted from {source} by `customer-agent-lab migrate` (ADR 0013).\n"
)


class MigrateError(ValueError):
    pass


def _read(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise MigrateError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict):
        raise MigrateError(f"{path} is not a mapping")
    return data


def shared_settings(product_dir: Path, product: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"product": product["name"]}
    for key in ("guide", "target", "allowed_domains", "budget", "tags", "model", "evidence"):
        if key in product:
            out[key] = product[key]
    if "max_turns_per_run" in out.get("budget", {}):
        out["budget"] = dict(out["budget"])
        out["budget"]["max_turns"] = out["budget"].pop("max_turns_per_run")
    if (product_dir / "agent_method.md").is_file():
        out["working_method"] = "agent_method.md"
    if product.get("workspace"):
        out["workspace"] = product["workspace"]
    if refs := product.get("judge_references"):
        out["references"] = [f"references/{r}" for r in refs]
    return out


def test_settings(
    product_dir: Path, product: dict[str, Any], charter: dict[str, Any]
) -> dict[str, Any]:
    """The test's own lab.yaml; paths are relative to <product_dir>/<id>/."""
    up = "../"
    out: dict[str, Any] = {}
    keys = ("purpose", "persona", "goal", "value_to_verify", "focus", "rough_flow")
    out["charter"] = {
        k: charter[k] for k in (*keys, "constraints", "exit_criteria") if k in charter
    }
    if budget := charter.get("budget"):
        out["budget"] = budget
    if charter.get("repeat", 1) != 1:
        out["repeat"] = charter["repeat"]
    if name := charter.get("rubric"):
        out["rubric"] = f"{up}rubrics/{name}.md"
    elif (product_dir / "rubrics" / f"{charter['purpose']}.md").is_file():
        out["rubric"] = f"{up}rubrics/{charter['purpose']}.md"
    if own := charter.get("references"):  # a child list replaces the parent's: repeat them
        names = [*product.get("judge_references", [])]
        names += [r for r in own if r not in names]
        out["references"] = [f"{up}references/{r}" for r in names]
    if used := charter.get("fixtures"):
        defined = product.get("fixtures", {})
        out["fixtures"] = {}
        for name in used:
            if name not in defined:
                raise MigrateError(f"charter {charter['id']} uses undefined fixture {name}")
            spec = dict(defined[name])
            if spec.get("parameters_file"):
                spec["parameters_file"] = up + spec["parameters_file"]
            out["fixtures"][name] = spec
    if uses := charter.get("faults"):
        defined = product.get("faults", {})
        out["faults"] = {}
        for use in uses:
            if use["name"] not in defined:
                raise MigrateError(f"charter {charter['id']} uses undefined fault {use['name']}")
            spec = dict(defined[use["name"]])
            spec["script"] = up + spec["script"]
            spec.update({k: v for k, v in use.items() if k != "name"})
            out["faults"][use["name"]] = spec
    return out


def _dump(data: dict[str, Any], source: str, schema: str) -> str:
    return HEADER.format(schema=schema, source=source) + yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True, width=100
    )


def plan(product_dir: Path, schema: str) -> dict[Path, str]:
    """The files to write: path -> content. Raises MigrateError if one would clash."""
    product = _read(product_dir / "product.yaml")
    out = {
        product_dir / lab.FILE_NAME: _dump(
            shared_settings(product_dir, product), "product.yaml", schema
        )
    }
    for path in sorted((product_dir / "charters").glob("*.yaml")):
        charter = _read(path)
        cid = charter.get("id") or path.stem
        test_dir = product_dir / cid
        if (
            test_dir.exists()
            and not (test_dir / lab.FILE_NAME).exists()
            and any(test_dir.iterdir())
        ):
            raise MigrateError(f"{test_dir} exists and is not empty; rename charter {cid} first")
        text = _dump(test_settings(product_dir, product, charter), f"charters/{path.name}", schema)
        out[test_dir / lab.FILE_NAME] = text
    for target in out:
        if target.exists():
            raise MigrateError(f"{target} already exists; not overwriting it")
    return out


def migrate(product_dir: Path, schema: str, dry_run: bool = False) -> list[Path]:
    files = plan(product_dir, schema)
    if not dry_run:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return list(files)
