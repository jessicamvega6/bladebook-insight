"""The request and response shapes of the API that BladeBook calls.

BladeBook invokes the API Lambda directly (IAM `lambda:InvokeFunction`), so there is no HTTP
layer: the request is one JSON object with an `action`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .export import Key, Period
from .insight import Category, Fact, InsightId, Outcome, Target


class Action(StrEnum):
    LIST = "LIST"
    SET_IMPLEMENTED = "SET_IMPLEMENTED"
    DISMISS = "DISMISS"


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Action
    coachKey: Key
    insightId: InsightId | None = None
    implemented: bool | None = None


class InsightView(BaseModel):
    insightId: InsightId
    period: Period
    createdAt: str
    category: Category
    target: Target
    title: str
    recommendation: str
    rationale: str
    estimatedMonthlyImpactMinor: int | None
    evidence: list[Fact]
    implemented: bool
    implementedAt: str | None
    retainUntil: str
    dismissible: bool
    outcome: Outcome | None


class ListResponse(BaseModel):
    lastRunAt: str | None
    lastRunPeriod: Period | None
    noNewInsight: bool = Field(description="True when the latest run finished and added nothing new")
    insights: list[InsightView]


class ErrorResponse(BaseModel):
    error: Literal["BAD_REQUEST", "NOT_FOUND", "NOT_DISMISSIBLE", "INTERNAL"]
    message: str
