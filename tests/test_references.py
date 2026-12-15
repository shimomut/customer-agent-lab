"""Judge-only reference material (issue #10, ADR 0009, ADR 0013)."""

import pytest

from customer_agent_lab import references
from customer_agent_lab.agents.judge.judge import build_judge_prompt, load_rubric
from customer_agent_lab.cli import main

PRODUCT = {"guide": [{"type": "url", "value": "https://docs.example.com"}]}


@pytest.fixture
def bundle(tmp_path):
    """The references part of a run's inputs bundle."""
    d = tmp_path / "run" / "inputs"
    (d / "references").mkdir(parents=True)
    (d / "references" / "behavior.md").write_text("Scaling takes about 5 minutes.\n")
    (d / "references" / "expected.json").write_text('{"replicas": 3}\n')
    return d


def test_names_without_duplicates():
    product = {"judge_references": ["references/a.md", "references/b.md"]}
    charter = {"references": ["references/b.md", "references/c.md"]}
    assert references.names(product, charter) == [
        "references/a.md",
        "references/b.md",
        "references/c.md",
    ]
    assert references.names({}, {}) == []


def test_resolve_and_load(bundle):
    charter = {"references": ["references/behavior.md", "references/expected.json"]}
    paths = references.resolve(bundle, PRODUCT, charter)
    assert [p.name for p in paths] == ["behavior.md", "expected.json"]
    refs = references.load(bundle.parent)
    assert [r.name for r in refs] == ["behavior.md", "expected.json"]
    assert refs[1].text == '{"replicas": 3}\n' and len(refs[1].sha256) == 64
    assert references.load(bundle.parent.parent / "no-run") == []


@pytest.mark.parametrize(
    ("name", "content", "match"),
    [
        ("references/missing.md", None, "not found"),
        ("guide/x.md", None, "invalid reference path"),
        ("references/../rubric.md", None, "invalid reference path"),
        ("references/bin.dat", b"\xff\xfe", "UTF-8"),
        ("references/big.md", b"x" * (references.MAX_TOTAL_BYTES + 1), "limit"),
    ],
)
def test_resolve_rejects_unusable_files(bundle, name, content, match):
    if content is not None:
        (bundle / name).write_bytes(content)
    with pytest.raises(references.ReferenceError, match=match):
        references.resolve(bundle, PRODUCT, {"references": [name]})


def test_judge_prompt_includes_references_only_when_given(bundle):
    charter = {"persona": "p", "goal": "g", "purpose": "test"}
    plain = build_judge_prompt(charter, load_rubric("test"))
    assert "Reference material" not in plain
    (bundle / "references" / "expected.json").unlink()
    prompt = build_judge_prompt(charter, load_rubric("test"), references.load(bundle.parent))
    assert "# Reference material (for you only)" in prompt
    assert "## behavior.md" in prompt and "about 5 minutes" in prompt


def test_validate_checks_reference_files(tmp_path, capsys):
    d = tmp_path / "demo"
    d.mkdir()
    (d / "lab.yaml").write_text(
        "product: Demo\nguide: [{type: url, value: https://docs.example.com}]\n"
        "target: {regions: [us-west-2]}\nallowed_domains: [docs.example.com]\n"
        "budget: {max_usd_per_run: 1, max_minutes_per_run: 5}\ntags: {product: demo}\n"
        "model: {customer_agent: m, judge: m}\n"
        "charter: {persona: p, goal: g, exit_criteria: [done]}\nreferences: [notes.md]\n"
    )
    assert main(["validate", str(d)]) == 1
    assert "notes.md" in capsys.readouterr().err
    (d / "notes.md").write_text("n")
    assert main(["validate", str(d)]) == 0
