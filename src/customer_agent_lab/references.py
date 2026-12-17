"""Judge-only reference material (ADR 0009, ADR 0013).

A test's ``references`` name files (internal behavior notes, expected values) that only
the Judge sees. The run's inputs bundle holds them under ``inputs/references/``, like the
rubric. The Judge reads only that copy, and the Customer Agent never sees them.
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


# Folders of a run's inputs bundle for the Judge (rubric, references) or the harness
# (faults, ADR 0011).
JUDGE_ONLY_DIRS = ("rubric.md", REFERENCES_DIR, "faults")


def names(product: dict[str, Any], charter: dict[str, Any]) -> list[str]:
    """Reference paths (relative to the bundle), without duplicates."""
    out: list[str] = []
    for name in [*product.get("judge_references", []), *charter.get("references", [])]:
        if name not in out:
            out.append(name)
    return out


def resolve(bundle_dir: Path, product: dict[str, Any], charter: dict[str, Any]) -> list[Path]:
    """The reference files of a bundled test. Raises ReferenceError if one is unusable."""
    paths, total = [], 0
    folder = (bundle_dir / REFERENCES_DIR).resolve()
    for name in names(product, charter):
        path = (bundle_dir / name).resolve()
        if folder not in path.parents or not NAME_RE.match(path.name):
            raise ReferenceError(f"invalid reference path: {name}")
        if not path.is_file():
            raise ReferenceError(f"reference file {name} not found")
        data = path.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ReferenceError(f"reference {path.name} is not UTF-8 text") from e
        total += len(data)
        paths.append(path)
    if total > MAX_TOTAL_BYTES:
        raise ReferenceError(f"references total {total} bytes; the limit is {MAX_TOTAL_BYTES}")
    return paths


def read_files(paths: list[Path]) -> list[Reference]:
    """References given as files (re-judging, ADR 0020), checked like a test's own."""
    refs, total, seen = [], 0, set()
    for path in paths:
        if not NAME_RE.match(path.name):
            raise ReferenceError(f"invalid reference file name: {path.name}")
        if path.name in seen:
            raise ReferenceError(f"two references are named {path.name}")
        if not path.is_file():
            raise ReferenceError(f"reference file {path} not found")
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ReferenceError(f"reference {path.name} is not UTF-8 text") from e
        seen.add(path.name)
        total += len(data)
        refs.append(Reference(path.name, text, hashlib.sha256(data).hexdigest()))
    if total > MAX_TOTAL_BYTES:
        raise ReferenceError(f"references total {total} bytes; the limit is {MAX_TOTAL_BYTES}")
    return sorted(refs, key=lambda r: r.name)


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
