"""Structured output the Judge returns. Converted to schema-valid findings by judge.py."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Severity = Literal["critical", "high", "medium", "low", "info"]
Category = Literal["bug", "documentation", "ux", "security", "cost", "agent-failure"]
SEVERITY_ORDER: tuple[Severity, ...] = ("critical", "high", "medium", "low", "info")


class JudgedFinding(BaseModel):
    severity: Severity
    category: Category
    title: str = Field(description="One line naming the problem.")
    goal_impact: str = Field(description="How this affected reaching the goal.")
    steps_to_reproduce: list[str] = Field(default_factory=list)
    expected: str = Field(default="", description="What the guide says should happen.")
    actual: str = Field(description="What actually happened, per the evidence.")
    guide_reference: str = Field(default="", description="Guide URL and heading, if any.")
    evidence_seqs: list[int] = Field(min_length=1, description="Evidence item numbers cited.")
    recommendation: str = ""
    confidence: Literal["medium", "low"] = Field(
        description="medium if the evidence clearly shows it; low if it is an inference."
    )


class ValueAssessment(BaseModel):
    value: str
    experienced: Literal["yes", "partially", "no", "not_tested"]
    notes: str


class Exploration(BaseModel):
    stuck_points: list[str] = Field(default_factory=list)
    guesses_beyond_guide: list[str] = Field(default_factory=list)
    agent_failures: list[str] = Field(default_factory=list)
    focus_coverage: str = Field(default="", description="Which focus areas were exercised.")


class JudgeVerdict(BaseModel):
    goal_achieved: Literal["yes", "partially", "no"]
    goal_assessment: str = Field(description="Reasoning for goal_achieved, citing evidence #s.")
    value_assessment: list[ValueAssessment] = Field(default_factory=list)
    findings: list[JudgedFinding] = Field(default_factory=list)
    exploration: Exploration = Field(default_factory=Exploration)
