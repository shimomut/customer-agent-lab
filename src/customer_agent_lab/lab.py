"""Cascading settings: ``lab.yaml`` at any directory level (ADR 0013).

For a directory, the ``lab.yaml`` files there and in its parents are merged from the top
down, and the child wins: mappings merge key by key, scalars and lists are replaced, and
``null`` removes an inherited key. The search stops at a file with ``root: true``, at the
home directory (included), at a directory in ``$CAL_LAB_CEILING_DIRECTORIES``, or at the
filesystem root. Relative paths are resolved against
the file that sets them, before merging.

A directory whose merged settings are complete is a *test*. A run never reads the
original files: :func:`bundle` copies the merged settings and every file they name into
one self-contained directory (``runs/<run_id>/inputs/``). The run, the Judge, and cloud
runs all read that bundle, so a run can always be re-judged from its own directory.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from customer_agent_lab import config

FILE_NAME = "lab.yaml"
SOURCES = "sources.json"  # in a bundle, next to lab.yaml
# Like GIT_CEILING_DIRECTORIES: the search does not go above these (os.pathsep-separated).
CEILING_ENV = "CAL_LAB_CEILING_DIRECTORIES"

# Bundle layout: where each kind of referenced file goes. Judge-only and harness-only
# files (rubric, references, fault scripts) never share a folder with what the Customer
# Agent sees (guide files, working method, workspace).
BUNDLE_GUIDE = "guide"
BUNDLE_METHOD = "method.md"
BUNDLE_WORKSPACE = "workspace"
BUNDLE_RUBRIC = "rubric.md"
BUNDLE_REFERENCES = "references"
BUNDLE_FIXTURES = "fixtures"
BUNDLE_FAULTS = "faults"
BUNDLE_SERVICE_MODELS = "service_models"  # = lambdas.service_models.BUNDLE_DIR

DEFAULT_PURPOSE = "test"
DEFAULT_BACKEND = "local"  # where run and cleanup execute (ADR 0019)


class LabError(ValueError):
    """Invalid or incomplete settings."""


@dataclass
class Lab:
    """Merged settings for a directory. Paths in ``settings`` are absolute."""

    dir: Path
    settings: dict[str, Any]
    files: list[Path]  # top-down
    # top-level key -> files that set it (several when a mapping is merged)
    origins: dict[str, list[Path]] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.settings.get("name") or self.dir.name

    def missing(self) -> list[str]:
        """Required settings that no file sets (empty for a complete test)."""
        out = [k for k in _schema()["required"] if k not in self.settings]
        charter = self.settings.get("charter") or {}
        if "charter" in self.settings:
            out += [f"charter.{k}" for k in _schema_charter_required() if k not in charter]
        return out

    @property
    def is_test(self) -> bool:
        return not self.missing()


# --- schema -------------------------------------------------------------------------


@cache
def _schema() -> dict[str, Any]:
    return config.load_schema("lab")


def _schema_charter_required() -> list[str]:
    return list(_schema()["properties"]["charter"]["required"])


def _drop_required(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _drop_required(v) for k, v in node.items() if k != "required"}
    if isinstance(node, list):
        return [_drop_required(v) for v in node]
    return node


@cache
def _partial_validator() -> Draft202012Validator:
    """One file alone: same shapes, nothing required (a parent or child may set it)."""
    return Draft202012Validator(_drop_required(_schema()), format_checker=FormatChecker())


def _strip_nulls(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_nulls(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [_strip_nulls(v) for v in node]
    return node


def validate_file(data: Any, source: str) -> None:
    """Check one lab.yaml on its own. ``null`` values (removals) are allowed anywhere."""
    if not isinstance(data, dict):
        raise config.ValidationError("lab", source, ["<root>: must be a mapping"])
    errors = sorted(
        _partial_validator().iter_errors(_strip_nulls(data)), key=lambda e: list(e.absolute_path)
    )
    if errors:
        msgs = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors]
        raise config.ValidationError("lab", source, msgs)


# --- cascade --------------------------------------------------------------------------


def chain(directory: Path) -> list[Path]:
    """The lab.yaml files that apply to ``directory``, top-down."""
    here = directory.resolve()
    stops = {Path.home().resolve()}
    stops |= {Path(p).resolve() for p in os.environ.get(CEILING_ENV, "").split(os.pathsep) if p}
    found: list[Path] = []
    for d in (here, *here.parents):
        f = d / FILE_NAME
        if f.is_file():
            found.append(f)
            if (read_file(f) or {}).get("root") is True:
                break
        if d in stops:
            break
    return list(reversed(found))


def read_file(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise LabError(f"{path}: not valid YAML: {e}") from e
    return data if data is not None else {}


def merge(base: Any, child: Any) -> Any:
    """Child wins. Mappings merge key by key; ``None`` removes; anything else replaces."""
    if not isinstance(base, dict) or not isinstance(child, dict):
        return copy.deepcopy(child)
    out = copy.deepcopy(base)
    for key, value in child.items():
        if value is None:
            out.pop(key, None)
        elif key in out:
            out[key] = merge(out[key], value)
        else:
            out[key] = _strip_nulls(copy.deepcopy(value))
    return out


def _abs(base: Path, value: str) -> str:
    return str((base / Path(value).expanduser()).resolve())


def resolve_paths(data: dict[str, Any], base: Path) -> dict[str, Any]:
    """Make every path setting in one file absolute, relative to that file's directory."""
    out = copy.deepcopy(data)
    for src in out.get("guide") or []:
        if isinstance(src, dict) and src.get("type") == "file" and src.get("value"):
            src["value"] = _abs(base, src["value"])
    for key in ("working_method", "workspace", "rubric", "runs_dir"):
        if isinstance(out.get(key), str):
            out[key] = _abs(base, out[key])
    if isinstance(out.get("references"), list):
        out["references"] = [_abs(base, r) if isinstance(r, str) else r for r in out["references"]]
    target = out.get("target")
    if isinstance(target, dict) and isinstance(target.get("service_models"), str):
        target["service_models"] = _abs(base, target["service_models"])
    for section, key in (("fixtures", "parameters_file"), ("faults", "script")):
        for spec in (out.get(section) or {}).values():
            if isinstance(spec, dict) and isinstance(spec.get(key), str):
                spec[key] = _abs(base, spec[key])
    return out


