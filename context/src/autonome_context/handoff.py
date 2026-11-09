from typing import Literal

from pydantic import BaseModel, Field


class PlanItem(BaseModel):
    item: str
    status: Literal["done", "partial", "skipped", "changed"]
    note: str = ""


class GateResult(BaseModel):
    name: str
    passed: bool
    retries: int = 0
    root_cause: str = ""


class HumanChoice(BaseModel):
    """The human's own words choosing a decision in the conversation."""

    quote: str = Field(min_length=1, max_length=300, pattern=r"^[^\x00-\x1f\x7f]+$",
                       description="what the human said, verbatim, up to 300 characters")


class Decision(BaseModel):
    """A choice the plan and the task did not already make: an alternative weighed, an ambiguity
    resolved. Restating the spec is not a decision."""

    title: str
    rationale: str
    deviation: bool = Field(
        default=False, description="true when the choice departs from the plan or a convention; only these "
                                   "wait for the human's review")
    human_choice: HumanChoice | None = Field(
        default=None, description="set when the human chose this option in the conversation, with their quote")


class Handoff(BaseModel):
    """What one unit of work left behind. Written by an agent other than the one that did the work."""

    project: str
    session_id: str
    feature: str | None = Field(default=None, description="kebab-case slug, e.g. credit-inquiry")
    feature_description: str | None = Field(
        default=None, description="what the feature is, in a sentence; needed only for a feature not yet in the "
                                  "catalog, and ignored in a task's session (it has the task's feature)")
    feature_paths: list[str] = Field(default=[], description="code paths of a new feature")
    layers: list[str] = []
    summary: str
    plan_adherence: list[PlanItem] = []
    gates: list[GateResult] = []
    deviations: list[str] = []
    decisions: list[Decision] = []
    friction: list[str] = []
    adherence_score: float | None = Field(default=None, ge=0, le=1)
    commit_sha: str | None = None
    paths: list[str] = Field(default=[], description="files the session changed, from git (set by the hook, not the writer)")
