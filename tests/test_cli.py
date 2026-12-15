from pathlib import Path

from customer_agent_lab.cli import main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_validate_sample_product_dir():
    assert main(["validate", str(REPO_ROOT / "products" / "example")]) == 0


def test_validate_reports_invalid_charter(tmp_path, capsys):
    (tmp_path / "lab.yaml").write_text("charter: {persona: p, purpose: nope}\n")
    assert main(["validate", str(tmp_path)]) == 1
    assert "purpose" in capsys.readouterr().err


def test_validate_reports_incomplete_test(tmp_path, capsys):
    (tmp_path / "t").mkdir()
    assert main(["validate", str(tmp_path / "t")]) == 1
    assert "no lab.yaml" in capsys.readouterr().err


def test_report_requires_judged_run(tmp_path, capsys):
    assert main(["report", str(tmp_path)]) == 1
    assert "has not been judged yet" in capsys.readouterr().err


def test_run_needs_a_target_profile(tmp_path, capsys):
    test = REPO_ROOT / "products" / "example" / "first-time-setup"
    assert main(["run", str(test)]) == 1
    assert "--target-profile" in capsys.readouterr().err


def test_run_takes_defaults_from_lab_yaml(tmp_path, monkeypatch):
    """ADR 0013: run: and runs_dir in lab.yaml are CLI defaults; options win."""
    from customer_agent_lab import runner

    root = tmp_path / "campaign"
    test = root / "t"
    test.mkdir(parents=True)
    (root / "lab.yaml").write_text(
        "run: {target_profile: tp, platform_profile: pp, bedrock_region: us-east-1}\n"
        "runs_dir: out\n"
    )
    seen = []
    monkeypatch.setattr(runner, "run_test", lambda opts: seen.append(opts) or [])
    assert main(["run", str(test)]) == 0
    assert main(["run", str(test), "--target-profile", "other", "--runs-dir", "x"]) == 0
    first, second = seen
    assert (first.target_profile, first.platform_profile, first.bedrock_region) == (
        "tp",
        "pp",
        "us-east-1",
    )
    assert first.runs_root == (root / "out").resolve()
    assert second.target_profile == "other" and second.runs_root == Path("x")


def test_show_prints_merged_settings_with_origins(tmp_path, capsys, monkeypatch):
    (tmp_path / "lab.yaml").write_text("budget: {max_usd_per_run: 5, max_minutes_per_run: 30}\n")
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "lab.yaml").write_text("budget: {max_minutes_per_run: 10}\n")
    monkeypatch.chdir(tmp_path)
    assert main(["show", "t"]) == 0
    out = capsys.readouterr().out
    assert (
        "# from lab.yaml + t/lab.yaml\nbudget:\n  max_usd_per_run: 5\n  max_minutes_per_run: 10"
        in out
    )
    assert "not a complete test; missing: product" in out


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