def load(directory: Path) -> Lab:
    """Merge the lab.yaml files for ``directory``. Each file is checked on its own; use
    :func:`check_test` for the merged result of a test."""
    directory = Path(directory)
    if not directory.is_dir():
        raise LabError(f"not a directory: {directory}")
    files = chain(directory)
    settings: dict[str, Any] = {}
    origins: dict[str, list[Path]] = {}
    for f in files:
        data = read_file(f)
        validate_file(data, str(f))
        data = resolve_paths(data, f.parent)
        for key, value in data.items():
            if value is None:
                origins.pop(key, None)
            elif isinstance(value, dict) and isinstance(settings.get(key), dict):
                origins.setdefault(key, []).append(f)
            else:
                origins[key] = [f]
        settings = merge(settings, data)
    settings.pop("root", None)
    return Lab(directory.resolve(), settings, files, origins)


def test_settings(lab: Lab) -> dict[str, Any]:
    """The complete, validated settings of a test, with defaults filled in."""
    if missing := lab.missing():
        where = ", ".join(str(f) for f in lab.files) or f"no {FILE_NAME} found"
        raise LabError(f"{lab.dir} is not a complete test; missing: {missing} (read: {where})")
    settings = copy.deepcopy(lab.settings)
    settings.setdefault("name", lab.name)
    settings["charter"].setdefault("purpose", DEFAULT_PURPOSE)
    settings.pop("backend", None)
    settings.pop("run", None)
    settings.pop("cloud", None)
    settings.pop("runs_dir", None)
    config.validate("lab", settings, source=f"{lab.dir} (merged)")
    check_isolation(settings)
    return settings


# --- isolation (D3, ADR 0009, ADR 0011) ------------------------------------------------


