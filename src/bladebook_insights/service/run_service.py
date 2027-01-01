"""One coach's monthly check, from claiming the run to storing what the agent found."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from langchain_core.language_models.chat_models import BaseChatModel

from ..agent import version
from ..agent.context import RunContext
from ..agent.graph import build_graph, initial_state
from ..config.settings import Settings
from ..dto.insight import RETAIN_DAYS, Fact, Insight, Outcome, Run, RunStatus, Target, Verdict
from ..repository.ports import ExportRepository, InsightRepository, RunRepository
from . import outcome_service
from .clock import Clock, iso, previous_period, utc_now

log = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=20)
REMEMBER_DISMISSED_DAYS = 90


class RunFailed(Exception):
    pass


class RunService:
    def __init__(self, exports: ExportRepository, insights: InsightRepository, runs: RunRepository,
                 analyst: BaseChatModel, checker: BaseChatModel, settings: Settings, clock: Clock = utc_now) -> None:
        self._exports, self._insights, self._runs = exports, insights, runs
        self._analyst, self._checker = analyst, checker
        self._settings, self._clock = settings, clock

    def run(self, coach_key: str, period: str) -> Run | None:
        """Returns the finished run, or None if this month was already done or is in progress."""
        now = self._clock()
        run = Run(coachKey=coach_key, period=period, status=RunStatus.STARTED, startedAt=iso(now),
                  models={"analyst": self._settings.analyst_model_id, "checker": self._settings.checker_model_id},
                  agent=version.stamp())
        # Idempotency: a redelivered queue message or a second schedule firing must not pay
        # for the model twice or list the same insights twice.
        if not self._runs.start(run, stale_before=iso(now - STALE_AFTER)):
            log.info("run skipped: already done or in progress")
            return None
        try:
            self._work(run)
        except Exception as error:
            run.status, run.error = RunStatus.FAILED, type(error).__name__ + (
                f": {error}" if isinstance(error, RunFailed) else "")
            run.completedAt = iso(self._clock())
            self._runs.save(run)
            raise
        run.status, run.completedAt = RunStatus.COMPLETED, iso(self._clock())
        self._runs.save(run)
        return run

    def _work(self, run: Run) -> None:
        now = self._clock()
        snapshots, month = {}, run.period
        for _ in range(self._settings.history_periods):
            found = self._exports.load(run.coachKey, month)
            if found:
                snapshots[month] = found
            month = previous_period(month)
        if run.period not in snapshots:
            raise RunFailed("no export for this month")

        everything = self._insights.list(run.coachKey)
        cutoff = iso(now - timedelta(days=REMEMBER_DISMISSED_DAYS))
        # "Previous" is what a new insight must not repeat: everything still listed, plus
        # anything dismissed recently, so dismissing is not an invitation to hear it again.
        previous = [item for item in everything if item.dismissedAt is None or item.createdAt >= cutoff]
        evidence = {item.insightId: outcome_service.evidence(item, snapshots, run.period)
                    for item in everything if item.implemented and item.dismissedAt is None}
        assessable = {key: value for key, value in evidence.items() if value["verdict"] != Verdict.PENDING.value}

        ctx = RunContext(coach_key=run.coachKey, period=run.period, snapshots=snapshots, previous=previous,
                         outcome_evidence=assessable, max_insights=self._settings.max_insights_per_run,
                         max_turns=self._settings.max_model_turns)
        graph = build_graph(self._analyst, self._checker, ctx)
        # recursion_limit is LangGraph's own backstop, on top of the turn budget in the tools node.
        state = graph.invoke(initial_state(ctx), {"recursion_limit": self._settings.max_model_turns * 3 + 10})
        run.modelTurns = state.get("turns", 0)
        run.inputTokens, run.outputTokens = state.get("input_tokens", 0), state.get("output_tokens", 0)
        if state.get("failure"):
            raise RunFailed(state["failure"])

        stamp = iso(now)
        for insight_id, proof in evidence.items():
            said = (state.get("outcomes") or {}).get(insight_id)
            self._insights.update(run.coachKey, insight_id, lambda item, proof=proof, said=said: item.model_copy(
                update={"outcome": _outcome(proof, said, stamp)}) if item.implemented else item)
        run.outcomeCount = len(evidence)

        for candidate in state.get("fresh") or []:
            self._insights.add(Insight(
                insightId=secrets.token_hex(8), coachKey=run.coachKey, period=run.period, createdAt=stamp,
                retainUntil=iso(now + timedelta(days=RETAIN_DAYS)),
                category=candidate["category"],
                target=Target(weekday=candidate.get("weekday"), startHour=candidate.get("start_hour"),
                              blockSeq=candidate.get("block_seq")),
                title=candidate["title"], recommendation=candidate["recommendation"], rationale=candidate["rationale"],
                estimatedMonthlyImpactMinor=candidate.get("estimated_monthly_impact_minor"),
                # The value shown beside each citation comes from the code's fact registry.
                evidence=[Fact(key=key, value=ctx.facts[key]) for key in candidate["evidence"]],
            ))
        run.newInsightCount = len(state.get("fresh") or [])
        run.duplicateCount = len(state.get("duplicates") or [])
        run.rejectedCount = state.get("rejected", 0)
        log.info("run done: new=%d duplicates=%d rejected=%d outcomes=%d turns=%d tokens_in=%d tokens_out=%d",
                 run.newInsightCount, run.duplicateCount, run.rejectedCount, run.outcomeCount, run.modelTurns,
                 run.inputTokens, run.outputTokens)


def _outcome(proof: dict, said: dict | None, stamp: str) -> Outcome:
    verdict = Verdict(proof["verdict"])
    if verdict is Verdict.PENDING:
        explanation = proof.get("reason", "Not enough data yet.")
    elif said:
        explanation = said["explanation"]
    else:  # the model never recorded one: the numbers still stand on their own
        explanation = (f"Revenue per day went from {proof['baseline_daily_revenue_minor'] / 100:.2f} to "
                       f"{proof['compared_daily_revenue_minor'] / 100:.2f} ({proof['change_pct']:+.1f}%).")
    return Outcome(
        verdict=verdict, explanation=explanation, baselinePeriod=proof["baseline_period"],
        comparedPeriod=proof.get("compared_period"),
        baselineDailyRevenueMinor=proof.get("baseline_daily_revenue_minor"),
        comparedDailyRevenueMinor=proof.get("compared_daily_revenue_minor"),
        changePct=proof.get("change_pct"), assessedAt=stamp)
