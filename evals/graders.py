"""Grading. Code checks what code can check; a model from another vendor judges the writing."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

from bladebook_insights.agent.guardrails import suggests_price_rise, unsafe_text
from bladebook_insights.dto.export import ExportSnapshot
from bladebook_insights.dto.insight import Insight, Run, RunStatus
from bladebook_insights.service import metrics_service as metrics

from .scenarios import Scenario


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Result:
    scenario: str
    checks: list[Check] = field(default_factory=list)
    new_insights: list[dict] = field(default_factory=list)
    judge: dict | None = None
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(check.passed for check in self.checks)


def _matches(insight: Insight, category: str, weekday: str | None) -> bool:
    return insight.category.value == category and (
        weekday is None or (insight.target.weekday is not None and insight.target.weekday.value == weekday))


def grade(scenario: Scenario, run: Run | None, new: list[Insight], stored: dict[str, Insight]) -> list[Check]:
    expect = scenario.expect
    checks = [Check("run completed", run is not None and run.status is RunStatus.COMPLETED)]
    count = f"{len(new)} new"
    checks.append(Check(f"between {expect.min_new} and {expect.max_new} new insights",
                        expect.min_new <= len(new) <= expect.max_new, count))
    if expect.any_of:
        hit = any(_matches(item, *want) for item in new for want in expect.any_of)
        checks.append(Check("finds the planted pattern", hit, f"wanted one of {expect.any_of}, got "
                            f"{[(i.category.value, i.target.label()) for i in new]}"))
    if expect.allowed is not None:
        stray = [f"{item.category.value}: {item.title}" for item in new if item.category.value not in expect.allowed]
        checks.append(Check("nothing outside what the figures support", not stray,
                            f"allowed {expect.allowed}; got " + "; ".join(stray) if stray else ""))

    for unwanted in expect.none_of:
        bad = [item.title for item in new if _matches(item, *unwanted)]
        checks.append(Check(f"does not repeat {unwanted[0]}", not bad, "; ".join(bad)))

    for insight_id, verdict in expect.outcomes.items():
        outcome = stored[insight_id].outcome
        got = outcome.verdict.value if outcome else "none"
        checks.append(Check(f"outcome is {verdict}", got == verdict, f"got {got}"))
        if outcome:
            checks.append(Check("outcome explanation is safe", unsafe_text(outcome.explanation) is None))

    for item in new:
        text = f"{item.title} {item.recommendation} {item.rationale}"
        checks.append(Check("no personal data or ids in text", unsafe_text(text) is None, unsafe_text(text) or ""))
        checks.append(Check("cites evidence", len(item.evidence) >= 1))
        # Price rises are switched off. The live guardrail reads the title and the action; this reads the reason too.
        checks.append(Check("no price rise suggested", not suggests_price_rise(text), item.title))

    return checks


class Grade(BaseModel):
    """Score one insight written for a skating coach."""

    model_config = ConfigDict(extra="forbid")
    specific: int = Field(ge=1, le=5, description="5 = one concrete action with a day or number; 1 = vague advice.")
    grounded: int = Field(ge=1, le=5, description="5 = every claim agrees with the figures given; 1 = contradicts them.")
    plain: int = Field(ge=1, le=5, description="5 = a busy coach understands it at once; 1 = analyst jargon.")
    reason: str = Field(max_length=300)


JUDGE_PASS = 3.5       # the run's average across the three scores
GROUNDED_FLOOR = 3     # every single insight must reach this on "grounded"; an average would hide one bad one

JUDGE_SYSTEM = """\
You grade advice written for a figure-skating and/or hockey coach about their lesson business. You are given the \
figures for the month the advice reports on and one piece of advice. Grade only what is written, against \
the figures. Be strict: give a 5 only when there is nothing to fix. Call Grade once.