def agent_paths(settings: dict[str, Any]) -> list[Path]:
    out = [Path(s["value"]) for s in settings.get("guide", []) if s.get("type") == "file"]
    out += [Path(settings[k]) for k in ("working_method", "workspace") if settings.get(k)]
    if models := settings.get("target", {}).get("service_models"):
        out.append(Path(models))  # the agent's CLI loads them (help, errors)
    return out


def judge_paths(settings: dict[str, Any]) -> list[Path]:
    out = [Path(settings["rubric"])] if settings.get("rubric") else []
    out += [Path(r) for r in settings.get("references", [])]
    out += [Path(f["script"]) for f in (settings.get("faults") or {}).values()]
    return out


def check_isolation(settings: dict[str, Any]) -> None:
    """Judge-only and harness-only files must not be among what the agent is given."""
    for j in judge_paths(settings):
        for a in agent_paths(settings):
            if j == a or a in j.parents:
                raise LabError(
                    f"{j} is for the Judge or the harness only, but it is also given to the "
                    f"Customer Agent through {a}"
                )


# --- bundle -----------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _Copier:
    def __init__(self, dest: Path, root: Path | None) -> None:
        self.dest, self.root = dest, root
        self.files: list[dict[str, str]] = []
        self.used: set[str] = set()

    def label(self, path: Path) -> str:
        """Where a file came from, relative to the top of the cascade (no home paths)."""
        if self.root is not None:
            try:
                return path.relative_to(self.root).as_posix()
            except ValueError:
                pass
        return path.name

    def _unique(self, rel: str) -> str:
        if rel not in self.used:
            self.used.add(rel)
            return rel
        p = Path(rel)
        n = 2
        while (c := (p.parent / f"{p.stem}-{n}{p.suffix}").as_posix()) in self.used:
            n += 1
        self.used.add(c)
        return c

    def file(self, src: str, rel: str, what: str) -> str:
        path = Path(src)
        if not path.is_file():
            raise LabError(f"{what} not found: {path}")
        rel = self._unique(rel)
        target = self.dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        self.files.append({"path": rel, "source": self.label(path), "sha256": _sha256(target)})
        return rel

    def service_models(self, src: str) -> str:
        """target.service_models in the botocore layout, whatever form the source has."""
        from customer_agent_lab.lambdas import service_models

        rel = BUNDLE_SERVICE_MODELS
        try:
            written = service_models.write_layout(Path(src), self.dest / rel)
        except service_models.ServiceModelError as e:
            raise LabError(str(e)) from e
        self.used.add(rel)
        self.files.append({"path": rel + "/", "source": self.label(Path(src))})
        for f in sorted(written):
            self.files.append({"path": f.relative_to(self.dest).as_posix(), "sha256": _sha256(f)})
        return rel

    def tree(self, src: str, rel: str, what: str) -> str:
        path = Path(src)
        if not path.is_dir():
            raise LabError(f"{what} not found: {path}")
        shutil.copytree(path, self.dest / rel, dirs_exist_ok=False)
        self.used.add(rel)
        self.files.append({"path": rel + "/", "source": self.label(path) + "/"})
        return rel


