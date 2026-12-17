"""Pinned AWS CLI in the sandbox and client versions in the run conditions (#55, ADR 0021).

No network: the install script is checked as text, the zip extraction runs on a local
archive, and the sandbox is a fake.
"""

import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from customer_agent_lab import config, lab, runner
from customer_agent_lab.agents.judge.judge import build_judge_prompt, load_rubric
from customer_agent_lab.report import clients_line
from customer_agent_lab.tools.agentcore_backends import CodeInterpreterRunner
from customer_agent_lab.tools.sandbox_tools import (
    _ZIP_EXTRACT_ALL,
    AWS_CLI_DIR,
    TOOLS_DIR,
    AwsCli,
    aws_cli_from,
    aws_cli_install_script,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "products" / "example"
SHA = "ab" * 32


def _settings():
    return lab.test_settings(lab.load(EXAMPLE / "first-time-setup"))


def test_schema_accepts_a_pinned_cli_and_rejects_bad_pins():
    product = _settings()
    product["target"]["aws_cli"] = {"version": "2.41.1", "sha256": SHA}
    config.validate("lab", product)
    product["target"]["aws_cli"]["arch"] = "x86_64"
    config.validate("lab", product)
    for bad in (
        {"version": "2.41.1"},  # sha256 is required
        {"version": "1.40.0", "sha256": SHA},  # v2 only
        {"version": "latest", "sha256": SHA},
        {"version": "2.41.1", "sha256": "short"},
        {"version": "2.41.1", "sha256": SHA, "arch": "arm64"},
        {"version": "2.41.1", "sha256": SHA, "url": "https://x.example.com/a.zip"},
    ):
        product["target"]["aws_cli"] = bad
        with pytest.raises(config.ValidationError):
            config.validate("lab", product)


def test_pin_builds_the_official_archive_url_for_the_arch():
    assert aws_cli_from(None) is None
    assert aws_cli_from({}) is None
    cli = aws_cli_from({"version": "2.41.1", "sha256": SHA.upper()})
    assert cli == AwsCli("2.41.1", SHA, "aarch64")
    assert cli.url == "https://awscli.amazonaws.com/awscli-exe-linux-aarch64-2.41.1.zip"
    x86 = aws_cli_from({"version": "2.41.1", "sha256": SHA, "arch": "x86_64"})
    assert x86.url.endswith("/awscli-exe-linux-x86_64-2.41.1.zip")
    with pytest.raises(ValueError, match="arch"):
        aws_cli_from({"version": "2.41.1", "sha256": SHA, "arch": "arm64"})


def test_install_script_checks_arch_and_sha256_before_unpacking():
    script = aws_cli_install_script(AwsCli("2.41.1", SHA))
    lines = script.splitlines()
    assert lines[0] == "set -euo pipefail"
    assert '"$(uname -m)" != aarch64' in lines[1]

    def at(fragment):
        return next(i for i, line in enumerate(lines) if fragment in line)

    assert at("curl -fsSL --proto =https") < at("sha256sum -c") < at("zipfile") < at("install")
    assert f"echo {SHA}" in lines[at("sha256sum -c")]
    assert "awscli-exe-linux-aarch64-2.41.1.zip" in lines[at("curl")]
    assert f"aws/install -i {AWS_CLI_DIR} -b {TOOLS_DIR} --update" in script
    assert "sudo" not in script


def test_zip_extraction_keeps_executable_bits(tmp_path):
    archive = tmp_path / "awscliv2.zip"
    with zipfile.ZipFile(archive, "w") as z:
        info = zipfile.ZipInfo("aws/install")
        info.external_attr = 0o755 << 16
        z.writestr(info, "#!/bin/sh\necho installed\n")
        z.writestr("aws/README.md", "readme")
    out = tmp_path / "out"
    out.mkdir()
    subprocess.run([sys.executable, "-I", "-c", _ZIP_EXTRACT_ALL, archive, out], check=True)
    assert os.stat(out / "aws/install").st_mode & stat.S_IXUSR
    assert (out / "aws/README.md").read_text() == "readme"


class FakeCI:
    """A sandbox that answers aws --version and the python library probe."""

    def __init__(self, aws="aws-cli/2.41.1 Python/3.13.7 Linux/6.1 exe/aarch64", libs=None):
        self.commands: list[str] = []
        self.aws, self.libs = aws, libs if libs is not None else {"boto3": None}

    def start(self, **kw):
        pass

    def stop(self):
        pass

    def invoke(self, method, params):
        command = params.get("command", "")
        self.commands.append(command)
        stdout = ""
        if "--version" in command:
            stdout = self.aws + "\n"
        elif "importlib.metadata" in command:
            stdout = json.dumps({"boto3": None, "botocore": None, **self.libs}) + "\n"
        content = {"stdout": stdout, "stderr": "", "exitCode": 0}
        return {"stream": [{"result": {"structuredContent": content}}]}


def test_runner_installs_the_pinned_cli_first_and_puts_it_on_path():
    fake = FakeCI()
    ci = CodeInterpreterRunner(
        "ci-1", "us-west-2", "us-west-2", client=fake, aws_cli=AwsCli("2.41.1", SHA)
    )
    ci.run(["aws", "sts", "get-caller-identity"], 60)
    assert "awscli-exe-linux-aarch64-2.41.1.zip" in fake.commands[0]
    assert f"PATH={TOOLS_DIR}:" in fake.commands[1]


def test_runner_without_a_pin_uses_the_sandbox_cli():
    fake = FakeCI()
    ci = CodeInterpreterRunner("ci-1", "us-west-2", "us-west-2", client=fake)
    ci.run(["aws", "sts", "get-caller-identity"], 60)
    assert len(fake.commands) == 1 and "PATH=" not in fake.commands[0]


def test_install_failure_fails_the_run_start():
    class Failing(FakeCI):
        def invoke(self, method, params):
            content = {"stdout": "", "stderr": "sha256 mismatch", "exitCode": 1}
            return {"stream": [{"result": {"structuredContent": content}}]}

    ci = CodeInterpreterRunner(
        "ci-1", "us-west-2", "us-west-2", client=Failing(), aws_cli=AwsCli("2.41.1", SHA)
    )
    with pytest.raises(RuntimeError, match=r"AWS CLI 2\.41\.1"):
        ci.run(["aws", "--version"], 60)


def test_sandbox_client_versions():
    ci = CodeInterpreterRunner("ci-1", "us-west-2", "us-west-2", client=FakeCI())
    assert runner.client_versions(ci, "agentcore") == {
        "aws_cli": "aws-cli/2.41.1 Python/3.13.7 Linux/6.1 exe/aarch64",
        "aws_cli_source": "sandbox",
        "boto3": None,
        "botocore": None,
    }
    fake = FakeCI(libs={"boto3": "1.40.0", "botocore": "1.40.0"})
    ci = CodeInterpreterRunner("ci-1", "us-west-2", "us-west-2", client=fake)
    got = runner.client_versions(ci, "agentcore", pinned=True)
    assert got["aws_cli_source"] == "pinned" and got["boto3"] == "1.40.0"


def test_local_client_versions(monkeypatch):
    monkeypatch.setattr(runner.shutil, "which", lambda name: None)
    assert runner.client_versions(None, "local") == {}
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/usr/local/bin/aws")
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            returncode=0, stdout="aws-cli/2.41.1 Python/3.13.7 Darwin/25 exe/arm64\n", stderr=""
        ),
    )
    assert runner.client_versions(None, "local") == {
        "aws_cli": "aws-cli/2.41.1 Python/3.13.7 Darwin/25 exe/arm64",
        "aws_cli_source": "local",
    }


