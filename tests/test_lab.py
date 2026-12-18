"""Cascading lab.yaml settings and inputs bundles (ADR 0013)."""

import json

import pytest
import yaml

from customer_agent_lab import config, lab
from customer_agent_lab.cli import main

BASE = """\
product: Demo
guide: [{type: file, value: docs/guide.md}]
target: {regions: [us-west-2], stage: prod}
allowed_domains: [docs.example.com]
budget: {max_usd_per_run: 1, max_minutes_per_run: 5}
tags: {product: demo}
model: {customer_agent: m, judge: m}
"""
CHARTER = "charter: {persona: p, goal: g, exit_criteria: [done]}\n"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def tree(tmp_path):
    """org/lab.yaml (shared) -> org/feature/lab.yaml -> org/feature/t1/lab.yaml (charter)."""
    org = tmp_path / "org"
    _write(org / "lab.yaml", BASE)
    _write(org / "docs" / "guide.md", "# Guide\n")
    _write(org / "feature" / "lab.yaml", "target: {stage: beta}\n")
    _write(org / "feature" / "t1" / "lab.yaml", CHARTER)
    return org


def test_merge_rules():
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 1, "c": {"k": 1}}
    child = {"a": {"y": [3]}, "b": None, "c": {"k": None, "j": {"n": None, "m": 2}}}
    assert lab.merge(base, child) == {"a": {"x": 1, "y": [3]}, "c": {"j": {"m": 2}}}
    assert base["a"]["y"] == [1, 2]  # inputs untouched


def test_cascade_child_wins_and_paths_are_relative_to_their_file(tree):
    found = lab.load(tree / "feature" / "t1")
    assert [f.parent.name for f in found.files] == ["org", "feature", "t1"]
    assert found.is_test and found.name == "t1"
    s = found.settings
    assert s["target"] == {"regions": ["us-west-2"], "stage": "beta"}
    assert s["guide"][0]["value"] == str((tree / "docs" / "guide.md").resolve())
    assert found.origins["target"] == [tree / "lab.yaml", tree / "feature" / "lab.yaml"]


def test_root_true_stops_the_search(tree):
    _write(tree / "feature" / "lab.yaml", "root: true\ntarget: {stage: beta}\n")
    found = lab.load(tree / "feature" / "t1")
    assert [f.parent.name for f in found.files] == ["feature", "t1"]
    assert "product" in found.missing() and "root" not in found.settings


def test_ceiling_stops_the_search(tree, monkeypatch):
    monkeypatch.setenv(lab.CEILING_ENV, str(tree / "feature"))
    assert [f.parent.name for f in lab.chain(tree / "feature" / "t1")] == ["feature", "t1"]


def test_null_removes_an_inherited_fixture(tree):
    _write(
        tree / "feature" / "lab.yaml",
        "fixtures:\n  base: {type: cloudformation, template_url: https://x.example.com/t}\n"
        "  extra: {type: cloudformation, template_url: https://x.example.com/u}\n",
    )
    _write(tree / "feature" / "t1" / "lab.yaml", CHARTER + "fixtures: {extra: null}\n")
    settings = lab.test_settings(lab.load(tree / "feature" / "t1"))
    assert list(settings["fixtures"]) == ["base"]
    assert lab.charter_view(settings)["fixtures"] == ["base"]


def test_each_file_is_checked_on_its_own(tree):
    _write(tree / "feature" / "lab.yaml", "target: {stage: [not, a, string]}\n")
    with pytest.raises(config.ValidationError, match=r"feature/lab\.yaml"):
        lab.load(tree / "feature" / "t1")
    _write(tree / "feature" / "lab.yaml", "unknown_key: 1\n")
    with pytest.raises(config.ValidationError, match="unknown_key"):
        lab.load(tree / "feature")


def test_incomplete_test_names_what_is_missing(tree):
    with pytest.raises(lab.LabError, match=r"missing: \['charter'\]"):
        lab.test_settings(lab.load(tree / "feature"))
    _write(tree / "feature" / "t1" / "lab.yaml", "charter: {persona: p}\n")
    assert lab.load(tree / "feature" / "t1").missing() == ["charter.goal", "charter.exit_criteria"]


