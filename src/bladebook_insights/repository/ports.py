"""What the services need from storage. Two implementations: AWS (S3, DynamoDB) and memory."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from ..dto.export import ExportManifest, ExportSnapshot
from ..dto.insight import Insight, Run


class InvalidExport(Exception):
    """The snapshot broke the contract. The message never includes the offending value."""


class ExportRepository(Protocol):
    def manifest(self, period: str) -> ExportManifest | None: ...

    def load(self, coach_key: str, period: str) -> ExportSnapshot | None: ...


class InsightRepository(Protocol):
    def list(self, coach_key: str) -> list[Insight]: ...

    def get(self, coach_key: str, insight_id: str) -> Insight | None: ...

    def add(self, insight: Insight) -> None: ...

    def update(self, coach_key: str, insight_id: str, change: Callable[[Insight], Insight]) -> Insight | None:
        """Reads, applies `change` and writes back; retried if someone else wrote in between."""
        ...


class RunRepository(Protocol):
    def start(self, run: Run, stale_before: str) -> bool:
        """Claims (coach, period). False if it is already done, or started after `stale_before`."""
        ...

    def save(self, run: Run) -> None: ...

    def latest_completed(self, coach_key: str) -> Run | None: ...
