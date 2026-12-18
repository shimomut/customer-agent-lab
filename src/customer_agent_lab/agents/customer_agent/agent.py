"""Build the Customer Agent (Strands) from tools and a charter."""

from __future__ import annotations

import time
from typing import Any

from strands import Agent
from strands.hooks import BeforeModelCallEvent, HookRegistry
from strands.models import Model
from strands.tools.executors import SequentialToolExecutor

from customer_agent_lab.agents.customer_agent.prompt import build_system_prompt
from customer_agent_lab.agents.customer_agent.transcript import Transcript, conversation_manager


class TimeLimit:
    """Cancels the next model call once the run's wall-clock budget is spent."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds
        self.hit = False

    def restart(self) -> None:
        self.deadline = time.monotonic() + self.seconds

    def seconds_left(self) -> float:
        return self.deadline - time.monotonic()

    def register_hooks(self, registry: HookRegistry, **_: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._check)

    def _check(self, event: BeforeModelCallEvent) -> None:
        if time.monotonic() >= self.deadline:
            self.hit = True
            event.cancel = "Time limit reached."


def build_customer_agent(
    model: Model,
    tools: list[Any],
    product: dict[str, Any],
    charter: dict[str, Any],
    run_id: str,
    hooks: list[Any],
    callback_handler: Any = None,
    console: bool = False,
    scripts: bool = False,
    environment: list[dict[str, Any]] | None = None,
    method: str | None = None,
    workspace_files: list[str] | None = None,
    transcript: Transcript | None = None,
    shells: bool = False,
) -> Agent:
    kwargs: dict[str, Any] = {}
    if callback_handler is not None:
        kwargs["callback_handler"] = callback_handler
    if transcript is not None:
        hooks = [*hooks, transcript]
    return Agent(
        model=model,
        tools=tools,
        system_prompt=build_system_prompt(
            product,
            charter,
            run_id,
            console=console,
            scripts=scripts,
            shells=shells,
            environment=environment,
            method=method,
            workspace_files=workspace_files,
        ),
        hooks=hooks,
        # Summarize the oldest messages only when the context window overflows (ADR 0023).
        conversation_manager=conversation_manager(transcript),
        name="customer-agent",
        # A customer acts one step at a time; concurrent tool calls also make the
        # evidence order ambiguous (e.g. a read racing a delete).
        tool_executor=SequentialToolExecutor(),
        trace_attributes={"run_id": run_id, "product": product["id"], "charter": charter["id"]},
        **kwargs,
    )
