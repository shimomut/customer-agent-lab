from pathlib import Path

from customer_agent_lab.cli import main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_validate_sample_product_dir():
    assert main(["validate", str(REPO_ROOT / "products" / "example")]) == 0


def test_validate_reports_invalid_charter(tmp_path):
    (tmp_path / "charters").mkdir()
    (tmp_path / "product.yaml").write_text(
        (REPO_ROOT / "products" / "example" / "product.yaml").read_text()
    )
    (tmp_path / "charters" / "bad.yaml").write_text("id: bad\npurpose: test\n")
    assert main(["validate", str(tmp_path)]) == 1


def test_report_requires_judged_run(tmp_path, capsys):
    assert main(["report", str(tmp_path)]) == 1
    assert "has not been judged yet" in capsys.readouterr().err


def test_run_needs_exactly_one_charter_option(capsys):
    import pytest

    for argv in (
        ["run", "p", "--target-profile", "t"],
        ["run", "p", "--target-profile", "t", "--charter", "c", "--charter-file", "f"],
    ):
        with pytest.raises(SystemExit):
            main(argv)
    assert "--charter" in capsys.readouterr().err


def test_charter_file_refs_are_checked_against_the_product(tmp_path, capsys):
    """A charter file outside the product still has to name existing rubrics/fixtures."""
    charter = tmp_path / "one-off.yaml"
    charter.write_text(
        "id: one-off\npurpose: test\npersona: p\ngoal: g\nexit_criteria: [done]\nrubric: nope\n"
    )
    argv = [
        "run",
        str(REPO_ROOT / "products" / "example"),
        "--charter-file",
        str(charter),
        "--target-profile",
        "t",
    ]
    assert main(argv) == 1
    assert "rubric" in capsys.readouterr().err


def test_judge_does_not_assume_a_repository_checkout(tmp_path, monkeypatch):
    """#6: judging an installed-tool run never searches <repo>/products."""
    import inspect

    from customer_agent_lab.agents.judge import judge

    assert "repo_root" not in inspect.signature(judge.judge_run).parameters
    assert "repo_root" not in inspect.signature(judge.load_charter_for_run).parameters


def test_test_account_template_is_available_without_a_clone(tmp_path, capsys):
    """#7: test-account owners get the template from the installed CLI."""
    import yaml

    assert main(["test-account", "template"]) == 0
    out = capsys.readouterr().out
    assert out == (REPO_ROOT / "infra" / "test_account" / "template.yaml").read_text()
    dest = tmp_path / "t.yaml"
    assert main(["test-account", "template", "--output", str(dest)]) == 0

    class CfnLoader(yaml.SafeLoader):  # accept !Ref, !Sub, ... without touching SafeLoader
        pass

    CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)
    assert "Resources" in yaml.load(dest.read_text(), Loader=CfnLoader)
