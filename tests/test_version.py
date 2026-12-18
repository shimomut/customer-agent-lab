"""Versions of the CLI and the deployed platform (#59)."""

import datetime
import json

import pytest

from customer_agent_lab import __version__, cli, version
from customer_agent_lab.cloud import client


def test_full_version_without_a_checkout_is_the_release(monkeypatch):
    monkeypatch.setattr(version, "source_commit", lambda: None)
    assert version.full_version() == __version__


@pytest.mark.parametrize(
    ("found", "suffix"),
    [(("abc123def456", False), "+gabc123def456"), (("abc123def456", True), "+gabc123def456.dirty")],
)
def test_full_version_in_a_checkout_names_the_commit(monkeypatch, found, suffix):
    monkeypatch.setattr(version, "source_commit", lambda: found)
    assert version.full_version() == __version__ + suffix


def test_source_commit_of_this_checkout():
    found = version.source_commit()
    if found is None:
        pytest.skip("not a git checkout")
    commit, dirty = found
    assert len(commit) == 12 and isinstance(dirty, bool)


def test_dash_dash_version_prints_and_exits(monkeypatch, capsys):
    monkeypatch.setattr(version, "full_version", lambda: "9.9.9+gfeed")
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out == "customer-agent-lab 9.9.9+gfeed\n"


@pytest.mark.parametrize(
    ("cli_version", "platform_version", "expected"),
    [
        ("0.0.1+gaaa", None, None),
        ("0.0.1+gaaa", "0.0.1+gaaa", None),
        ("0.0.1+gaaa", "0.0.1+gbbb", "different code"),
        ("0.0.1+gaaa.dirty", "0.0.1+gaaa.dirty", "uncommitted"),
        ("0.0.1", "0.0.1+gbbb", None),  # an installed CLI has no commit to compare
        ("0.0.2", "0.0.1+gbbb", "different release"),
    ],
)
def test_version_note(cli_version, platform_version, expected):
    note = cli._version_note(cli_version, platform_version)
    assert (note is None) if expected is None else (expected in note)


class FakeCloudFormation:
    def __init__(self, outputs):
        self.outputs = outputs

    def describe_stacks(self, StackName):
        return {
            "Stacks": [
                {
                    "StackName": StackName,
                    "StackStatus": "UPDATE_COMPLETE",
                    "CreationTime": datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
                    "LastUpdatedTime": datetime.datetime(2026, 2, 3, tzinfo=datetime.UTC),
                    "Outputs": [
                        {"OutputKey": k, "OutputValue": v} for k, v in self.outputs.items()
                    ],
                }
            ]
        }


class FakeSession:
    def __init__(self, outputs):
        self.cfn = FakeCloudFormation(outputs)

    def client(self, name):
        assert name == "cloudformation"
        return self.cfn


def test_platform_version_reads_the_stack_output():
    info = client.platform_version(FakeSession({"PlatformVersion": "0.0.1+gabc"}), "S")
    assert info == {
        "stack": "S",
        "version": "0.0.1+gabc",
        "status": "UPDATE_COMPLETE",
        "updated": "2026-02-03T00:00:00+00:00",
    }


def test_platform_version_is_none_on_older_platforms():
    assert client.platform_version(FakeSession({}), "S")["version"] is None


def _fake_platform(monkeypatch, outputs):
    import boto3

    monkeypatch.setattr(boto3, "Session", lambda **_: FakeSession(outputs))
    monkeypatch.setattr(version, "full_version", lambda: "0.0.1+gaaa")


