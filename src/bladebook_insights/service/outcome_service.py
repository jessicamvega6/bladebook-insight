"""Did an implemented suggestion change the coach's revenue?

The verdict is arithmetic, so code decides it. The agent is shown this evidence and writes
the explanation; if it states a different verdict the guardrail refuses it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from ..dto.export import ExportSnapshot
from ..dto.insight import Insight, Verdict
from . import metrics_service as metrics

NEUTRAL_BAND_PCT = 5.0
MIN_DAYS_AFTER = 14


def evidence(insight: Insight, snapshots: dict[str, ExportSnapshot], current_period: str) -> dict:
    """Revenue per day in the month the insight was drawn from, against the latest month."""
    result: dict = {
        "insight_id": insight.insightId,
        "category": insight.category.value,
        "target": insight.target.label(),
        "baseline_period": insight.period,
        "compared_period": None,
        "verdict": Verdict.PENDING.value,
    }
    baseline, compared = snapshots.get(insight.period), snapshots.get(current_period)
    if not insight.implementedAt or baseline is None or compared is None or current_period <= insight.period:
        result["reason"] = "No month of data after the baseline month yet."
        return result
    implemented = datetime.fromisoformat(insight.implementedAt.replace("Z", "+00:00")).astimezone(UTC).date()
    year, month = (int(part) for part in current_period.split("-"))
    last_day = date(year, month, metrics.days_in(current_period))
    days_after = (last_day - max(implemented, date(year, month, 1))).days + 1
    result["days_in_effect_in_compared_period"] = max(days_after, 0)
    if days_after < MIN_DAYS_AFTER:
        result["reason"] = f"In effect for fewer than {MIN_DAYS_AFTER} days of {current_period}."
        return result
    # A month run mostly on a special schedule is an exception: its revenue says nothing about the change.
    odd = [month.period for month in (baseline, compared) if metrics.is_exception_month(month)]
    if odd:
        result["reason"] = f"{' and '.join(odd)} ran mostly on a special schedule, so the months cannot be compared."
        return result
    before, after = metrics.daily_revenue_minor(baseline), metrics.daily_revenue_minor(compared)
    change = round(100.0 * (after - before) / before, 1) if before else (100.0 if after else 0.0)
    if change > NEUTRAL_BAND_PCT:
        verdict = Verdict.POSITIVE
    elif change < -NEUTRAL_BAND_PCT:
        verdict = Verdict.NEGATIVE
    else:
        verdict = Verdict.NEUTRAL
    result.update({
        "compared_period": current_period,
        "verdict": verdict.value,
        "baseline_daily_revenue_minor": before,
        "compared_daily_revenue_minor": after,
        "change_pct": change,
        "neutral_band_pct": NEUTRAL_BAND_PCT,
        "baseline_time_off_days": metrics.time_off_days(baseline),
        "compared_time_off_days": metrics.time_off_days(compared),
        "baseline_utilization_pct": metrics.summary(baseline)["utilization_pct"],
        "compared_utilization_pct": metrics.summary(compared)["utilization_pct"],
    })
    if insight.target.weekday is not None:
        for label, snapshot in (("baseline", baseline), ("compared", compared)):
            for row in metrics.block_utilization(snapshot):
                if row["weekday"] == insight.target.weekday.value and (
                    insight.target.startHour is None or row["start_hour"] == insight.target.startHour
                ):
                    result[f"{label}_target_booked"] = result.get(f"{label}_target_booked", 0) + row["booked"]
                    result[f"{label}_target_offered"] = result.get(f"{label}_target_offered", 0) + row["offered"]
    return result
