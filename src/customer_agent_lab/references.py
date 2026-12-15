"""Judge-only reference material (ADR 0009).

A product directory may hold files under ``references/`` (internal behavior notes,
expected values) that only the Judge sees. The product's ``judge_references`` apply to
every charter. A charter's ``references`` adds more for that charter. The runner
snapshots them into ``inputs/references/`` of the run, like the rubric. The Judge reads
only the snapshot, and the Customer Agent never sees them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REFERENCES_DIR = "references"
SNAPSHOT_DIR = Path("inputs") / "references"
MAX_TOTAL_BYTES = 256 * 1024  # all references of one run, so the Judge's context stays sane
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class ReferenceError(ValueError):
    pass


@dataclass(frozen=True)
class Reference:
    name: str
    text: str
    sha256: str


# Folders for the Judge (rubrics, references) or the harness (faults, ADR 0011).
JUDGE_ONLY_DIRS = ("rubrics", REFERENCES_DIR, "faults")


def check_agent_inputs(product: dict[str, Any]) -> None:
    """Guide files and the workspace go to the Customer Agent: never Judge-only folders."""
    for src in product["guide"]:
        parts = Path(src["value"]).parts
        if src["type"] == "file" and parts and parts[0] in JUDGE_ONLY_DIRS:
            raise ReferenceError(
                f"guide file {src['value']} is in a folder the Customer Agent must not see"
            )
    if product.get("workspace") in JUDGE_ONLY_DIRS:
        raise ReferenceError(
            f"workspace {product['workspace']} is a folder the Customer Agent must not see"
        )


def names(product: dict[str, Any], charter: dict[str, Any]) -> list[str]:
    """Product-wide references first, then the charter's, without duplicates."""
    out: list[str] = []
    for name in [*product.get("judge_references", []), *charter.get("references", [])]:
        if name not in out:
            out.append(name)
    return out


def resolve(product_dir: Path, product: dict[str, Any], charter: dict[str, Any]) -> list[Path]:
    """The reference files for a charter. Raises ReferenceError if one is unusable."""
    paths, total = [], 0
    for name in names(product, charter):
        if not NAME_RE.match(name):
            raise ReferenceError(f"invalid reference name: {name}")
        path = product_dir / REFERENCES_DIR / name
        if not path.is_file():
            raise ReferenceError(f"reference file {REFERENCES_DIR}/{name} not found")
        data = path.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ReferenceError(f"reference {name} is not UTF-8 text") from e
        total += len(data)
        paths.append(path)
    if total > MAX_TOTAL_BYTES:
        raise ReferenceError(f"references total {total} bytes; the limit is {MAX_TOTAL_BYTES}")
    return paths


def snapshot(
    product_dir: Path, product: dict[str, Any], charter: dict[str, Any], run_dir: Path
) -> list[str]:
    """Copy the charter's references into the run. Returns their names."""
    paths = resolve(product_dir, product, charter)
    if paths:
        (run_dir / SNAPSHOT_DIR).mkdir(parents=True, exist_ok=True)
    for path in paths:
        (run_dir / SNAPSHOT_DIR / path.name).write_bytes(path.read_bytes())
    return [p.name for p in paths]


def load(run_dir: Path) -> list[Reference]:
    """The references snapshotted into a run, in name order."""
    folder = run_dir / SNAPSHOT_DIR
    if not folder.is_dir():
        return []
    refs = []
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        data = path.read_bytes()
        refs.append(Reference(path.name, data.decode("utf-8"), hashlib.sha256(data).hexdigest()))
    return refs
