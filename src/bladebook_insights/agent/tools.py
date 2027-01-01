"""The agent's tools.

Three rules shape every tool here:
1. No tool takes a coach id. The tools are built around one RunContext, so the model cannot
   ask for anyone else's data, whatever it is told.
2. Tools return aggregates, never rows.
3. Every number a tool returns is also filed in `ctx.facts` under a key, so an insight can
   cite it and the guardrail can check the citation is real.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, create_model

from ..service import metrics_service as metrics
from .context import RunContext
from .guardrails import RecordOutcome, SubmitInsights

SUBMIT, RECORD = "submit_insights", "record_outcome"


def _reply(ctx: RunContext, prefix: str, data: dict) -> str:
    metrics.flatten(prefix, data, ctx.facts)
    return json.dumps({"facts_prefix": prefix, "data": data}, separators=(",", ":"))


def build_tools(ctx: RunContext) -> list[StructuredTool]:
    # The month is an enum of the months actually loaded: the model cannot ask for another.
    Month = Literal[tuple(ctx.periods)]  # type: ignore[valid-type]
    PeriodArgs = create_model(
        "PeriodArgs", __config__=ConfigDict(extra="forbid"),
        period=(Month, Field(description="The month to read, as YYYY-MM.")))

    class NoArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")

    class OutcomeArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
        insight_id: str = Field(pattern=r"^[0-9a-f]{16}$")

    def monthly(name: str, description: str, compute: Callable[[str], dict]) -> StructuredTool:
        def run(period: str) -> str:
            return _reply(ctx, f"{period}.{name}", compute(period))

        return StructuredTool.from_function(run, name=f"get_{name}", description=description, args_schema=PeriodArgs)

    def blocks(period: str) -> dict:
        taken: set[str] = set()
        return {metrics.block_key(row, taken): row for row in metrics.block_utilization(ctx.snapshots[period])}

    def students(period: str) -> dict:
        earlier = [month for month in ctx.periods if month < period]
        return metrics.students(ctx.snapshots[period], ctx.snapshots[earlier[-1]] if earlier else None)

    def compare() -> str:
        rows = {month: metrics.summary(ctx.snapshots[month]) for month in ctx.periods}
        return _reply(ctx, "summary_by_month", rows)

    def previous() -> str:
        listed = [{
            "insight_id": item.insightId, "month": item.period, "category": item.category.value,
            "target": item.target.label(), "title": item.title, "recommendation": item.recommendation,
            "coach_says_implemented": item.implemented, "dismissed": item.dismissedAt is not None,
            "outcome": item.outcome.verdict.value if item.outcome else None,
        } for item in ctx.previous]
        return json.dumps({"previous_insights": listed, "awaiting_outcome": ctx.awaiting_outcome})

    def outcome(insight_id: str) -> str:
        evidence = ctx.outcome_evidence.get(insight_id)
        if evidence is None:
            raise ValueError(f"No implemented insight {insight_id} is awaiting an outcome.")
        ctx.outcome_seen.add(insight_id)
        return json.dumps(evidence)

    def schema_only(**_: object) -> str:  # handled by the graph, which needs to change state
        raise RuntimeError("handled by the tools node")

    return [
        monthly("summary", "Revenue, lessons offered and booked, utilization, cancellations and the coach's "
                "settings for one month. exception_month is yes when most of the month ran on a special schedule.",
                lambda period: metrics.summary(ctx.snapshots[period])),
        monthly("blocks", "One row per block of the coach's weekly schedule for one month, keyed "
                "WEEKDAY.HHMM-HHMM (start-end). A block has one lesson length and one price. offered always equals "
                "booked + never_booked + open_after_family_cancelled + open_after_coach_cancelled, counted in "
                "lesson times: read a low utilization_pct with those to see whether the block was never wanted or "
                "was booked and then lost. booked_on_2_to_4_week_repeat counts bookings that repeat less often "
                "than weekly, which leave the weeks between open on purpose. Dates under a special schedule and "
                "times the coach held back are left out.",
                blocks),
        monthly("block_totals", "Each block added up across every weekday it runs on, keyed B<block_seq>. The coach "
                "sets a block's price, lesson length and sharing once for all its days, so judge advice about those "
                "settings on these figures, not on one weekday's row.",
                lambda period: metrics.block_totals(ctx.snapshots[period])),
        monthly("cancellations", "Who cancelled, on which weekdays, how many family cancellations came inside the "
                "notice period, whether those were paid, still owed or waived by the coach, and what cancellations "
                "really cost (nothing when the lesson was still taught or the time was booked again).",
                lambda period: metrics.cancellation_breakdown(ctx.snapshots[period])),
        monthly("pricing", "Hourly rates across the coach's blocks, and the rate of full blocks against quiet ones. "
                "Compare blocks by hourly rate, never by lesson price: lesson lengths differ.",
                lambda period: metrics.pricing(ctx.snapshots[period])),
        monthly("students", "Counts only: new, lapsed and retained students, revenue concentration, repeating "
                "bookings, regulars who book one lesson at a time, and unpaid lessons (get_payments says how "
                "many of those are overdue).",
                students),
        monthly("payments", "What families still owed on the day the figures were taken (as_of), for lessons "
                "taught and for late cancellations the coach did not waive, split into overdue and not yet overdue. "
                "Overdue means unpaid more than overdue_after_days after the lesson: the coach's own late-payment "
                "fee deadline, or 14 days when the fee is off. Only overdue money is a collection problem; the rest "
                "is the normal wait between a lesson and its payment.",
                lambda period: metrics.payments(ctx.snapshots[period])),
        monthly("time_off", "Days off, days under a special schedule, and what the coach's own cancellations cost.",
                lambda period: metrics.time_off(ctx.snapshots[period])),
        StructuredTool.from_function(compare, name="compare_months", args_schema=NoArgs,
                                     description="The monthly summary for every loaded month, side by side."),
        StructuredTool.from_function(previous, name="get_previous_insights", args_schema=NoArgs,
                                     description="Insights already given to this coach and what they did about them."),
        StructuredTool.from_function(outcome, name="get_outcome_evidence", args_schema=OutcomeArgs,
                                     description="Revenue before and after the coach implemented an insight."),
        StructuredTool.from_function(schema_only, name=RECORD, args_schema=RecordOutcome,
                                     description=RecordOutcome.__doc__),
        StructuredTool.from_function(schema_only, name=SUBMIT, args_schema=SubmitInsights,
                                     description=SubmitInsights.__doc__),
    ]
