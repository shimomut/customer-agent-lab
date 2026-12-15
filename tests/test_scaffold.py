"""Scaffolding commands (issue #3)."""

import json

import pytest

from customer_agent_lab import config, scaffold
from customer_agent_lab.cli import main


def test_new_product_and_charter_pass_validate(tmp_path, capsys):
    d = tmp_path / "my-service"
    assert main(["new", "product", str(d)]) == 0
    assert main(["new", "charter", str(d), "first-run"]) == 0
    assert main(["validate", str(d)]) == 0
    product = config.load_product(d / "product.yaml")
    assert product["id"] == "my-service" and product["tags"] == {"product": "my-service"}
    assert product["name"] == "My Service"
    first = (d / "product.yaml").read_text().splitlines()[0]
    assert (
        first == f"# yaml-language-server: $schema={scaffold.SCHEMA_BASE_URL}/product.schema.json"
    )
    assert config.load_charter(d / "charters" / "first-run.yaml")["id"] == "first-run"
    assert "next: customer-agent-lab validate" in capsys.readouterr().out


def test_local_schema_points_at_an_existing_file(tmp_path):
    from pathlib import Path
    from urllib.parse import urlparse

    d = tmp_path / "p"
    scaffold.new_product(d, local=True)
    ref = (d / "product.yaml").read_text().splitlines()[0].split("=", 1)[1]
    assert ref.startswith("file://") and Path(urlparse(ref).path).is_file()


def test_never_overwrites(tmp_path, capsys):
    d = tmp_path / "p"
    scaffold.new_product(d)
    assert main(["new", "product", str(d)]) == 1
    assert "already exists" in capsys.readouterr().err
    scaffold.new_charter(d, "c")
    with pytest.raises(scaffold.ScaffoldError, match="already exists"):
        scaffold.new_charter(d, "c")


@pytest.mark.parametrize(
    ("call", "match"),
    [
        (lambda t: scaffold.new_product(t / "Bad_Name"), "--id"),
        (
            lambda t: (
                scaffold.new_product(t / "x", product_id="ok", name="Ok")
                and scaffold.new_charter(t / "x", "Not_OK")
            ),
            "charter id",
        ),
        (lambda t: scaffold.new_charter(t / "empty", "c"), "no product.yaml"),
    ],
)
def test_rejects_bad_input(tmp_path, call, match):
    with pytest.raises(scaffold.ScaffoldError, match=match):
        call(tmp_path)


def test_schema_command_prints_the_schema(capsys):
    assert main(["schema", "charter"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "Charter"


def test_skill_prints_and_installs(tmp_path, capsys):
    """#4: the agent skill ships with the package."""
    assert main(["skill"]) == 0
    text = capsys.readouterr().out
    assert text.startswith("---\nname: customer-agent-lab\ndescription: ")
    assert "Never put product insider knowledge" in text
    for command in ("new product", "validate", "cloud tail", "report.md"):
        assert command in text
    skills = tmp_path / ".claude" / "skills"
    assert main(["skill", "--install", str(skills)]) == 0
    assert (skills / "customer-agent-lab" / "SKILL.md").read_text() == text
    assert main(["skill", "--install", str(skills)]) == 1  # no silent overwrite
    assert main(["skill", "--install", str(skills), "--force"]) == 0