def bundle(lab: Lab, dest: Path) -> dict[str, Any]:
    """Write the test's merged settings and every file they name into ``dest``.

    Paths in ``dest/lab.yaml`` are relative to ``dest``. ``dest/sources.json`` records the
    lab.yaml files that were merged and where each copied file came from, with sha256.
    Returns the bundled settings.
    """
    settings = test_settings(lab)
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / FILE_NAME).exists():
        raise LabError(f"{dest} already holds a bundle")
    root = lab.files[0].parent if lab.files else None
    c = _Copier(dest, root)
    for src in settings["guide"]:
        if src["type"] == "file":
            src["value"] = c.file(
                src["value"], f"{BUNDLE_GUIDE}/{Path(src['value']).name}", "guide"
            )
    if settings.get("working_method"):
        settings["working_method"] = c.file(
            settings["working_method"], BUNDLE_METHOD, "working_method"
        )
    if settings.get("workspace"):
        ws = settings["workspace"]  # the agent sees the files under the folder's own name
        settings["workspace"] = c.tree(ws, f"{BUNDLE_WORKSPACE}/{Path(ws).name}", "workspace")
    if models := settings["target"].get("service_models"):
        settings["target"]["service_models"] = c.service_models(models)
    if settings.get("rubric"):
        settings["rubric"] = c.file(settings["rubric"], BUNDLE_RUBRIC, "rubric")
    if settings.get("references"):
        settings["references"] = [
            c.file(r, f"{BUNDLE_REFERENCES}/{Path(r).name}", "reference")
            for r in settings["references"]
        ]
    for name, spec in (settings.get("fixtures") or {}).items():
        if spec.get("parameters_file"):
            p = Path(spec["parameters_file"])
            spec["parameters_file"] = c.file(
                str(p), f"{BUNDLE_FIXTURES}/{name}{p.suffix}", f"parameters_file of {name}"
            )
    for name, spec in (settings.get("faults") or {}).items():
        p = Path(spec["script"])
        spec["script"] = c.file(str(p), f"{BUNDLE_FAULTS}/{name}{p.suffix}", f"script of {name}")
    settings["root"] = True
    text = (
        "# Merged settings of one test, as the run used them (ADR 0013). Generated.\n"
        + yaml.safe_dump(settings, sort_keys=False, allow_unicode=True)
    )
    (dest / FILE_NAME).write_text(text, encoding="utf-8")
    sources = {
        "test_dir": c.label(lab.dir) if lab.dir != root else ".",
        "merged": [{"file": c.label(f), "sha256": _sha256(f)} for f in lab.files],
        "files": c.files,
    }
    (dest / SOURCES).write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    return settings


def is_bundle(directory: Path) -> bool:
    return (directory / FILE_NAME).is_file() and (directory / SOURCES).is_file()


def read_bundle(directory: Path) -> dict[str, Any]:
    """The settings of a bundle (paths relative to ``directory``), validated."""
    settings = read_file(directory / FILE_NAME)
    settings.pop("root", None)
    config.validate("lab", settings, source=str(directory / FILE_NAME))
    return settings


def bundle_sha256(directory: Path) -> str:
    return _sha256(directory / FILE_NAME)


def copy_bundle(src: Path, dest: Path) -> None:
    if src.resolve() == dest.resolve():
        return
    shutil.copytree(src, dest, dirs_exist_ok=True)


def has_builtin_rubric(purpose: str) -> bool:
    from importlib import resources

    rubric = resources.files("customer_agent_lab.agents.judge") / "rubrics" / f"{purpose}.md"
    return rubric.is_file()


def check_bundle(directory: Path, settings: dict[str, Any]) -> None:
    """What the schema cannot check: reference sizes, fault scripts, fixture dependencies,
    CLI tool definitions, endpoint overrides, service models. Raises ValueError."""
    from customer_agent_lab import faults, fixtures, references
    from customer_agent_lab.lambdas import endpoints, service_models
    from customer_agent_lab.tools import node_command
    from customer_agent_lab.tools.sandbox_tools import resolve_tools

    product, charter = product_view(settings), charter_view(settings)
    if not settings.get("rubric") and not has_builtin_rubric(charter["purpose"]):
        raise LabError(
            f"purpose {charter['purpose']} has no built-in Judge rubric"
            + (
                " (demo recording needs its own design, ADR 0016)"
                if charter["purpose"] == "demo"
                else ""
            )
            + "; set rubric to a file of your own"
        )
    references.resolve(directory, product, charter)
    faults.check(directory, product, charter)
    tools = resolve_tools(product["target"].get("cli_tools", []))
    programs = {"aws", *(t.name for t in tools)}
    for entry in product["target"].get("presigned_url_commands", []):
        if entry["command"].split()[0] not in programs:
            raise LabError(
                f"presigned_url_commands: {entry['command']!r} must start with aws or one of "
                "target.cli_tools"
            )
    try:
        node_command.policy_from(product["target"].get("node_commands"))
    except (ValueError, KeyError) as e:
        raise LabError(str(e)) from e
    try:
        endpoints.check(product["target"].get("endpoint_overrides"))
        if models := product["target"].get("service_models"):
            service_models.check(directory / models)
    except (endpoints.EndpointError, service_models.ServiceModelError) as e:
        raise LabError(str(e)) from e
    used = set(charter["fixtures"])
    for name, deps in fixtures.dependencies(directory, product["fixtures"]).items():
        if extra := sorted(deps - used):
            raise LabError(f"fixture {name} depends on {extra}, which this test does not define")


