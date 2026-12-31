"""Everything one run may touch. It holds exactly one coach's data, so no tool takes a coach id."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..dto.export import ExportSnapshot
from ..dto.insight import Insight


@dataclass
class RunContext:
    coach_key: str
    period: str
    snapshots: dict[str, ExportSnapshot]
    previous: list[Insight]
    outcome_evidence: dict[str, dict]
    max_insights: int = 4
    max_turns: int = 14
    facts: dict[str, float | int | str] = field(default_factory=dict)
    outcome_seen: set[str] = field(default_factory=set)
    outcome_recorded: set[str] = field(default_factory=set)

    @property
    def periods(self) -> list[str]:
        return sorted(self.snapshots)

    @property
    def block_seqs(self) -> set[int]:
        """The blocks that had a lesson time in the month being reported on."""
        return {slot.blockSeq for slot in self.snapshots[self.period].lessonTimes}

    @property
    def awaiting_outcome(self) -> list[str]:
        return sorted(self.outcome_evidence)
