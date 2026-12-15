"""Judge-only reference material (issue #10, ADR 0009)."""

import pytest

from customer_agent_lab import references
from customer_agent_lab.agents.judge.judge import build_judge_prompt, load_rubric, rubric_label
from customer_agent_lab.cli import main

PRODUCT = {"guide": [{"type": "url", "value": "https://docs.example.com"}]}


@pytest.fixture
def product_dir(tmp_path):
    d = tmp_path / "p"
    (d / "references").mkdir(parents=True)
    (d / "references" / "behavior.md").write_text("Scaling takes about 5 minutes.\n")
    (d / "references" / "expected.json").write_text('{"replicas": 3}\n')
    return d


def test_names_merge_product_and_charter_without_duplicates():
    product = {"judge_references": ["a.md", "b.md"]}
    assert references.names(product, {"references": ["b.md", "c.md"]}) == ["a.md", "b.md", "c.md"]
    assert references.names({}, {}) == []


def test_snapshot_and_load(product_dir, tmp_path):
    run_dir = tmp_path / "run"
    product = {**PRODUCT, "judge_references": ["behavior.md"]}
    names = references.snapshot(product_dir, product, {"references": ["expected.json"]}, run_dir)
    assert names == ["behavior.md", "expected.json"]
    refs = references.load(run_dir)
    assert [r.name for r in refs] == ["behavior.md", "expected.json"]
    assert refs[1].text == '{"replicas": 3}\n' and len(refs[1].sha256) == 64
    assert references.load(tmp_path / "no-run") == []


@pytest.mark.parametrize(
    ("name", "content", "match"),
    [
        ("missing.md", None, "not found"),
        ("../x", None, "invalid reference name"),
        ("bin.dat", b"\xff\xfe", "UTF-8"),
        ("big.md", b"x" * (references.MAX_TOTAL_BYTES + 1), "limit"),
    ],
)
def test_resolve_rejects_unusable_files(product_dir, name, content, match):
    if content is not None:
        (product_dir / "references" / name).write_bytes(content)
    with pytest.raises(references.ReferenceError, match=match):
        references.resolve(product_dir, PRODUCT, {"references": [name]})


@pytest.mark.parametrize(
    "product",
    [
        {"guide": [{"type": "file", "value": "references/behavior.md"}]},
        {"guide": [{"type": "file", "value": "./rubrics/test.md"}]},
        {**PRODUCT, "workspace": "references"},
    ],
)
def test_agent_inputs_must_not_be_judge_only(product):
    with pytest.raises(references.ReferenceError, match="must not see"):
        references.check_agent_inputs(product)


def test_agent_inputs_elsewhere_are_fine():
    references.check_agent_inputs({"guide": [{"type": "file", "value": "docs/guide.md"}]})


def test_judge_prompt_includes_references_only_when_given(product_dir, tmp_path):
    charter = {"persona": "p", "goal": "g", "purpose": "test"}
    plain = build_judge_prompt(charter, load_rubric("test"))
    assert "Reference material" not in plain
    run_dir = tmp_path / "run"
    references.snapshot(product_dir, PRODUCT, {"references": ["behavior.md"]}, run_dir)
    prompt = build_judge_prompt(charter, load_rubric("test"), references.load(run_dir))
    assert "# Reference material (for you only)" in prompt
    assert "## behavior.md" in prompt and "about 5 minutes" in prompt


def test_rubric_label(tmp_path):
    charter = {"purpose": "test"}
    assert rubric_label(charter, tmp_path) == "test (built-in)"
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "rubric.md").write_text("r")
    assert rubric_label(charter, tmp_path) == "test (product)"
    assert rubric_label({**charter, "rubric": "plan"}, tmp_path) == "plan (charter)"


def test_validate_checks_reference_files(tmp_path, capsys):
    d = tmp_path / "demo"
    (d / "charters").mkdir(parents=True)
    (d / "product.yaml").write_text(
        "id: demo\nname: Demo\nguide: [{type: url, value: https://docs.example.com}]\n"
        "target: {regions: [us-west-2]}\nallowed_domains: [docs.example.com]\n"
        "budget: {max_usd_per_run: 1, max_minutes_per_run: 5}\ntags: {product: demo}\n"
        "model: {customer_agent: m, judge: m}\n"
    )
    (d / "charters" / "c.yaml").write_text(
        "id: c\npurpose: test\npersona: p\ngoal: g\nexit_criteria: [done]\nreferences: [notes.md]\n"
    )
    assert main(["validate", str(d)]) == 1
    assert "references/notes.md not found" in capsys.readouterr().err + capsys.readouterr().out
    (d / "references").mkdir()
    (d / "references" / "notes.md").write_text("n")
    assert main(["validate", str(d)]) == 0
