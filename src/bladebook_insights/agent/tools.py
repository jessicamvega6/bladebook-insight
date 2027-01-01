"""The agent's tools.

Three rules shape every tool here:
1. No tool takes a coach id. The tools are built around one RunContext, so the model cannot
   ask for anyone else's data, whatever it is told.
2. Tools return aggregates, never rows.
3. Every number a tool returns is also filed in `ctx.facts` under a key, so an insight can
   cite it and the guardrail can check the citation is real.

Each tool is a function under `@tool`: its name is the tool's name and its docstring is the description the
model reads. The agent scan in CI (Agentic Radar) lists tools by that decorator, so a tool built any other
way would be missing from its report.
"""

from __future__ import annotations

import json
from typing import Literal

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field, create_model

from ..service import metrics_service as metrics
from .context import RunContext
from .guardrails import RecordOutcome, SubmitInsights

SUBMIT, RECORD = "submit_insights", "record_outcome"


def _reply(ctx: RunContext, prefix: str, data: dict) -> str:
    metrics.flatten(prefix, data, ctx.facts)
    return json.dumps({"facts_prefix": prefix, "data": data}, separators=(",", ":"))


def build_tools(ctx: RunContext) -> list[BaseTool]:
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

    def monthly(name: str, period: str, data: dict) -> str:
        return _reply(ctx, f"{period}.{name}", data)

    @tool(args_schema=PeriodArgs)
    def get_summary(period: str) -> str:
        """Revenue, lessons offered and booked, utilization, cancellations and the coach's settings for one
        month. exception_month is yes when most of the month ran on a special schedule."""
        return monthly("summary", period, metrics.summary(ctx.snapshots[period]))

    @tool(args_schema=PeriodArgs)
    def get_blocks(period: str) -> str:
        """One row per block of the coach's weekly schedule for one month, keyed WEEKDAY.HHMM-HHMM (start-end).
        A block has one lesson length and one price. offered always equals booked + never_booked +
        open_after_family_cancelled + open_after_coach_cancelled, counted in lesson times: read a low
        utilization_pct with those to see whether the block was never wanted or was booked and then lost.
        booked_on_2_to_4_week_repeat counts bookings that repeat less often than weekly, which leave the weeks
        between open on purpose. Dates under a special schedule and times the coach held back are left out."""
        taken: set[str] = set()
        rows = metrics.block_utilization(ctx.snapshots[period])
        return monthly("blocks", period, {metrics.block_key(row, taken): row for row in rows})

    @tool(args_schema=PeriodArgs)
    def get_block_totals(period: str) -> str:
        """Each block added up across every weekday it runs on, keyed B<block_seq>. The coach sets a block's
        price, lesson length and sharing once for all its days, so judge advice about those settings on these
        figures, not on one weekday's row."""
        return monthly("block_totals", period, metrics.block_totals(ctx.snapshots[period]))

    @tool(args_schema=PeriodArgs)
    def get_cancellations(period: str) -> str:
        """Who cancelled, on which weekdays, how many family cancellations came inside the notice period,
        whether those were paid, still owed or waived by the coach, and what cancellations really cost (nothing
        when the lesson was still taught or the time was booked again)."""
        return monthly("cancellations", period, metrics.cancellation_breakdown(ctx.snapshots[period]))

    @tool(args_schema=PeriodArgs)
    def get_pricing(period: str) -> str:
        """Hourly rates across the coach's blocks, and the rate of full blocks against quiet ones. Compare
        blocks by hourly rate, never by lesson price: lesson lengths differ."""
        return monthly("pricing", period, metrics.pricing(ctx.snapshots[period]))

    @tool(args_schema=PeriodArgs)
    def get_students(period: str) -> str:
        """Counts only: new, lapsed and retained students, revenue concentration, repeating bookings, regulars
        who book one lesson at a time, and unpaid lessons (get_payments says how many of those are overdue)."""
        earlier = [month for month in ctx.periods if month < period]
        before = ctx.snapshots[earlier[-1]] if earlier else None
        return monthly("students", period, metrics.students(ctx.snapshots[period], before))

    @tool(args_schema=PeriodArgs)
    def get_payments(period: str) -> str:
        """What families still owed on the day the figures were taken (as_of), for lessons taught and for late
        cancellations the coach did not waive, split into overdue and not yet overdue. Overdue means unpaid more
        than overdue_after_days after the lesson: the coach's own late-payment fee deadline, or 14 days when the
        fee is off. Only overdue money is a collection problem; the rest is the normal wait between a lesson and
        its payment."""
        return monthly("payments", period, metrics.payments(ctx.snapshots[period]))

    @tool(args_schema=PeriodArgs)
    def get_time_off(period: str) -> str:
        """Days off, days under a special schedule, and what the coach's own cancellations cost."""
        return monthly("time_off", period, metrics.time_off(ctx.snapshots[period]))

    @tool(args_schema=NoArgs)
    def compare_months() -> str:
        """The monthly summary for every loaded month, side by side."""
        rows = {month: metrics.summary(ctx.snapshots[month]) for month in ctx.periods}
        return _reply(ctx, "summary_by_month", rows)

    @tool(args_schema=NoArgs)
    def get_previous_insights() -> str:
        """Insights already given to this coach and what they did about them."""
        listed = [{
            "insight_id": item.insightId, "month": item.period, "category": item.category.value,
            "target": item.target.label(), "title": item.title, "recommendation": item.recommendation,
            "coach_says_implemented": item.implemented, "dismissed": item.dismissedAt is not None,
            "outcome": item.outcome.verdict.value if item.outcome else None,
        } for item in ctx.previous]
        return json.dumps({"previous_insights": listed, "awaiting_outcome": ctx.awaiting_outcome})

    @tool(args_schema=OutcomeArgs)
    def get_outcome_evidence(insight_id: str) -> str:
        """Revenue before and after the coach implemented an insight."""
        evidence = ctx.outcome_evidence.get(insight_id)
        if evidence is None:
            raise ValueError(f"No implemented insight {insight_id} is awaiting an outcome.")
        ctx.outcome_seen.add(insight_id)
        return json.dumps(evidence)

    # The last two change the run's state, so the graph's tools node handles them and never calls these bodies.
    # Each docstring repeats its schema's, which a test holds it to.
    @tool(args_schema=RecordOutcome)
    def record_outcome(**_: object) -> str:
        """Record whether an implemented suggestion helped, using get_outcome_evidence."""
        raise RuntimeError("handled by the tools node")

    @tool(args_schema=SubmitInsights)
    def submit_insights(**_: object) -> str:
        """Finish the run. Call exactly once, with every new insight, or an empty list if none."""
        raise RuntimeError("handled by the tools node")

    tools = [get_summary, get_blocks, get_block_totals, get_cancellations, get_pricing, get_students, get_payments,
             get_time_off, compare_months, get_previous_insights, get_outcome_evidence, record_outcome, submit_insights]
    for item in tools:  # a docstring wraps; the model gets each description as one line
        item.description = " ".join(item.description.split())
    return tools