def test_version_command_shows_both(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _fake_platform(monkeypatch, {"PlatformVersion": "0.0.1+gbbb"})
    assert cli.main(["version"]) == 0
    out = capsys.readouterr().out
    assert "customer-agent-lab 0.0.1+gaaa" in out
    assert "0.0.1+gbbb (stack CustomerAgentLabPlatform, UPDATE_COMPLETE" in out
    assert "different code" in out


def test_version_command_json_for_an_old_platform(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _fake_platform(monkeypatch, {})
    assert cli.main(["version", "--json", "--stack", "Other"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["cli"] == "0.0.1+gaaa"
    assert out["platform"]["stack"] == "Other" and out["platform"]["version"] is None


def test_version_command_reports_an_unreachable_platform(monkeypatch, tmp_path, capsys):
    import boto3

    def no_stack(**_):
        raise client.CloudError("platform stack X not found")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(version, "full_version", lambda: "0.0.1")
    monkeypatch.setattr(client, "platform_version", lambda *_: no_stack())
    monkeypatch.setattr(boto3, "Session", lambda **_: object())
    assert cli.main(["version"]) == 1
    captured = capsys.readouterr()
    assert "customer-agent-lab 0.0.1" in captured.out
    assert "unavailable: platform stack X not found" in captured.err


@pytest.mark.parametrize(
    ("cli_version", "platform_version", "warned"),
    [
        ("0.1.0", None, False),
        ("0.1.0", "0.1.5+gabc", False),
        ("0.1.0+gaaa.dirty", "0.1.0+gbbb", False),
        ("0.1.0", "0.2.0+gabc", True),
        ("1.0.0+gaaa", "0.9.0", True),
        ("0.1.0", "garbage", False),
    ],
)
def test_mismatch_warning_compares_major_minor(cli_version, platform_version, warned):
    warning = version.mismatch_warning(cli_version, platform_version)
    assert (warning is not None) is warned
    if warned:
        assert f"v{version.release(platform_version)}" in warning


def test_version_command_warns_on_a_minor_mismatch(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _fake_platform(monkeypatch, {"PlatformVersion": "0.9.0+gbbb"})
    assert cli.main(["version"]) == 0
    captured = capsys.readouterr()
    assert "warning: this CLI (0.0.1) and the platform (0.9.0)" in captured.err
    assert "note:" not in captured.out
    assert cli.main(["version", "--json"]) == 0
    assert "different MINOR releases" in json.loads(capsys.readouterr().out)["warning"]


def test_load_platform_reads_the_version():
    outputs = {"BucketName": "b", "CustomerRuntimeArn": "c", "JudgeRuntimeArn": "j"}
    assert client.load_platform(FakeSession(outputs), "S").version is None
    outputs["PlatformVersion"] = "0.1.0+gabc"
    assert client.load_platform(FakeSession(outputs), "S").version == "0.1.0+gabc"


def test_the_version_has_one_source():
    """ADR 0025: pyproject.toml reads the version from __init__.py; it cannot drift."""
    import importlib.metadata
    import re
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())
    assert "version" not in project["project"]
    assert "version" in project["project"]["dynamic"]
    assert project["tool"]["hatch"]["version"]["path"] == "src/customer_agent_lab/__init__.py"
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    assert importlib.metadata.version("customer-agent-lab") == __version__


@pytest.mark.parametrize(
    ("tags", "dirty", "expected"),
    [
        (f"v{__version__}", False, []),
        (f"other\nv{__version__}", False, []),
        ("", False, ["release tag"]),
        (f"v{__version__}", True, ["uncommitted"]),
        ("v0.0.0", True, ["release tag", "uncommitted"]),
    ],
)
def test_deploy_warnings(monkeypatch, tags, dirty, expected):
    monkeypatch.setattr(version, "source_commit", lambda: ("abc123def456", dirty))
    monkeypatch.setattr(version, "_git", lambda *a: tags)
    warnings = version.deploy_warnings()
    assert len(warnings) == len(expected)
    assert all(e in w for e, w in zip(expected, warnings, strict=True))


def test_no_deploy_warnings_outside_a_checkout(monkeypatch):
    monkeypatch.setattr(version, "source_commit", lambda: None)
    assert version.deploy_warnings() == []
