"""The bundled agent skill and its reference files (#4, ADR 0018).

The skill directory holds ``SKILL.md`` and ``references/``: the user guide and the example
tests. The wheel copies them in from ``docs/user-guide.md`` and ``products/example/`` at
build time (pyproject.toml), so the repository keeps one source. In a source checkout the
references are read from the repository.

An installed copy has a ``VERSION`` file: the CLI version and a digest of the files. It is
used to warn about copies older than the CLI.
"""

from __future__ import annotations

import hashlib
import shutil
from importlib import metadata, resources
from pathlib import Path

NAME = "customer-agent-lab"
VERSION_FILE = "VERSION"
_REPO = Path(__file__).resolve().parents[2]


class SkillError(ValueError):
    pass


def _packaged() -> Path:
    return Path(str(resources.files("customer_agent_lab") / "skills" / NAME))


def _tree(root: Path, prefix: str) -> dict[str, Path]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.is_file() and not any(p.startswith(".") or p == "__pycache__" for p in rel.parts):
            out[f"{prefix}/{rel.as_posix()}"] = path
    return out


def files() -> dict[str, Path]:
    """Relative path in the skill directory -> source file."""
    base = _packaged()
    out = {"SKILL.md": base / "SKILL.md"}
    refs = base / "references"
    if refs.is_dir():  # installed wheel
        out.update(_tree(refs, "references"))
    else:  # source checkout
        out["references/user-guide.md"] = _REPO / "docs" / "user-guide.md"
        out.update(_tree(_REPO / "products" / "example", "references/example"))
    missing = [k for k, p in out.items() if not p.is_file()]
    if missing:
        raise SkillError(f"skill files missing from this installation: {missing}")
    return out


def cli_version() -> str:
    try:
        return metadata.version(NAME)
    except metadata.PackageNotFoundError:
        return "0+unknown"


def fingerprint() -> str:
    digest = hashlib.sha256()
    for rel, path in sorted(files().items()):
        digest.update(rel.encode() + b"\0" + path.read_bytes() + b"\0")
    return f"{cli_version()} {digest.hexdigest()[:12]}"


def text() -> str:
    return (_packaged() / "SKILL.md").read_text(encoding="utf-8")


def reference_listing() -> str:
    """Where the reference files are, for agents that get the skill printed."""
    refs = {k: v for k, v in files().items() if k != "SKILL.md"}
    lines = ["", "---", "", "Reference files of this installation (`references/` above):", ""]
    lines += [f"- `{rel}`: {path}" for rel, path in refs.items()]
    return "\n".join(lines) + "\n"


def install(skills_dir: Path, force: bool = False) -> Path:
    """Copy the skill directory to ``skills_dir/customer-agent-lab``. Returns it."""
    target = Path(skills_dir) / NAME
    if target.exists():
        if not force:
            raise SkillError(f"{target} exists (use --force to overwrite)")
        if not (target / "SKILL.md").is_file():
            raise SkillError(f"{target} does not look like this skill; not overwriting it")
        shutil.rmtree(target)
    for rel, src in files().items():
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    (target / VERSION_FILE).write_text(fingerprint() + "\n", encoding="utf-8")
    return target


def check(skills_dir: Path) -> str | None:
    """None when the copy in ``skills_dir`` matches this CLI, else what is wrong."""
    target = Path(skills_dir) / NAME
    if not (target / "SKILL.md").is_file():
        return f"no {NAME} skill in {skills_dir}"
    version = target / VERSION_FILE
    have = version.read_text(encoding="utf-8").strip() if version.is_file() else "(no VERSION)"
    want = fingerprint()
    if have != want:
        return (
            f"the {NAME} skill in {skills_dir} ({have}) differs from this CLI ({want}); "
            f"update it with: customer-agent-lab skill --install {skills_dir} --force"
        )
    return None


def stale_copies(start: Path | None = None) -> list[str]:
    """Warnings for installed copies in the usual places: .claude/skills in the current
    directory and its parents, and in the home directory."""
    start = (start or Path.cwd()).resolve()
    places = [d / ".claude" / "skills" for d in (start, *start.parents)]
    places.append(Path.home() / ".claude" / "skills")
    seen, out = set(), []
    for place in places:
        if place in seen or not (place / NAME / "SKILL.md").is_file():
            continue
        seen.add(place)
        if problem := check(place):
            out.append(problem)
    return out
