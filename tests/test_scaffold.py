"""Scaffolding commands (issue #3)."""

import json

import pytest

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
    for command in ("customer-agent-lab new", "lab.yaml", "validate", "cloud tail", "report.md"):
        assert command in text
    skills = tmp_path / ".claude" / "skills"
    assert main(["skill", "--install", str(skills)]) == 0
    assert (skills / "customer-agent-lab" / "SKILL.md").read_text() == text
    assert main(["skill", "--install", str(skills)]) == 1  # no silent overwrite
    assert main(["skill", "--install", str(skills), "--force"]) == 0