def test_judge_only_files_must_not_be_given_to_the_agent(tree):
    _write(tree / "feature" / "t1" / "lab.yaml", CHARTER + "rubric: ../../docs/guide.md\n")
    with pytest.raises(lab.LabError, match="Judge or the harness only"):
        lab.test_settings(lab.load(tree / "feature" / "t1"))
    _write(tree / "kit" / "secret.md", "x")
    _write(
        tree / "feature" / "t1" / "lab.yaml",
        CHARTER + "workspace: ../../kit\nreferences: [../../kit/secret.md]\n",
    )
    with pytest.raises(lab.LabError, match="through"):
        lab.test_settings(lab.load(tree / "feature" / "t1"))


def test_bundle_is_self_contained(tree, tmp_path):
    t1 = tree / "feature" / "t1"
    _write(t1 / "judge" / "rubric.md", "R")
    _write(t1 / "judge" / "notes.md", "N1")
    _write(tree / "notes.md", "N2")  # same file name: renamed in the bundle
    _write(tree / "method.md", "M")
    _write(tree / "kit" / "load.py", "print(1)")
    _write(tree / "faults" / "deny.py", "pass")
    _write(tree / "params.json", "[]")
    _write(
        t1 / "lab.yaml",
        CHARTER + "rubric: judge/rubric.md\nreferences: [judge/notes.md, ../../notes.md]\n"
        "working_method: ../../method.md\nworkspace: ../../kit\n"
        "fixtures:\n  bucket: {type: cloudformation, template_url: https://x.example.com/t,"
        " parameters_file: ../../params.json}\n"
        "faults:\n  deny: {script: ../../faults/deny.py, description: d, after_minutes: 1}\n"
        "run: {target_profile: tp}\n",
    )
    dest = tmp_path / "run" / "inputs"
    lab.bundle(lab.load(t1), dest)
    settings = lab.read_bundle(dest)
    assert settings["guide"][0]["value"] == "guide/guide.md"
    assert settings["rubric"] == "rubric.md"
    assert settings["references"] == ["references/notes.md", "references/notes-2.md"]
    assert settings["working_method"] == "method.md"
    assert settings["workspace"] == "workspace/kit"
    assert settings["fixtures"]["bucket"]["parameters_file"] == "fixtures/bucket.json"
    assert settings["faults"]["deny"]["script"] == "faults/deny.py"
    assert "run" not in settings  # CLI defaults are not part of the test
    for rel in ("guide/guide.md", "rubric.md", "references/notes-2.md", "workspace/kit/load.py"):
        assert (dest / rel).is_file(), rel
    assert (dest / "references" / "notes-2.md").read_text() == "N2"
    text = (dest / "lab.yaml").read_text()
    assert str(tmp_path) not in text and str(tmp_path) not in (dest / "sources.json").read_text()
    sources = json.loads((dest / "sources.json").read_text())
    assert sources["test_dir"] == "feature/t1"
    assert [m["file"] for m in sources["merged"]] == [
        "lab.yaml",
        "feature/lab.yaml",
        "feature/t1/lab.yaml",
    ]
    lab.check_bundle(dest, settings)
    # A bundle is a test of its own (root: true), so cloud runs and re-runs read only it.
    again = lab.load(dest)
    assert again.files == [dest / "lab.yaml"] and lab.is_bundle(dest)


def test_bundle_reports_missing_files(tree, tmp_path):
    _write(tree / "feature" / "t1" / "lab.yaml", CHARTER + "references: [nope.md]\n")
    with pytest.raises(lab.LabError, match="reference not found"):
        lab.bundle(lab.load(tree / "feature" / "t1"), tmp_path / "inputs")


def test_find_dirs_skips_run_bundles_and_hidden_folders(tree, tmp_path):
    lab.bundle(lab.load(tree / "feature" / "t1"), tree / "runs" / "r1" / "inputs")
    _write(tree / ".git" / "lab.yaml", "x: 1\n")
    found = [d.relative_to(tree).as_posix() for d in lab.find_dirs(tree)]
    assert found == [".", "feature", "feature/t1"]