# --- views for the runner and the agents ----------------------------------------------


def product_view(settings: dict[str, Any]) -> dict[str, Any]:
    """The parts that describe the system under test and the run's limits."""
    view = {
        k: copy.deepcopy(settings[k])
        for k in ("guide", "target", "allowed_domains", "budget", "tags", "model", "evidence")
        if k in settings
    }
    view["id"] = settings["tags"]["product"]
    view["name"] = settings["product"]
    if settings.get("workspace"):
        view["workspace"] = settings["workspace"]
    view["fixtures"] = copy.deepcopy(settings.get("fixtures") or {})
    view["faults"] = {
        n: {k: v for k, v in f.items() if k not in ("after_minutes", "agent_can_trigger")}
        for n, f in (settings.get("faults") or {}).items()
    }
    if "max_turns" in view["budget"]:
        view["budget"]["max_turns_per_run"] = view["budget"].pop("max_turns")
    return view


def charter_view(settings: dict[str, Any]) -> dict[str, Any]:
    """The charter plus what the test uses (fixtures and faults are used when defined)."""
    view = copy.deepcopy(settings["charter"])
    view.setdefault("purpose", DEFAULT_PURPOSE)
    view["id"] = settings["name"]
    view["repeat"] = settings.get("repeat", 1)
    view["fixtures"] = list(settings.get("fixtures") or {})
    view["faults"] = [
        {"name": n, **{k: f[k] for k in ("after_minutes", "agent_can_trigger") if k in f}}
        for n, f in (settings.get("faults") or {}).items()
    ]
    if settings.get("rubric"):
        view["rubric"] = settings["rubric"]
    view["references"] = list(settings.get("references", []))
    return view


def show(lab: Lab, cwd: Path | None = None) -> str:
    """The merged settings as YAML, each top-level key with the file that set it."""
    cwd = (cwd or Path.cwd()).resolve()

    def rel(p: Path) -> str:
        try:
            return os.path.relpath(p, cwd)
        except ValueError:  # another drive on Windows
            return str(p)

    lines = [f"# {lab.dir}", "# merged (top-down):"]
    lines += [f"#   {rel(f)}" for f in lab.files] or ["#   (none)"]
    if missing := lab.missing():
        lines.append(f"# not a complete test; missing: {', '.join(missing)}")
    else:
        lines.append(f"# a complete test: {lab.name}")
    if "backend" not in lab.settings:
        lines.append(f"# backend: {DEFAULT_BACKEND} (the default; no lab.yaml sets it)")
    for key, value in lab.settings.items():
        lines.append("")
        if key in lab.origins:
            lines.append("# from " + " + ".join(rel(f) for f in lab.origins[key]))
        lines.append(yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True).rstrip())
    return "\n".join(lines) + "\n"


def find_dirs(root: Path) -> list[Path]:
    """Directories under ``root`` that hold a lab.yaml, skipping run bundles and hidden
    folders. ``root`` itself comes first if it holds one, or if nothing below does."""
    root = Path(root)
    if not root.is_dir():
        return []
    below = []
    for f in sorted(root.rglob(FILE_NAME), key=lambda f: f.parent.parts):
        rel = f.relative_to(root).parts[:-1]
        if not rel or any(p.startswith(".") for p in rel) or is_bundle(f.parent):
            continue
        below.append(f.parent)
    first = [root] if (root / FILE_NAME).is_file() or not below else []
    return first + below
