"""What BladeBook asks for: the list, the "I did this" checkbox, and dismiss."""

from __future__ import annotations

from ..dto.api import InsightView, ListResponse
from ..dto.insight import Insight
from ..repository.ports import InsightRepository, RunRepository
from .clock import Clock, iso, utc_now


class NotFound(Exception):
    pass


class NotDismissible(Exception):
    pass


class InsightService:
    def __init__(self, insights: InsightRepository, runs: RunRepository, clock: Clock = utc_now) -> None:
        self._insights, self._runs, self._clock = insights, runs, clock

    def _view(self, item: Insight, now: str) -> InsightView:
        return InsightView(
            **item.model_dump(include={
                "insightId", "period", "createdAt", "category", "target", "title", "recommendation", "rationale",
                "estimatedMonthlyImpactMinor", "evidence", "implemented", "implementedAt", "retainUntil", "outcome"}),
            # The dismiss button appears only once the 60 days are up.
            dismissible=now >= item.retainUntil)

    def list(self, coach_key: str) -> ListResponse:
        now = iso(self._clock())
        last = self._runs.latest_completed(coach_key)
        listed = sorted((item for item in self._insights.list(coach_key) if item.dismissedAt is None),
                        key=lambda item: item.createdAt, reverse=True)
        return ListResponse(
            lastRunAt=last.completedAt if last else None,
            lastRunPeriod=last.period if last else None,
            noNewInsight=bool(last and last.newInsightCount == 0),
            insights=[self._view(item, now) for item in listed])

    def set_implemented(self, coach_key: str, insight_id: str, implemented: bool) -> InsightView:
        now = iso(self._clock())

        def change(item: Insight) -> Insight:
            if item.implemented == implemented:
                return item
            # Ticking starts the clock for the outcome check; unticking clears any verdict.
            return item.model_copy(update={
                "implemented": implemented, "implementedAt": now if implemented else None, "outcome": None})

        changed = self._insights.update(coach_key, insight_id, change)
        if changed is None or changed.dismissedAt is not None:
            raise NotFound
        return self._view(changed, now)

    def dismiss(self, coach_key: str, insight_id: str) -> None:
        now = iso(self._clock())
        found = self._insights.get(coach_key, insight_id)
        if found is None or found.dismissedAt is not None:
            raise NotFound
        if now < found.retainUntil:
            raise NotDismissible
        self._insights.update(coach_key, insight_id, lambda item: item.model_copy(update={"dismissedAt": now}))
