"""TAB completion through argcomplete's environment variables (#46)."""

import os
import subprocess
import sys

import pytest

RUN_ID = "20261216T000000Z-abcdef"


def complete(line: str, cwd) -> list[str]:
    """What the shell would offer for ``line`` with the cursor at its end."""
    out = cwd / ".completions"
    env = {
        **os.environ,
        "_ARGCOMPLETE": "1",
        "_ARGCOMPLETE_IFS": "\n",
        "_ARGCOMPLETE_STDOUT_FILENAME": str(out),
        "COMP_LINE": line,
        "COMP_POINT": str(len(line)),
    }
    subprocess.run(
        [sys.executable, "-m", "customer_agent_lab.cli"], cwd=cwd, env=env, check=True, timeout=60
    )
    return [c.rstrip(" ") for c in out.read_text().split("\n")]


@pytest.fixture
def workdir(tmp_path):
    (tmp_path / "runs" / RUN_ID).mkdir(parents=True)
    (tmp_path / "runs" / "aggregates").mkdir()
    (tmp_path / "products" / "t").mkdir(parents=True)
    (tmp_path / "products.txt").write_text("not a directory")
    return tmp_path


def test_subcommands_and_options(workdir):
    commands = complete("customer-agent-lab ", workdir)
    for name in ("run", "cleanup", "status", "finish", "tail", "fetch", "schedule", "judge"):
        assert name in commands
    assert "cloud" not in commands
    assert complete("customer-agent-lab st", workdir) == ["status"]
    assert complete("customer-agent-lab run --ag", workdir) == ["--agentcore"]
    assert "--utc" in complete("customer-agent-lab tail x --", workdir)
    assert complete("customer-agent-lab schema m", workdir) == ["manifest"]


def test_directory_arguments_complete_directories_only(workdir):
    assert complete("customer-agent-lab validate prod", workdir) == ["products/"]
    assert complete("customer-agent-lab run products/", workdir) == ["products/t/"]


def test_run_directories_and_run_ids_come_from_runs(workdir):
    assert complete("customer-agent-lab judge ", workdir)[-1] == f"runs/{RUN_ID}/"
    assert f"runs/{RUN_ID}/" in complete("customer-agent-lab report r", workdir)
    assert RUN_ID in complete("customer-agent-lab tail ", workdir)
    assert "aggregates" not in complete("customer-agent-lab status ", workdir)