def test_manifest_schema_accepts_clients():
    schema = config.load_schema("manifest")
    clients = schema["properties"]["conditions"]["properties"]["clients"]
    assert set(clients["properties"]) == {"aws_cli", "aws_cli_source", "boto3", "botocore"}


def test_clients_line_and_judge_prompt():
    clients = {
        "aws_cli": "aws-cli/2.36.35 Python/3.13 Linux/6.1",
        "aws_cli_source": "sandbox",
        "boto3": None,
    }
    line = clients_line(clients)
    want = "`aws-cli/2.36.35 Python/3.13 Linux/6.1` (the sandbox's own), boto3 not installed"
    assert line == want
    charter = {"persona": "p", "goal": "g", "exit_criteria": ["x"], "purpose": "test"}
    prompt = build_judge_prompt(charter, load_rubric("test"), clients=clients)
    assert "# Client versions (run conditions)" in prompt and line in prompt
    assert "Client versions" not in build_judge_prompt(charter, load_rubric("test"))


@pytest.mark.parametrize("purpose", ["test", "doc-review", "reproduce", "workshop", "permission"])
def test_built_in_rubrics_treat_old_clients_as_run_conditions(purpose):
    assert "Client-side errors from an old client are run conditions" in load_rubric(purpose)


def test_report_lists_clients_under_run_conditions():
    from customer_agent_lab.report import render

    manifest = {
        "run_id": "20261216T000000Z-abcdef",
        "test": {"name": "t", "product": "p", "sha256": "0" * 64},
        "guide": [],
        "conditions": {
            "models": {"customer_agent": "m1"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "agentcore",
            "clients": {"aws_cli": "aws-cli/2.41.1", "aws_cli_source": "pinned", "boto3": "1.40"},
        },
        "started_at": "s",
        "ended_at": "e",
        "outcome": {"status": "achieved"},
        "items": [],
    }
    config.validate("manifest", manifest)
    report = {
        "run_id": "20261216T000000Z-abcdef",
        "judged_at": "j",
        "judge": {"model": "jm", "rubric": "test (built-in)"},
        "goal_achieved": "yes",
        "goal_assessment": "ok",
        "findings": [],
        "needs_human_confirmation": [],
    }
    md = render(manifest, report)
    conditions = md.split("## 2. Run conditions")[1].split("## 3.")[0]
    assert "- Clients: `aws-cli/2.41.1` (pinned by target.aws_cli), boto3 `1.40`" in conditions