def test_validate_and_show_commands(tree, capsys):
    assert main(["validate", str(tree)]) == 0
    out = capsys.readouterr().out
    assert "(shared settings)" in out and "(test t1)" in out
    assert main(["show", str(tree / "feature" / "t1")]) == 0
    assert "# a complete test: t1" in capsys.readouterr().out


OLD_PRODUCT = """\
id: old
name: Old Product
guide: [{type: url, value: https://docs.example.com/start}]
target: {regions: [us-west-2]}
allowed_domains: [docs.example.com]
budget: {max_usd_per_run: 1, max_minutes_per_run: 5, max_turns_per_run: 99}
tags: {product: old}
model: {customer_agent: m, judge: m}
judge_references: [shared.md]
fixtures:
  bucket:
    type: cloudformation
    template_url: https://x.example.com/t
    parameters_file: fixtures/b.json
  unused: {type: cloudformation, template_url: https://x.example.com/u}
faults:
  deny: {script: faults/deny.py, description: d}
"""
OLD_CHARTER = """\
id: c1
purpose: test
persona: p
goal: g
exit_criteria: [done]
rubric: plan
references: [own.md]
budget: {max_minutes_per_run: 3}
fixtures: [bucket]
faults: [{name: deny, after_minutes: 2}]
"""


def test_migrate_old_product_directory(tmp_path, capsys):
    d = tmp_path / "old"
    _write(d / "product.yaml", OLD_PRODUCT)
    _write(d / "charters" / "c1.yaml", OLD_CHARTER)
    _write(
        d / "charters" / "c2.yaml",
        "id: c2\npurpose: test\npersona: p\ngoal: g\nexit_criteria: [done]\n",
    )
    _write(d / "agent_method.md", "M")
    for f in (
        "rubrics/plan.md",
        "rubrics/test.md",
        "references/shared.md",
        "references/own.md",
        "fixtures/b.json",
        "faults/deny.py",
    ):
        _write(d / f, "[]" if f.endswith(".json") else "x")
    assert main(["migrate", str(d)]) == 0
    assert main(["validate", str(d)]) == 0
    shared = yaml.safe_load((d / "lab.yaml").read_text())
    assert shared["product"] == "Old Product" and shared["budget"]["max_turns"] == 99
    assert shared["working_method"] == "agent_method.md"
    assert shared["references"] == ["references/shared.md"]
    c1 = lab.test_settings(lab.load(d / "c1"))
    assert c1["budget"] == {"max_usd_per_run": 1, "max_minutes_per_run": 3, "max_turns": 99}
    assert c1["rubric"].endswith("rubrics/plan.md")
    assert [p.rsplit("/", 1)[1] for p in c1["references"]] == ["shared.md", "own.md"]
    assert list(c1["fixtures"]) == ["bucket"]  # only what the charter used
    assert c1["faults"]["deny"]["after_minutes"] == 2
    c2 = lab.test_settings(lab.load(d / "c2"))
    assert c2["rubric"].endswith("rubrics/test.md")  # the product's rubric for the purpose
    assert "fixtures" not in c2 and [r.rsplit("/", 1)[1] for r in c2["references"]] == ["shared.md"]
    capsys.readouterr()
    assert main(["migrate", str(d)]) == 1  # never overwrites
    assert "already exists" in capsys.readouterr().err


def test_presigned_url_commands_start_with_a_known_program(tree, tmp_path):
    """ADR 0026: product commands run through run_cli's programs."""
    ok = (
        "target: {stage: beta, presigned_url_commands: "
        "[{command: aws x get-url, url_field: Url}]}\n"
    )
    _write(tree / "feature" / "lab.yaml", ok)
    settings = lab.bundle(lab.load(tree / "feature" / "t1"), tmp_path / "ok")
    lab.check_bundle(tmp_path / "ok", settings)
    settings["target"]["presigned_url_commands"][0]["command"] = "curl x get-url"
    with pytest.raises(lab.LabError, match="must start with aws"):
        lab.check_bundle(tmp_path / "ok", settings)
    with pytest.raises(config.ValidationError):
        lab.validate_file({"target": {"presigned_url_commands": [{"command": "aws"}]}}, "x")
