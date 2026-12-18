from pathlib import Path

import pytest

from customer_agent_lab import config, lab
from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt, build_task
from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.runner import RunError, _outcome, resolve_models
from customer_agent_lab.tools.journal import DenyAll, SessionState, make_journal_tools

EXAMPLE = Path(__file__).resolve().parents[1] / "products" / "example"


@pytest.fixture
def settings():
    return lab.test_settings(lab.load(EXAMPLE / "first-time-setup"))


@pytest.fixture
def product(settings):
    return lab.product_view(settings)


@pytest.fixture
def charter(settings):
    return lab.charter_view(settings)


def test_system_prompt_contains_charter_and_rules(product, charter):
    prompt = build_system_prompt(product, charter, "20261209T000000Z-abcdef")
    assert charter["persona"] in prompt
    assert charter["goal"] in prompt
    for item in charter["constraints"]["forbidden_actions"] + charter["exit_criteria"]:
        assert item in prompt
    assert "product=example, run_id=20261209T000000Z-abcdef" in prompt
    assert "us-west-2" in prompt
    assert charter["goal"] in build_task(charter)


def test_resolve_models(product):
    with pytest.raises(RunError, match="placeholders"):
        resolve_models(product, None)
    models = resolve_models(product, "my-model")
    assert models == {
        "customer_agent": "my-model",
        "judge": "my-model",
        "browser_operator": "my-model",
    }


def test_outcome_precedence():
    state = SessionState()
    assert _outcome(state, "end_turn", False, "bye")["status"] == "not_achieved"
    assert _outcome(state, "limit_turns", False, "")["status"] == "budget_exhausted"
    assert _outcome(state, "cancelled", True, "")["summary"] == "Stopped: time limit reached."
    state.outcome, state.summary = "achieved", "done"
    assert _outcome(state, "cancelled", False, "") == {
        "status": "achieved",
        "reported_by": "agent",
        "summary": "done",
    }


def test_journal_tools_record_notes_and_approvals(tmp_path):
    store = EvidenceStore(tmp_path, "r1")
    state = SessionState()
    record_note, review, not_tested, request_approval, _finish = make_journal_tools(
        store, state, DenyAll()
    )
    record_note(kind="doc_gap", detail="The guide does not say which region to use")
    assert request_approval(action="launch GPU", reason="x")["approved"] is False
    not_tested(step="Open Jupyter through a port forward", reason="no_tool", detail="no forward")
    assert state.notes == {"doc_gap": 1, "not_tested": 1}
    assert [i.kind for i in store.items] == ["note", "approval", "note"]
    assert store.items[2].data == {
        "kind": "not_tested",
        "step": "Open Jupyter through a port forward",
        "reason": "no_tool",
        "detail": "no forward",
    }
    assert [n["kind"] for n in review()["notes"]] == ["doc_gap", "not_tested"]


def test_manifest_schema_accepts_minimal_manifest():
    manifest = {
        "run_id": "20261209T000000Z-abcdef",
        "test": {"name": "first-time-setup", "product": "example", "sha256": "0" * 64},
        "guide": [],
        "conditions": {
            "models": {"customer_agent": "m"},
            "region": "us-west-2",
            "stage": "prod",
            "backend": "local",
        },
        "started_at": "2026-12-09T00:00:00Z",
        "ended_at": "2026-12-09T00:01:00Z",
        "outcome": {"status": "achieved", "reported_by": "agent"},
        "items": [
            {
                "seq": 1,
                "kind": "note",
                "summary": "x",
                "recorded_at": "2026-12-09T00:00:30Z",
                "path": None,
                "data": {},
            }
        ],
    }
    config.validate("manifest", manifest)
    manifest["outcome"]["status"] = "maybe"
    with pytest.raises(config.ValidationError):
        config.validate("manifest", manifest)
