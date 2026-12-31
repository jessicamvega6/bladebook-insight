"""In-memory repositories, for tests and for the eval runner. Nothing here touches AWS."""

from __future__ import annotations

from collections.abc import Callable

from ..dto.export import ExportManifest, ExportSnapshot
from ..dto.insight import Insight, Run, RunStatus


class MemoryExports:
    def __init__(self, snapshots: list[ExportSnapshot] | None = None) -> None:
        self.snapshots = {(item.coachKey, item.period): item for item in snapshots or []}

    def manifest(self, period: str) -> ExportManifest | None:
        keys = sorted(coach for coach, month in self.snapshots if month == period)
        if not keys:
            return None
        return ExportManifest(schemaVersion=1, period=period, generatedAt="2026-01-01T00:00:00Z", coachKeys=keys)

    def load(self, coach_key: str, period: str) -> ExportSnapshot | None:
        return self.snapshots.get((coach_key, period))


class MemoryInsights:
    def __init__(self, insights: list[Insight] | None = None) -> None:
        self.items = {(item.coachKey, item.insightId): item for item in insights or []}

    def list(self, coach_key: str) -> list[Insight]:
        return [item.model_copy(deep=True) for (coach, _), item in self.items.items() if coach == coach_key]

    def get(self, coach_key: str, insight_id: str) -> Insight | None:
        found = self.items.get((coach_key, insight_id))
        return found.model_copy(deep=True) if found else None

    def add(self, insight: Insight) -> None:
        self.items[(insight.coachKey, insight.insightId)] = insight.model_copy(deep=True)

    def update(self, coach_key: str, insight_id: str, change: Callable[[Insight], Insight]) -> Insight | None:
        found = self.get(coach_key, insight_id)
        if found is None:
            return None
        changed = change(found)
        self.items[(coach_key, insight_id)] = changed
        return changed.model_copy(deep=True)


class MemoryRuns:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], Run] = {}

    def start(self, run: Run, stale_before: str) -> bool:
        current = self.items.get((run.coachKey, run.period))
        if current and (current.status is RunStatus.COMPLETED
                        or (current.status is RunStatus.STARTED and current.startedAt >= stale_before)):
            return False
        self.items[(run.coachKey, run.period)] = run
        return True

    def save(self, run: Run) -> None:
        self.items[(run.coachKey, run.period)] = run

    def latest_completed(self, coach_key: str) -> Run | None:
        done = [run for (coach, _), run in self.items.items()
                if coach == coach_key and run.status is RunStatus.COMPLETED]
        return max(done, key=lambda run: run.period, default=None)
