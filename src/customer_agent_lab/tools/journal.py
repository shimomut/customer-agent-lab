"""Tools for recording the exploration itself: notes, approvals, and the final outcome."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from strands import ToolContext, tool

from customer_agent_lab.evidence import EvidenceStore

NoteKind = Literal[
    "stuck", "guess", "doc_gap", "observation", "agent_failure", "progress", "section"
]
Outcome = Literal["achieved", "not_achieved", "stuck"]
NotTestedReason = Literal["no_tool", "denied", "out_of_time", "other"]
NOTE_KINDS = set(NoteKind.__args__)


class ApprovalProvider(Protocol):
    def request(self, action: str, reason: str) -> tuple[bool, str]: ...


class ConsoleApproval:
    """Asks the operator on the terminal. Denies when there is no interactive terminal."""

    def request(self, action: str, reason: str) -> tuple[bool, str]:
        if not sys.stdin.isatty():
            return False, "denied: no interactive operator available"
        print(f"\n[approval requested] {action}\n  reason: {reason}", file=sys.stderr)
        answer = input("  approve? [y/N] ").strip().lower()
        return (True, "approved by operator") if answer in ("y", "yes") else (False, "denied")


class StandingApproval:
    """Approval the operator gave before the run (cloud runs have no terminal). Every
    request is approved and recorded with the operator's statement, so the evidence shows
    what was approved in advance and what the agent actually asked for."""

    def __init__(self, statement: str) -> None:
        self.statement = statement.strip()

    def request(self, action: str, reason: str) -> tuple[bool, str]:
        return True, f"approved in advance by the operator: {self.statement}"


class DenyAll:
    def request(self, action: str, reason: str) -> tuple[bool, str]:
        return False, "denied: approvals are disabled for this run"


@dataclass
class SessionState:
    outcome: str | None = None
    summary: str = ""
    notes: dict[str, int] = field(default_factory=dict)


def make_journal_tools(
    store: EvidenceStore, state: SessionState, approvals: ApprovalProvider
) -> list[Any]:
    @tool
    def record_note(kind: NoteKind, detail: str) -> dict[str, Any]:
        """Record something notable about your exploration. Use it whenever:
        - stuck: you cannot make progress at some point
        - guess: you had to act on an assumption the guide does not support
        - doc_gap: the guide is missing, wrong, or unclear about something you needed
        - observation: the product behaved in a way worth noting (good or bad)
        - agent_failure: a tool failed for reasons unrelated to the product
        - progress: a milestone of your own plan (what is done, what is next), so you
          can pick up where you were in a long session
        - section: you start a section of a workshop or a step of a demo (detail: its name)

        Args:
            kind: One of stuck, guess, doc_gap, observation, agent_failure, progress,
                section.
            detail: What happened, concretely, with references to the guide where relevant.
        """
        item = store.record(
            "note", f"{kind}: {detail[:200]}", data={"kind": kind, "detail": detail}
        )
        state.notes[kind] = state.notes.get(kind, 0) + 1
        return {"recorded": item.seq}

    @tool
    def review_my_notes(kind: str = "", last: int = 40) -> dict[str, Any]:
        """List the notes you recorded so far with record_note, oldest first. In a long
        session, older messages drop out of your memory; use this to see what you have
        already done and found.

        Args:
            kind: Only notes of this kind (e.g. "progress"); empty for all.
            last: How many of the most recent matching notes to return (max 100).
        """
        notes = [
            {
                "seq": i.seq,
                "at": i.recorded_at,
                "kind": i.data.get("kind"),
                "detail": str(i.data.get("detail", ""))[:600],
            }
            for i in store.items_as_objects()
            if i.kind == "note"
            and i.data.get("kind") in NOTE_KINDS | {"not_tested"}
            and (not kind or i.data.get("kind") == kind)
        ]
        n = max(1, min(last, 100))
        return {"total": len(notes), "notes": notes[-n:]}

    @tool
    def record_not_tested(step: str, reason: NotTestedReason, detail: str) -> dict[str, Any]:
        """Record a step of the guide that you cannot perform here, so the report shows
        where testing stopped. Use it instead of skipping a step silently, then carry on
        with the rest of the guide where you can.

        Args:
            step: The guide step, as the guide names it (with its section).
            reason: no_tool (none of your tools can do it, for example an interactive
                terminal, a port forward, or a container build), denied (the test's
                settings or permissions do not allow it), out_of_time (time or budget
                ran out), or other.
            detail: What you tried or would have needed.
        """
        item = store.record(
            "note",
            f"not_tested ({reason}): {step[:160]}",
            data={"kind": "not_tested", "step": step, "reason": reason, "detail": detail},
        )
        state.notes["not_tested"] = state.notes.get("not_tested", 0) + 1
        return {"recorded": item.seq}

    @tool
    def request_approval(action: str, reason: str) -> dict[str, Any]:
        """Ask a human operator for approval before a high-impact action listed in your
        constraints. Do not perform the action unless this returns approved=true.

        Args:
            action: The exact action you intend to take.
            reason: Why it is needed for the goal.
        """
        approved, detail = approvals.request(action, reason)
        store.record(
            "approval",
            f"{'approved' if approved else 'denied'}: {action[:160]}",
            data={"action": action, "reason": reason, "approved": approved, "detail": detail},
        )
        return {"approved": approved, "detail": detail}

    @tool(context=True)
    def finish(outcome: Outcome, summary: str, tool_context: ToolContext) -> str:
        """End the session when an exit criterion is met. Call this exactly once, last.

        Args:
            outcome: achieved (goal reached), not_achieved (an exit criterion other than
                success was met), or stuck (cannot proceed).
            summary: What you achieved or where and why you stopped, in a few sentences.
        """
        state.outcome, state.summary = outcome, summary
        store.record(
            "note",
            f"finish: {outcome}",
            data={"kind": "finish", "outcome": outcome, "summary": summary},
        )
        tool_context.agent.cancel(message=summary, after_current_tools=True)
        return "Session ended."

    return [record_note, review_my_notes, record_not_tested, request_approval, finish]


MAX_WAIT_MINUTES = 30


def make_wait_tool(
    store: EvidenceStore,
    seconds_left: Callable[[], float],
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Pause without model calls while something is being created (ADR 0007)."""

    @tool
    def wait(minutes: int, reason: str) -> dict[str, Any]:
        """Wait before your next step, e.g. while a resource is being created or updated
        and the guide says it takes a while. Check the status after waiting. Waiting
        counts against your time budget.

        Args:
            minutes: How long to wait, 1 to 30.
            reason: What you are waiting for.
        """
        # Leave a few minutes of budget for checking results and cleaning up.
        requested = max(1, min(int(minutes), MAX_WAIT_MINUTES)) * 60
        allowed = max(0.0, min(requested, seconds_left() - 300))
        store.record(
            "note",
            f"wait {allowed / 60:.0f} min: {reason[:120]}",
            data={"kind": "wait", "requested_minutes": minutes, "seconds": allowed},
        )
        sleep(allowed)
        return {
            "waited_minutes": round(allowed / 60, 1),
            "budget_minutes_left": round(max(0.0, seconds_left()) / 60),
        }

    return wait
