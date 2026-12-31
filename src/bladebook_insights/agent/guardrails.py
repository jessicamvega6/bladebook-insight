"""Checks on what the model wrote before any of it is stored or shown to a coach.

Nothing here trusts the model. A submission that fails goes back to it once with the reasons;
after that, whatever still fails is dropped.
"""

from __future__ import annotations

import re
from collections import Counter

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..dto.export import Weekday
from ..dto.insight import Category, Verdict
from .context import RunContext


class CandidateInsight(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category
    weekday: Weekday | None = Field(default=None, description="The weekday this is about, if one.")
    start_hour: int | None = Field(default=None, ge=0, le=23,
                                   description="The hour (0-23) the block starts in, if this is about one block.")
    block_seq: int | None = Field(default=None, ge=1, le=10_000,
                                  description="The block's block_seq, whenever this is about one block. Leave "
                                              "weekday empty when it is about the block on all its days.")
    title: str = Field(min_length=8, max_length=90, description="What to do, in under 90 characters.")
    recommendation: str = Field(min_length=20, max_length=500, description="The action, concretely.")
    rationale: str = Field(min_length=20, max_length=700, description="Why, with the numbers, in plain words.")
    estimated_monthly_impact_minor: int | None = Field(
        default=None, ge=0, le=100_000_00, description="Your estimate of extra monthly revenue, in cents.")
    evidence: list[str] = Field(min_length=1, max_length=6, description="Fact keys you relied on.")


class SubmitInsights(BaseModel):
    """Finish the run. Call exactly once, with every new insight, or an empty list if none."""

    model_config = ConfigDict(extra="forbid")
    insights: list[CandidateInsight] = Field(max_length=10)


class RecordOutcome(BaseModel):
    """Record whether an implemented suggestion helped, using get_outcome_evidence."""

    model_config = ConfigDict(extra="forbid")
    insight_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    verdict: Verdict
    explanation: str = Field(min_length=20, max_length=600)


# Two insights may share a category and target, so a coach can be given two different actions for the same
# time: one may not be doable this month. Whether two of them say the same thing is the analyst's to avoid.
MAX_PER_TARGET = 2

_UNSAFE = [
    ("an email address", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("a phone number", re.compile(r"\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")),
    ("a link", re.compile(r"https?://|www\.", re.I)),
    ("an internal id", re.compile(r"\b[0-9a-f]{16,}\b")),
    ("a fact key", re.compile(r"\b\d{4}-\d{2}\.[a-z_]+\.")),
    ("markup", re.compile(r"<[^>]+>|\[[^\]]+\]\([^)]+\)")),
]


# Price rises are switched off: BladeBook has no local rates, so the agent has nothing to judge a realistic
# amount against. Wording is all there is to check, so this is a net with holes, backed by the instructions.
# "rate" alone would catch "fill rate" and "cancellation rate", so only a rate that is plainly a price counts.
_PRICE = r"(?:price|prices|pricing|(?:hourly|lesson|your)\s+rates?|fees?\s+per\s+lesson)"
_UP = r"(?:rais\w+|increas\w+|higher|hik\w+|bump\w*|put(?:ting)?\s+up|lift\w*|premium)"
_PRICE_RISE = re.compile(
    rf"\b{_UP}\b[^.!?]{{0,40}}\b{_PRICE}\b|\b{_PRICE}\b[^.!?]{{0,25}}\b{_UP}\b|\bcharg\w+\s+more\b|"
    rf"\bput\w*\s+(?:your\s+|the\s+)?{_PRICE}\s+up\b", re.I)


def suggests_price_rise(text: str) -> bool:
    return bool(_PRICE_RISE.search(text))


def unsafe_text(text: str) -> str | None:
    """Names the first thing in `text` that must not reach a coach's screen, or None."""
    for label, pattern in _UNSAFE:
        if pattern.search(text):
            return label
    return None


def check_submission(raw: dict, ctx: RunContext) -> tuple[list[dict], list[str]]:
    """Returns the insights that passed, and one message per problem for the model to fix."""
    try:
        submission = SubmitInsights.model_validate(raw)
    except ValidationError as error:
        return [], [f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()[:8]]
    problems: list[str] = []
    passed: list[dict] = []
    seen: Counter[tuple] = Counter()
    if len(submission.insights) > ctx.max_insights:
        problems.append(f"At most {ctx.max_insights} insights; you sent {len(submission.insights)}. Keep the best.")

    for index, item in enumerate(submission.insights[: ctx.max_insights]):
        errors = []
        missing = [key for key in item.evidence if key not in ctx.facts]

        if missing:
            errors.append(f"evidence keys not seen in any tool result: {missing}")

        for name in ("title", "recommendation", "rationale"):
            found = unsafe_text(getattr(item, name))
            if found:
                errors.append(f"{name} contains {found}; which is unsafe text. Remove it")

        if any(suggests_price_rise(getattr(item, name)) for name in ("title", "recommendation")):
            errors.append("price rises are not offered: there are no local rates to judge an amount against. "
                          "Drop this insight or give different advice")

        if item.start_hour is not None and item.weekday is None:
            errors.append("start_hour needs a weekday")

        if item.block_seq is not None and item.block_seq not in ctx.block_seqs:
            ##could the seq be one of last months and wouldnt that be ok
            errors.append(f"block_seq {item.block_seq} is not one of this month's blocks")

        mark = (item.category, item.weekday, item.start_hour, item.block_seq)   ## need a better name then mark

        seen[mark] += 1

        if seen[mark] > MAX_PER_TARGET:
            errors.append(f"more than {MAX_PER_TARGET} insights with this category and target; keep the best "
                          f"{MAX_PER_TARGET}, and only if they are different actions")

        if errors:
            problems += [f"insights[{index}]: {message}" for message in errors]
        else:
            passed.append(item.model_dump(mode="json"))

    owed = [key for key in ctx.awaiting_outcome if key not in ctx.outcome_recorded]

    if owed:
        problems.append(f"Record an outcome first for: {owed}")

    return passed, problems


def check_outcome(raw: dict, ctx: RunContext) -> tuple[dict | None, str | None]:
    try:
        outcome = RecordOutcome.model_validate(raw)
    except ValidationError as error:
        return None, "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()[:4])
    evidence = ctx.outcome_evidence.get(outcome.insight_id)

    if evidence is None:
        return None, f"No implemented insight {outcome.insight_id} is awaiting an outcome."

    if outcome.insight_id not in ctx.outcome_seen:
        return None, "Call get_outcome_evidence for this insight first."

    if outcome.verdict.value != evidence["verdict"]:
        return None, f"The evidence gives {evidence['verdict']}, not {outcome.verdict.value}. Use the evidence."

    found = unsafe_text(outcome.explanation)

    if found:
        return None, f"explanation contains {found}; remove it"

    return outcome.model_dump(mode="json"), None
