"""One set of commands; the backend comes from lab.yaml or --local/--agentcore (ADR 0019).
No AWS calls: boto3 sessions and the platform are faked."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from customer_agent_lab import cli, config, lab
from customer_agent_lab.cli import main
from customer_agent_lab.cloud import client

EXAMPLE = Path(__file__).resolve().parents[1] / "products" / "example"
PLATFORM_ACCOUNT = "111122223333"
TEST_ACCOUNT = "444455556666"
PLATFORM = client.Platform(
    "bucket",
    "arn:c",
    "arn:j",
    "janitor",
    customer_role_arn=f"arn:aws:iam::{PLATFORM_ACCOUNT}:role/customer",
)


@pytest.fixture
def platform(monkeypatch):
    """Fake boto3 sessions and the platform stack; records how they were made."""
    seen: dict = {"sessions": [], "stacks": []}

    class Session:
        def __init__(self, profile_name=None, region_name=None):
            seen["sessions"].append((profile_name, region_name))

        def client(self, name, **kw):
            if name == "sts":  # the platform identity
                return SimpleNamespace(
                    get_caller_identity=lambda: {"Account": PLATFORM_ACCOUNT, "Arn": "arn:x"}
                )
            raise AssertionError(f"unexpected AWS client {name}")

    monkeypatch.setattr("boto3.Session", Session)
    monkeypatch.setattr(
        client, "load_platform", lambda s, stack: seen["stacks"].append(stack) or PLATFORM
    )
    return seen


def _campaign(tmp_path: Path, parent: str) -> Path:
    """A copy of the example test below a lab.yaml with ``parent`` settings."""
    import shutil

    root = tmp_path / "campaign"
    shutil.copytree(EXAMPLE, root / "example")
    (root / "lab.yaml").write_text(parent)
    return root / "example" / "first-time-setup"


def test_schema_accepts_only_known_backends():
    lab.validate_file({"backend": "agentcore"}, "x")
    lab.validate_file({"backend": "local"}, "x")
    with pytest.raises(config.ValidationError):
        lab.validate_file({"backend": "cloud"}, "x")


def test_backend_is_a_cli_default_not_part_of_the_test(tmp_path):
    test = _campaign(tmp_path, "backend: agentcore\n")
    found = lab.load(test)
    assert found.settings["backend"] == "agentcore"
    assert "backend" not in lab.test_settings(found)


def test_backend_cascades_and_options_override(tmp_path, monkeypatch):
    test = _campaign(tmp_path, "backend: agentcore\nrun: {target_profile: tp}\n")
    seen = []
    monkeypatch.setattr(cli, "_run_agentcore", lambda args: seen.append("agentcore") or 0)
    monkeypatch.setattr(
        "customer_agent_lab.runner.run_test", lambda opts: seen.append("local") or []
    )
    assert main(["run", str(test)]) == 0
    assert main(["run", str(test), "--local"]) == 0
    assert main(["run", str(EXAMPLE / "first-time-setup"), "--target-profile", "p"]) == 0
    assert main(["run", str(EXAMPLE / "first-time-setup"), "--agentcore"]) == 0
    assert seen == ["agentcore", "local", "local", "agentcore"]


def test_options_of_the_other_backend_are_rejected(tmp_path, capsys):
    test = _campaign(tmp_path, "backend: agentcore\n")
    assert main(["run", str(test), "--headed", "--repeat", "2"]) == 1
    err = capsys.readouterr().err
    assert "--repeat, --headed only work on the local backend" in err
    assert "uses agentcore (backend in " in err and "campaign/lab.yaml" in err
    assert main(["run", str(EXAMPLE / "first-time-setup"), "--detach"]) == 1
    err = capsys.readouterr().err
    assert "--detach only works on the agentcore backend" in err and "(the default)" in err
    assert main(["run", str(test), "--local", "--stack", "S"]) == 1
    assert "(--local)" in capsys.readouterr().err
    assert main(["cleanup", "--agentcore", "--run-id", "r", "--target-profile", "p"]) == 1
    assert "--target-profile only works on the local backend" in capsys.readouterr().err


def test_lab_yaml_defaults_of_the_other_backend_are_not_an_error(tmp_path, monkeypatch):
    """run: defaults stay in lab.yaml when a test moves to AgentCore."""
    test = _campaign(tmp_path, "backend: agentcore\nrun: {target_profile: tp, model: m}\n")
    seen = []
    monkeypatch.setattr(cli, "_run_agentcore", lambda args: seen.append(args) or 0)
    assert main(["run", str(test)]) == 0
    assert seen[0].target_profile is None and seen[0].model is None
    assert seen[0].stack == cli.DEFAULT_STACK


def test_show_reports_where_backend_came_from(tmp_path, capsys, monkeypatch):
    (tmp_path / "t").mkdir()
    monkeypatch.chdir(tmp_path)
    assert main(["show", "t"]) == 0
    assert "# backend: local (the default; no lab.yaml sets it)" in capsys.readouterr().out
    (tmp_path / "lab.yaml").write_text("backend: agentcore\n")
    assert main(["show", "t"]) == 0
    out = capsys.readouterr().out
    assert "# from lab.yaml\nbackend: agentcore" in out and "the default" not in out
    assert main(["show", "t", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["backend"] == {"value": "agentcore", "from": [str(tmp_path / "lab.yaml")]}


def test_the_cloud_group_is_gone(capsys):
    with pytest.raises(SystemExit):
        main(["cloud", "run", str(EXAMPLE)])
    assert "invalid choice: 'cloud'" in capsys.readouterr().err


def test_platform_commands_take_cloud_defaults(tmp_path, monkeypatch, platform):
    (tmp_path / "lab.yaml").write_text("cloud: {profile: pp, region: us-east-1}\nruns_dir: out\n")
    monkeypatch.chdir(tmp_path)
    seen = []
    monkeypatch.setattr(
        client, "run_status", lambda s, p, run_id, runs: seen.append(runs) or {"state": "running"}
    )
    assert main(["status", "r1", "--json"]) == 0
    assert main(["status", "r1", "--profile", "other", "--stack", "S"]) == 0
    assert platform["sessions"] == [("pp", "us-east-1"), ("other", "us-east-1")]
    assert platform["stacks"] == [cli.DEFAULT_STACK, "S"]
    assert seen[0] == (tmp_path / "out").resolve()


def test_cleanup_dispatches_by_backend(tmp_path, monkeypatch, platform, capsys):
    test = _campaign(tmp_path, "backend: agentcore\n")
    events = []
    monkeypatch.setattr(
        client,
        "invoke_janitor",
        lambda s, p, event: events.append(event) or {"resources": [], "skipped": []},
    )
    assert main(["cleanup", str(test), "--run-id", "r1", "--dry-run"]) == 0
    assert events[-1] == {"dry_run": True, "region": "us-west-2", "run_id": "r1"}
    assert "0 resource(s)" in capsys.readouterr().out
    assert main(["cleanup", "--agentcore", "--sweep", "--ttl-hours", "6", "--json"]) == 0
    assert events[-1] == {"dry_run": False, "sweep": True, "ttl_hours": 6.0}
    assert json.loads(capsys.readouterr().out) == {"resources": [], "skipped": []}
    assert main(["cleanup", "--local", "--run-id", "r1"]) == 1
    assert "needs the test directory" in capsys.readouterr().err


def test_tail_reads_a_local_run_and_falls_back_to_agentcore(
    tmp_path, monkeypatch, platform, capsys
):
    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True)
    entry = {"seq": 1, "kind": "note", "summary": "hello", "recorded_at": "2026-12-16T01:02:03Z"}
    shot = {"seq": 2, "kind": "screenshot", "summary": "page", "path": "evidence/2.png"}
    (run / "journal.jsonl").write_text(json.dumps(entry) + "\n" + json.dumps(shot) + "\n")
    (run / "manifest.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    assert main(["tail", "r1", "--once"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "hello" in lines[0] and "page" in lines[1]
    assert lines[2] == " " * 15 + str(Path("runs/r1/evidence/2.png"))
    assert lines[-1] == "-- run finished (manifest.json written)"
    assert platform["sessions"] == []
    tailed = []
    monkeypatch.setattr(client, "tail_run", lambda s, p, run_id, follow, fmt: tailed.append(run_id))
    assert main(["tail", "r2", "--once"]) == 0
    assert main(["tail", "r1", "--agentcore"]) == 0
    assert tailed == ["r2", "r1"]
    assert main(["tail", "r1", "--local", "--profile", "p"]) == 1


# -- #54 the target account of a run on AgentCore ---------------------------------------

ROLE = f"arn:aws:iam::{TEST_ACCOUNT}:role/customer-like"


@pytest.mark.parametrize(
    ("parent", "account", "role"),
    [
        ("", PLATFORM_ACCOUNT, PLATFORM.customer_role_arn),
        (f"target: {{account_role_arn: '{ROLE}'}}\n", TEST_ACCOUNT, ROLE),
    ],
)
def test_agentcore_check_shows_the_target_account(
    tmp_path, monkeypatch, platform, capsys, parent, account, role
):
    test = _campaign(tmp_path, parent)
    monkeypatch.setattr(client, "start_run", lambda *a, **k: pytest.fail("must not run"))
    assert main(["run", str(test), "--agentcore", "--check", "--model", "m", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["target"] == {"account": account, "role": role}
    assert info["platform"] == {"account": PLATFORM_ACCOUNT, "stack": cli.DEFAULT_STACK}
    assert info["plan"]["repeat"] == 1
    assert main(["run", str(test), "--agentcore", "--check", "--model", "m"]) == 0
    assert f"then add --confirm-account {account}." in capsys.readouterr().out


def test_agentcore_run_honours_confirm_account(tmp_path, monkeypatch, platform, capsys):
    test = _campaign(tmp_path, f"backend: agentcore\ntarget: {{account_role_arn: '{ROLE}'}}\n")
    started = []
    monkeypatch.setattr(client, "start_run", lambda *a, **k: started.append(a) or "r1")
    args = ["run", str(test), "--model", "m", "--detach"]
    assert main([*args, "--confirm-account", PLATFORM_ACCOUNT]) == 1
    err = capsys.readouterr().err
    assert f"Target account: {TEST_ACCOUNT}" in err and f"not {PLATFORM_ACCOUNT}" in err
    assert started == []
    assert main([*args, "--confirm-account", TEST_ACCOUNT, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"run_id": "r1", "state": "running"}
    assert len(started) == 1


@pytest.mark.parametrize(
    ("platform_version", "warned"),
    [("0.2.0+gabc", True), ("0.1.3+gabc", False), (None, False)],
)
def test_agentcore_run_warns_on_a_minor_release_mismatch(
    tmp_path, monkeypatch, platform, capsys, platform_version, warned
):
    """ADR 0025: a CLI and a platform at different MAJOR.MINOR may not work together."""
    import dataclasses

    from customer_agent_lab import version

    test = _campaign(tmp_path, "")
    monkeypatch.setattr(version, "full_version", lambda: "0.1.0")
    deployed = dataclasses.replace(PLATFORM, version=platform_version)
    monkeypatch.setattr(client, "load_platform", lambda s, stack: deployed)
    assert main(["run", str(test), "--agentcore", "--check", "--model", "m", "--json"]) == 0
    err = capsys.readouterr().err
    assert ("warning: this CLI (0.1.0) and the platform (0.2.0)" in err) is warned
