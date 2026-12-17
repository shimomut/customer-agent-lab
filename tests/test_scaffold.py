"""Scaffolding commands (issue #3)."""

import json
import re

import pytest
import yaml

from customer_agent_lab import lab, scaffold
from customer_agent_lab.cli import main


def test_new_test_passes_validate(tmp_path, capsys):
    d = tmp_path / "my-service"
    assert main(["new", str(d)]) == 0
    assert "a complete test" in capsys.readouterr().out
    assert main(["validate", str(d)]) == 0
    settings = lab.test_settings(lab.load(d))
    assert settings["name"] == "my-service" and settings["tags"] == {"product": "my-service"}
    assert settings["product"] == "My Service"
    first = (d / "lab.yaml").read_text().splitlines()[0]
    assert first == f"# yaml-language-server: $schema={scaffold.SCHEMA_BASE_URL}/lab.schema.json"


def test_new_below_shared_settings_writes_only_the_charter(tmp_path, capsys):
    root = tmp_path / "My Product"
    assert main(["new", str(root), "--shared"]) == 0
    assert main(["new", str(root / "first-run")]) == 0
    out = capsys.readouterr().out
    assert "settings shared by the tests below it" in out
    assert "the charter of a test" in out
    text = (root / "first-run" / "lab.yaml").read_text()
    assert "charter:" in text and "\nguide:" not in text
    assert main(["validate", str(root)]) == 0
    assert lab.test_settings(lab.load(root / "first-run"))["tags"] == {"product": "my-product"}


def test_local_schema_points_at_an_existing_file(tmp_path):
    from pathlib import Path
    from urllib.parse import urlparse

    path, _ = scaffold.new_lab(tmp_path / "p", local=True)
    ref = path.read_text().splitlines()[0].split("=", 1)[1]
    assert ref.startswith("file://") and Path(urlparse(ref).path).is_file()


def test_never_overwrites(tmp_path, capsys):
    d = tmp_path / "p"
    scaffold.new_lab(d)
    assert main(["new", str(d)]) == 1
    assert "already exists" in capsys.readouterr().err
    with pytest.raises(scaffold.ScaffoldError, match="already exists"):
        scaffold.new_lab(d, shared=True)


def test_schema_command_prints_the_schema(capsys):
    assert main(["schema", "lab"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "lab.yaml"


def test_skill_prints_and_installs(tmp_path, capsys):
    """#4: the agent skill ships with the package."""
    assert main(["skill"]) == 0
    text = capsys.readouterr().out
    assert text.startswith("---\nname: customer-agent-lab\ndescription: ")
    assert "Never put product insider knowledge" in text
    for command in (
        "customer-agent-lab new",
        "lab.yaml",
        "validate",
        "customer-agent-lab tail",
        "report.md",
    ):
        assert command in text
    assert "references/user-guide.md`: " in text  # where the references are (ADR 0018)
    skills = tmp_path / ".claude" / "skills"
    assert main(["skill", "--install", str(skills)]) == 0
    installed = skills / "customer-agent-lab"
    assert text.startswith((installed / "SKILL.md").read_text())
    assert (installed / "references" / "user-guide.md").read_text().startswith("# User guide")
    assert (installed / "references" / "example" / "first-time-setup" / "lab.yaml").is_file()
    assert main(["skill", "--install", str(skills)]) == 1  # no silent overwrite
    assert main(["skill", "--install", str(skills), "--force"]) == 0


def test_skill_check_warns_about_an_old_copy(tmp_path, capsys, monkeypatch):
    """#42: an installed copy records the CLI version; validate warns when it differs."""
    skills = tmp_path / ".claude" / "skills"
    assert main(["skill", "--check", str(skills)]) == 1  # not installed
    assert main(["skill", "--install", str(skills)]) == 0
    assert main(["skill", "--check", str(skills)]) == 0
    (skills / "customer-agent-lab" / "VERSION").write_text("0.0.0 000000000000\n")
    assert main(["skill", "--check", str(skills)]) == 1
    assert "--force" in capsys.readouterr().out
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lab.yaml").write_text("product: p\n")
    main(["validate", str(tmp_path)])
    assert "warning: the customer-agent-lab skill" in capsys.readouterr().err


def test_skill_install_refuses_to_replace_another_directory(tmp_path):
    (tmp_path / "customer-agent-lab").mkdir()
    assert main(["skill", "--install", str(tmp_path), "--force"]) == 1


# A commented YAML line: a key or a list item after "# ". Prose comments do not match.
_COMMENTED_YAML = re.compile(r"^(\s*)# ( *)((?:[a-z_]+|<[a-z-]+>):(?: |$)|- )(.*)$")


def _uncomment(text: str) -> str:
    """Turn the scaffold's commented examples into settings (#53)."""
    lines = []
    for line in text.splitlines():
        if m := _COMMENTED_YAML.match(line):
            line = m[1] + m[2] + m[3] + m[4]
        lines.append(line)
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("shared", [True, False])
def test_commented_examples_validate_when_uncommented(tmp_path, shared):
    """#53: every commented example in the scaffold uses current fields."""
    path, _ = scaffold.new_lab(tmp_path / "p", shared=shared)
    text = path.read_text()
    uncommented = _uncomment(text)
    assert "node_commands:\n    allowed_commands:" in uncommented
    # Placeholders that a value pattern rejects, filled in as a test author would.
    data = yaml.safe_load(uncommented.replace("<service>:", "sagemaker:"))
    assert data["target"]["node_commands"]["allowed_commands"] == ["nvidia-smi", "sinfo"]
    lab.validate_file(data, str(path))