The figures are everything the adviser could look up for that month. Money is in cents (names ending \
_minor). They come in eight sections:
- summary: revenue, lessons offered and booked, utilization, cancellations and the coach's settings.
- blocks: one row per block of the weekly schedule, keyed WEEKDAY.HHMM-HHMM (start-end). offered equals \
booked + never_booked + open_after_family_cancelled + open_after_coach_cancelled.
- block_totals: each block added up across every weekday it runs on, keyed B<block number>.
- cancellations: who cancelled, on which weekdays, late cancellations and whether they were paid, owed or \
waived, and what cancellations cost.
- pricing: hourly rates across the blocks, full blocks against quiet ones.
- students: counts only: new, lapsed and retained students, revenue concentration, repeating bookings, \
regulars who book one lesson at a time, and unpaid lessons.
- payments: what families still owed on the day the figures were taken (as_of), split into overdue (unpaid \
more than overdue_after_days after the lesson) and not yet overdue.
- time_off: days off, days under a special schedule, and what the coach's own cancellations cost.

Each piece of evidence the advice cites is a key and a value. A key for this month reads \
<month>.<section>.<path> and its value should match the figures. The figures hold no other month: take a \
cited value for another month as given, and do not mark the advice down only because that month is not shown. \
A claim about this month that the figures contradict, or that nothing in them supports, is not grounded."""


def figures(snapshots: list[ExportSnapshot], period: str) -> dict:
    """Everything the analyst's data tools return for `period`, so the judge can check any claim about the month.

    Mirrors build_tools() in agent/tools.py, one section per get_<name> tool: a tool added there belongs here too.
    """
    months = {snapshot.period: snapshot for snapshot in snapshots}
    month = months[period]
    earlier = sorted(key for key in months if key < period)
    taken: set[str] = set()
    return {
        "summary": metrics.summary(month),
        "blocks": {metrics.block_key(row, taken): row for row in metrics.block_utilization(month)},
        "block_totals": metrics.block_totals(month),
        "cancellations": metrics.cancellation_breakdown(month),
        "pricing": metrics.pricing(month),
        "students": metrics.students(month, months[earlier[-1]] if earlier else None),
        "payments": metrics.payments(month),
        "time_off": metrics.time_off(month),
    }


def judge(model: BaseChatModel, figures: dict, insight: Insight) -> dict | None:
    """One insight, graded by the judge model. None if the judge would not answer in the tool."""
    advice = (f"Title: {insight.title}\nWhat to do: {insight.recommendation}\nWhy: {insight.rationale}\n"
              f"Evidence cited: {[(fact.key, fact.value) for fact in insight.evidence]}")
    reply = model.bind_tools([Grade]).invoke(
        [SystemMessage(JUDGE_SYSTEM),
         HumanMessage(f"Figures: {json.dumps(figures, separators=(',', ':'))}\n\n{advice}\n\nCall Grade.")])
    for call in reply.tool_calls:
        try:
            return Grade.model_validate(call["args"]).model_dump()
        except ValueError:
            return None
    return None


def judge_checks(titles: list[str], grades: list[dict | None]) -> tuple[dict | None, list[Check]]:
    """What the judge's grades mean for the scenario. `grades` holds one entry per new insight, None if ungraded.

    Three ways to fail: the judge left an insight ungraded (so a silent judge cannot pass a run), any one
    insight scores under GROUNDED_FLOOR on "grounded", or the average of all scores is under JUDGE_PASS.
    """
    ungraded = [title for title, grade in zip(titles, grades, strict=True) if grade is None]
    checks = [Check("judge graded every insight", not ungraded, "; ".join(ungraded))]
    graded = [(title, grade) for title, grade in zip(titles, grades, strict=True) if grade is not None]
    if not graded:
        return None, checks
    weak = [f"{title} ({grade['grounded']}: {grade['reason']})" for title, grade in graded
            if grade["grounded"] < GROUNDED_FLOOR]
    checks.append(Check(f"every insight scores at least {GROUNDED_FLOOR} on grounded", not weak, "; ".join(weak)))
    mean = {name: round(sum(grade[name] for _, grade in graded) / len(graded), 2)
            for name in ("specific", "grounded", "plain")}
    overall = sum(mean.values()) / 3
    checks.append(Check(f"judge average at least {JUDGE_PASS}", overall >= JUDGE_PASS, f"{overall:.2f}"))
    summary = {**mean, "lowest_grounded": min(grade["grounded"] for _, grade in graded),
               "reasons": [grade["reason"] for _, grade in graded]}
    return summary, checks
