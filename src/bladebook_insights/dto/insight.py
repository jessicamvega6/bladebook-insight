"""Insights, runs and outcomes as the service stores and returns them."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .export import Key, Period, Weekday

RETAIN_DAYS = 60

InsightId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]


class Category(StrEnum):
    FILL_EMPTY_SLOTS = "FILL_EMPTY_SLOTS"
    TRIM_DEAD_HOURS = "TRIM_DEAD_HOURS"
    ADD_CAPACITY = "ADD_CAPACITY"
    REDUCE_FAMILY_CANCELLATIONS = "REDUCE_FAMILY_CANCELLATIONS"
    REDUCE_COACH_CANCELLATIONS = "REDUCE_COACH_CANCELLATIONS"
    PRICING = "PRICING"
    TIME_OFF_PLANNING = "TIME_OFF_PLANNING"
    RETENTION = "RETENTION"
    CONCENTRATION_RISK = "CONCENTRATION_RISK"
    COLLECT_PAYMENTS = "COLLECT_PAYMENTS"


class Verdict(StrEnum):
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    NEUTRAL = "NEUTRAL"
    PENDING = "PENDING"


class RunStatus(StrEnum):
    STARTED = "STARTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Target(Model):
    """What part of the week an insight is about. Empty means the whole business."""

    weekday: Weekday | None = None
    startHour: int | None = Field(default=None, ge=0, le=23)
    # The block's number in the coach's weekly schedule. BladeBook uses it to show the block's own name,
    # which never leaves BladeBook. Without a weekday, the insight is about the block on all its days.
    blockSeq: int | None = Field(default=None, ge=1, le=10_000)

    def label(self) -> str:
        if self.weekday is None:
            return "ALL" if self.blockSeq is None else f"B{self.blockSeq}"
        return self.weekday.value if self.startHour is None else f"{self.weekday.value}@{self.startHour:02d}"


class Fact(Model):
    """A number the code computed and the agent cited. The value never comes from the model."""

    key: str = Field(max_length=120)
    value: float | int | str


class Outcome(Model):
    verdict: Verdict
    explanation: str = Field(max_length=600)
    baselinePeriod: Period
    comparedPeriod: Period | None = None
    baselineDailyRevenueMinor: int | None = None
    comparedDailyRevenueMinor: int | None = None
    changePct: float | None = None
    assessedAt: str


class Insight(Model):
    insightId: InsightId
    coachKey: Key
    period: Period
    createdAt: str
    retainUntil: str
    category: Category
    target: Target = Field(default_factory=Target)
    title: str = Field(max_length=90)
    recommendation: str = Field(max_length=500)
    rationale: str = Field(max_length=700)
    estimatedMonthlyImpactMinor: int | None = Field(default=None, ge=0, le=100_000_00)
    evidence: list[Fact] = Field(default_factory=list, max_length=8)
    implemented: bool = False
    implementedAt: str | None = None
    dismissedAt: str | None = None
    outcome: Outcome | None = None

    @property
    def fingerprint(self) -> str:
        return f"{self.category.value}|{self.target.label()}"


class Run(Model):
    coachKey: Key
    period: Period
    status: RunStatus
    startedAt: str
    completedAt: str | None = None
    newInsightCount: int = 0
    duplicateCount: int = 0
    rejectedCount: int = 0
    outcomeCount: int = 0
    modelTurns: int = 0
    inputTokens: int = 0
    outputTokens: int = 0
    models: dict[str, str] = Field(default_factory=dict)
    # The code's git commit and a fingerprint of what the models were told: see agent/version.py.
    # Empty on runs recorded before the stamp existed.
    agent: dict[str, str] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=300)
