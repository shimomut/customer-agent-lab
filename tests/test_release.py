"""Tests for scripts/release.py (ADR 0025)."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release.py"
_spec = importlib.util.spec_from_file_location("release", SCRIPT)
release = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = release
_spec.loader.exec_module(release)

INIT = '"""Docstring."""\n\n__version__ = "0.1.2"\n'


def test_bump_sets_a_newer_version():
    assert release.bump(INIT, "0.2.0") == INIT.replace("0.1.2", "0.2.0")
    assert release.current_version(release.bump(INIT, "0.1.3")) == "0.1.3"


@pytest.mark.parametrize("new", ["0.1.2", "0.1.1", "0.0.9", "0.2", "v0.2.0", "0.2.0rc1"])
def test_bump_rejects_older_or_malformed_versions(new):
    with pytest.raises(release.ReleaseError):
        release.bump(INIT, new)


def test_bump_compares_numerically():
    text = INIT.replace("0.1.2", "0.9.0")
    assert release.current_version(release.bump(text, "0.10.0")) == "0.10.0"


def test_preflight_passes_on_a_clean_synced_main():
    assert release.preflight("main", "", "abc", "abc", ["v0.1.0"], "v0.2.0") == []


def test_preflight_lists_every_problem():
    errors = release.preflight("feature", " M x.py", "abc", "def", ["v0.2.0"], "v0.2.0")
    assert len(errors) == 4
    assert "not feature" in errors[0] and "already exists" in errors[3]


def test_main_without_a_command_prints_usage(capsys):
    assert release.main([]) == 2
    assert "release.py cut" in capsys.readouterr().err


def test_main_reports_a_bad_version(capsys):
    assert release.main(["cut", "next"]) == 1
    assert "not a MAJOR.MINOR.PATCH" in capsys.readouterr().err
