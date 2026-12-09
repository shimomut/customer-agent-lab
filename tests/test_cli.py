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
