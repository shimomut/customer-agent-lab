"""The Customer Agent's conversation: kept within the context window, and recorded in full.

The agent keeps its context with Strands' ``SummarizingConversationManager`` (ADR 0023):
nothing changes until the model reports a context window overflow; then the oldest
messages, except the task (pinned) and the most recent ones, are replaced by a summary.

:class:`Transcript` appends every message to ``agent_transcript.jsonl`` as it is added,
so the run folder holds the full conversation whatever the model still sees, and keeps
it if the run crashes. Summaries and truncations are events in the same file. The file
is for people investigating the agent; it is never given to the Judge (D3).

Line format (one JSON object per line, masked like all evidence)::

    {"seq": 1, "type": "message", "recorded_at": ..., "turn": 0, "role": "user", "content": [...]}
    {"seq": 9, "type": "summarized", "recorded_at": ..., "turn": 57, "reason": "overflow",
     "messages_summarized": 34, "summarized_seqs": [2, ...], "includes_previous_summary": false,
     "summary": [...]}
    {"seq": 12, "type": "truncated", "recorded_at": ..., "turn": 60, "reason": "overflow"}

``turn`` is the number of model replies (assistant messages) so far; a tool result
belongs to the turn that asked for it.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from strands.agent.conversation_manager import SummarizingConversationManager
from strands.hooks import HookRegistry, MessageAddedEvent

from customer_agent_lab.evidence import TRANSCRIPT_FILE, EvidenceStore, utcnow

# ADR 0023. Pin the task (the first message); keep the last 10 tool turns as they are;
# summarize 40% of the history per overflow, so a long run summarizes rarely.
PIN_FIRST = 1
PRESERVE_RECENT_MESSAGES = 20
SUMMARY_RATIO = 0.4

SUMMARIZATION_PROMPT = """\
You summarize the earlier part of a customer's working session so that the customer \
can continue it. The customer is following a product's documentation to reach a goal.

Write a structured bullet-point summary in the third person. Do not respond \
conversationally and do not address anyone.

Keep, exactly as they appeared:
- Names, IDs, ARNs (masked placeholders as they are), regions, URLs, and file paths of \
everything created, used, or deleted, and its last known state.
- Which guide pages and sections were read, and what they said that matters for the goal.
- Commands and actions that were run and their results, including errors and their \
messages. Do not assume a command failed unless the result says so.
- What was already tried and did not work, and why.
- Notes recorded (stuck points, guesses beyond the guide, documentation gaps).
- Progress towards the goal and the exit criteria, and what was planned next.

Format:
## Progress
## Resources
## Guide
## Commands and results
## Tried and failed
## Notes recorded
## Next steps"""


def _message_ids(messages: list[dict[str, Any]]) -> list[int]:
    return [id(m) for m in messages]


def _content_dump(messages: list[dict[str, Any]]) -> str:
    """Role and content only: pinning changes a message's metadata, not what the model sees."""
    return json.dumps(
        [{"role": m.get("role"), "content": m.get("content")} for m in messages], default=str
    )


class Transcript:
    """Strands hook provider that appends the conversation to ``agent_transcript.jsonl``."""

    def __init__(self, store: EvidenceStore) -> None:
        self.path = store.run_dir / TRANSCRIPT_FILE
        self.masker = store.masker
        self.turn = 0
        self.messages = 0
        self.summarizations: list[dict[str, Any]] = []
        self.truncations = 0
        self._seq = 0
        self._seq_of: dict[int, int] = {}  # id(message) -> seq of its line
        self._keep: list[Any] = []  # keeps recorded messages alive, so their ids stay unique
        self._lock = threading.Lock()

    def register_hooks(self, registry: HookRegistry, **_: Any) -> None:
        registry.add_callback(MessageAddedEvent, lambda event: self.add_message(event.message))

    def _write(self, entry: dict[str, Any]) -> int:
        """Append one line (masked). Returns its seq. Caller holds the lock."""
        self._seq += 1
        line = {"seq": self._seq, "type": entry.pop("type"), "recorded_at": utcnow(), **entry}
        raw = json.dumps(line, ensure_ascii=False, default=str)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(self.masker.mask(raw) + "\n")
        return self._seq

    def add_message(self, message: dict[str, Any]) -> None:
        with self._lock:
            if message.get("role") == "assistant":
                self.turn += 1
            self.messages += 1
            seq = self._write(
                {
                    "type": "message",
                    "turn": self.turn,
                    "role": message.get("role"),
                    "content": message.get("content", []),
                }
            )
            self._seq_of[id(message)] = seq
            self._keep.append(message)

    def summarized(
        self,
        removed: list[dict[str, Any]],
        summary: dict[str, Any],
        reason: str,
    ) -> None:
        """Record that ``removed`` messages were replaced by ``summary``."""
        with self._lock:
            seqs = [self._seq_of[id(m)] for m in removed if id(m) in self._seq_of]
            event = {
                "turn": self.turn,
                "reason": reason,
                "messages_summarized": len(seqs),
                "summarized_seqs": seqs,
                "includes_previous_summary": len(seqs) < len(removed),
            }
            self.summarizations.append(event)
            self._write({"type": "summarized", **event, "summary": summary.get("content", [])})

    def truncated(self, reason: str) -> None:
        """Record that Strands shortened large text blocks instead of summarizing."""
        with self._lock:
            self.truncations += 1
            self._write({"type": "truncated", "turn": self.turn, "reason": reason})

    def context(self) -> dict[str, Any]:
        """Counts for manifest.json ``context`` (no conversation content; D3)."""
        with self._lock:
            out: dict[str, Any] = {
                "turns": self.turn,
                "messages": self.messages,
                "summarizations": len(self.summarizations),
                "summarized_at_turns": [s["turn"] for s in self.summarizations],
                "messages_summarized": sum(s["messages_summarized"] for s in self.summarizations),
            }
            if self.truncations:
                out["truncations"] = self.truncations
            return out


class RecordingSummarizingManager(SummarizingConversationManager):
    """``SummarizingConversationManager`` that records each reduction in the transcript."""

    def __init__(self, transcript: Transcript | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.transcript = transcript

    def reduce_context(self, agent: Any, e: Exception | None = None, **kwargs: Any) -> None:
        before = list(agent.messages)
        before_dump = _content_dump(before)
        super().reduce_context(agent, e, **kwargs)
        if self.transcript is None:
            return
        reason = "overflow" if e is not None else "proactive"
        before_ids, after_ids = set(_message_ids(before)), set(_message_ids(agent.messages))
        added = [m for m in agent.messages if id(m) not in before_ids]
        if added:  # the summary is the only message the manager adds
            removed = [m for m in before if id(m) not in after_ids]
            self.transcript.summarized(removed, added[0], reason)
        elif _content_dump(agent.messages) != before_dump:
            self.transcript.truncated(reason)


def conversation_manager(transcript: Transcript | None = None) -> RecordingSummarizingManager:
    """The Customer Agent's conversation manager (ADR 0023)."""
    return RecordingSummarizingManager(
        transcript,
        summary_ratio=SUMMARY_RATIO,
        preserve_recent_messages=PRESERVE_RECENT_MESSAGES,
        summarization_system_prompt=SUMMARIZATION_PROMPT,
        pin_first=PIN_FIRST,
    )
