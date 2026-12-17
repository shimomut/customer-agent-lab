"""The Customer Agent's live transcript and conversation manager (#50, ADR 0023). No model calls."""

import json
from types import SimpleNamespace

import pytest
from strands import Agent
from strands.models import Model
from strands.types.exceptions import ContextWindowOverflowException

from customer_agent_lab.agents.customer_agent import transcript as tr
from customer_agent_lab.evidence import TRANSCRIPT_FILE, EvidenceStore, Masker
from customer_agent_lab.report import context_line


@pytest.fixture
def store(tmp_path):
    masker = Masker()
    masker.add_account("123456789012")
    return EvidenceStore(tmp_path, "20261216T000000Z-abcdef", masker)


def lines(store):
    return [json.loads(x) for x in (store.run_dir / TRANSCRIPT_FILE).read_text().splitlines()]


def conversation(tool_turns: int, big: bool = False) -> list[dict]:
    """The task, then ``tool_turns`` toolUse/toolResult pairs."""
    msgs = [{"role": "user", "content": [{"text": "Task: do the thing"}]}]
    for n in range(tool_turns):
        msgs.append(
            {
                "role": "assistant",
                "content": [{"toolUse": {"toolUseId": f"t{n}", "name": "run", "input": {}}}],
            }
        )
        text = ("x" * 5000) if big else f"result {n}"
        msgs.append(
            {
                "role": "user",
                "content": [{"toolResult": {"toolUseId": f"t{n}", "content": [{"text": text}]}}],
            }
        )
    return msgs


def test_messages_are_appended_with_turns_and_masked(store):
    t = tr.Transcript(store)
    for m in conversation(2):
        t.add_message(m)
    got = lines(store)
    assert [(x["seq"], x["type"], x["role"], x["turn"]) for x in got] == [
        (1, "message", "user", 0),
        (2, "message", "assistant", 1),
        (3, "message", "user", 1),
        (4, "message", "assistant", 2),
        (5, "message", "user", 2),
    ]
    t.add_message({"role": "assistant", "content": [{"text": "acct 123456789012"}]})
    assert lines(store)[-1]["content"] == [{"text": "acct <account-id>"}]
    assert t.context() == {
        "turns": 3,
        "messages": 6,
        "summarizations": 0,
        "summarized_at_turns": [],
        "messages_summarized": 0,
    }


def test_summarization_keeps_the_task_and_is_recorded(store, monkeypatch):
    t = tr.Transcript(store)
    msgs = conversation(30)
    for m in msgs:
        t.add_message(m)
    agent = SimpleNamespace(messages=list(msgs))
    manager = tr.conversation_manager(t)
    summary = {"role": "user", "content": [{"text": "## Progress\n- summary of 123456789012"}]}
    monkeypatch.setattr(manager, "_generate_summary", lambda *a, **kw: summary)

    manager.reduce_context(agent, e=ContextWindowOverflowException("full"))

    assert agent.messages[0] is msgs[0]  # pinned task
    assert agent.messages[1] is summary
    assert len(agent.messages) >= tr.PRESERVE_RECENT_MESSAGES + 2
    [event] = [x for x in lines(store) if x["type"] == "summarized"]
    assert event["turn"] == 30 and event["reason"] == "overflow"
    removed = len(msgs) - len(agent.messages) + 1  # the summary replaced them
    assert event["messages_summarized"] == removed
    assert event["summarized_seqs"] == list(range(2, 2 + removed))
    assert event["includes_previous_summary"] is False
    assert event["summary"] == [{"text": "## Progress\n- summary of <account-id>"}]
    assert len([x for x in lines(store) if x["type"] == "message"]) == len(msgs)  # full record

    second = {"role": "user", "content": [{"text": "second summary"}]}
    monkeypatch.setattr(manager, "_generate_summary", lambda *a, **kw: second)
    for m in conversation(5)[1:]:
        t.add_message(m)
        agent.messages.append(m)
    manager.reduce_context(agent, e=ContextWindowOverflowException("full"))
    last = [x for x in lines(store) if x["type"] == "summarized"][-1]
    assert last["includes_previous_summary"] is True and last["turn"] == 35
    ctx = t.context()
    assert ctx["summarizations"] == 2 and ctx["summarized_at_turns"] == [30, 35]
    assert ctx["messages_summarized"] == event["messages_summarized"] + last["messages_summarized"]


def test_truncation_fallback_is_recorded(store, monkeypatch):
    t = tr.Transcript(store)
    msgs = conversation(30, big=True)
    agent = SimpleNamespace(messages=list(msgs))
    manager = tr.conversation_manager(t)

    def overflow(*a, **kw):
        raise ContextWindowOverflowException("summary too big")

    monkeypatch.setattr(manager, "_generate_summary", overflow)
    manager.reduce_context(agent, e=ContextWindowOverflowException("full"))
    assert [x["type"] for x in lines(store)] == ["truncated"]
    assert t.context()["truncations"] == 1


def test_failed_reduction_is_not_recorded(store):
    t = tr.Transcript(store)
    agent = SimpleNamespace(messages=conversation(2))  # fewer than the preserved messages
    with pytest.raises(ContextWindowOverflowException):
        tr.conversation_manager(t).reduce_context(agent, e=ContextWindowOverflowException("full"))
    assert not (store.run_dir / TRANSCRIPT_FILE).exists()
    assert t.context()["summarizations"] == 0


class OverflowOnceModel(Model):
    """Overflows on the first agent call; then summarizes, then answers."""

    def __init__(self):
        self.calls = []

    def update_config(self, **kw):
        pass

    def get_config(self):
        return {}

    def structured_output(self, *a, **kw):
        raise NotImplementedError

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
        self.calls.append(system_prompt)
        if len(self.calls) == 1:
            raise ContextWindowOverflowException("input is too long")
        text = "the summary" if system_prompt == tr.SUMMARIZATION_PROMPT else "done"
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockDelta": {"delta": {"text": text}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}


def test_strands_agent_records_messages_and_summary(store):
    """The hook and manager as Strands calls them, with a fake model."""
    t = tr.Transcript(store)
    model = OverflowOnceModel()
    agent = Agent(
        model=model,
        messages=conversation(30),
        hooks=[t],
        conversation_manager=tr.conversation_manager(t),
        callback_handler=None,
    )
    agent("continue")
    assert model.calls[1] == tr.SUMMARIZATION_PROMPT  # the summary uses the same model
    kinds = [(x["type"], x.get("role")) for x in lines(store)]
    assert kinds == [
        ("message", "user"),  # "continue"
        ("summarized", None),
        ("message", "assistant"),  # "done"
    ]
    assert agent.messages[0]["content"] == [{"text": "Task: do the thing"}]
    assert agent.messages[1]["content"] == [{"text": "the summary"}]


def test_context_line():
    assert context_line(None) == "n/a"
    assert context_line({"turns": 12, "summarizations": 0}) == "full conversation (12 turns)"
    line = context_line(
        {
            "turns": 140,
            "summarizations": 2,
            "summarized_at_turns": [57, 110],
            "messages_summarized": 93,
        }
    )
    assert line == (
        "summarized 2 times, first after turn 57 of 140 (then after 110); "
        "93 messages replaced by summaries (see `agent_transcript.jsonl`)"
    )
    once = context_line(
        {"turns": 80, "summarizations": 1, "summarized_at_turns": [70], "messages_summarized": 40}
    )
    assert once.startswith("summarized once, first after turn 70 of 80;")
    assert "shortened 1 time(s)" in context_line(
        {"turns": 3, "summarizations": 0, "truncations": 1}
    )
