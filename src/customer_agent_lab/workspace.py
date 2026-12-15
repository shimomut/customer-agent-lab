"""Product workspace: the operator's own files for the persona (a load generator, a
container recipe), copied into the Customer Agent's working directory before it starts.

Files land under the workspace directory's own name, e.g. ``kit/loadgen.py``. They are
recorded as evidence (names, sizes, SHA-256) so a run shows exactly what the agent had.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from customer_agent_lab.evidence import EvidenceStore

MAX_FILES = 300
MAX_BYTES = 5_000_000


class WorkspaceError(ValueError):
    pass


def collect(src: Path) -> list[tuple[str, bytes]]:
    """(relative path, bytes) of every non-hidden file under ``src``, within the limits."""
    if not src.is_dir():
        raise WorkspaceError(f"workspace directory not found: {src.name}")
    files, total = [], 0
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if path.is_dir() or any(part.startswith(".") for part in rel.parts):
            continue
        if path.is_symlink():
            raise WorkspaceError(f"workspace files must not be symlinks: {rel}")
        data = path.read_bytes()
        total += len(data)
        files.append((f"{src.name}/{rel.as_posix()}", data))
        if len(files) > MAX_FILES or total > MAX_BYTES:
            raise WorkspaceError(f"workspace exceeds {MAX_FILES} files or {MAX_BYTES} bytes")
    return files


def copy_workspace(
    src: Path, write: Callable[[str, bytes], None], store: EvidenceStore
) -> list[str]:
    """Write the workspace files with ``write(path, data)`` and record them. Returns paths."""
    files = collect(src)
    for path, data in files:
        write(path, data)
    listing = [
        {"path": p, "bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()} for p, d in files
    ]
    store.record(
        "note",
        f"workspace: {len(files)} file(s) from {src.name}/ copied into the working directory",
        json_data={"files": listing},
        data={"kind": "workspace", "files": [f["path"] for f in listing]},
    )
    return [p for p, _ in files]
