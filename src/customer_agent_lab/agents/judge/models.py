"""Structured output the Judge returns. Converted to schema-valid findings by judge.py."""

from __future__ import annotations

from functools import cache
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
    evidence: list[int] = Field(default_factory=list, description="Evidence item numbers.")


class Confirmation(BaseModel):
    """Behavior that worked as stated: not a finding (ADR 0020)."""

    behavior: str = Field(description="What the evidence confirms, in one line.")
    matches: str = Field(
        default="", description="What it matches: a guide section, the charter, or a reference."
    )
    notes: str = ""
    evidence: list[int] = Field(min_length=1, description="Evidence item numbers that show it.")


class Exploration(BaseModel):
    stuck_points: list[str] = Field(default_factory=list)
    guesses_beyond_guide: list[str] = Field(default_factory=list)
    agent_failures: list[str] = Field(default_factory=list)
    focus_coverage: str = Field(default="", description="Which focus areas were exercised.")


class JudgeVerdict(BaseModel):
    goal_achieved: Literal["yes", "partially", "no"]
    goal_assessment: str = Field(description="Reasoning for goal_achieved, citing evidence #s.")
    value_assessment: list[ValueAssessment] = Field(default_factory=list)
    findings: list[JudgedFinding] = Field(
        default_factory=list, description="Problems only. Behavior that worked goes elsewhere."
    )
    confirmations: list[Confirmation] = Field(
        default_factory=list,
        description="Other behavior shown to work as the guide, charter, or references say.",
    )
    exploration: Exploration = Field(default_factory=Exploration)


# --- purpose-specific assessments (ADR 0016) ---------------------------------------------


class DocStep(BaseModel):
    step: str = Field(description="A step the goal needed.")
    status: Literal["covered", "missing", "wrong", "unclear"] = Field(
        description="Whether the guide covered this step, per your own search of the guide."
    )
    guide_reference: str = ""
    notes: str = ""
    evidence: list[int] = Field(default_factory=list)


class DocReviewAssessment(BaseModel):
    doc_coverage: list[DocStep] = Field(description="Every step the goal needed, in order.")


class Reproduction(BaseModel):
    reproduced: Literal["yes", "partially", "no"]
    conditions: str = Field(default="", description="What had to be true for it to happen.")
    steps: list[str] = Field(default_factory=list, description="Minimal steps, from evidence.")
    differences: str = Field(default="", description="How it differed from the report.")
    evidence: list[int] = Field(default_factory=list)


class ReproduceAssessment(BaseModel):
    reproduction: Reproduction


class WorkshopSection(BaseModel):
    name: str = Field(description="Section name as the workshop names it.")
    outcome: Literal["completed", "completed_with_workaround", "not_completed", "not_reached"]
    stuck_points: list[str] = Field(default_factory=list)
    notes: str = ""
    evidence: list[int] = Field(default_factory=list)


class Workshop(BaseModel):
    sections: list[WorkshopSection] = Field(description="Every section, in workshop order.")


class WorkshopAssessment(BaseModel):
    workshop: Workshop


class PermissionCheck(BaseModel):
    action: str = Field(description="The expectation from the charter, as written.")
    expected: Literal["allowed", "denied"]
    observed: Literal["allowed", "denied", "not_tested"]
    probe: str = Field(default="", description="How it was checked.")
    notes: str = ""
    evidence: list[int] = Field(default_factory=list)


class PermissionAssessment(BaseModel):
    permission_checks: list[PermissionCheck]


ASSESSMENTS: dict[str, type[BaseModel]] = {
    "doc-review": DocReviewAssessment,
    "reproduce": ReproduceAssessment,
    "workshop": WorkshopAssessment,
    "permission": PermissionAssessment,
}


@cache
def verdict_model(purpose: str) -> type[JudgeVerdict]:
    """The structured verdict for a purpose: JudgeVerdict plus its assessment, if any."""
    assessment = ASSESSMENTS.get(purpose)
    if assessment is None:
        return JudgeVerdict
    from pydantic import create_model

    return create_model(  # type: ignore[call-overload]
        f"JudgeVerdict_{purpose.replace('-', '_')}",
        __base__=JudgeVerdict,
        assessment=(assessment, Field(description=f"The {purpose} assessment (rubric).")),
    )
