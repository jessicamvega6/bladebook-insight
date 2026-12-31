"""Runs the eval set.

    python -m evals.run --models reference          # free: checks the dataset and graders
    python -m evals.run --models bedrock --judge    # the real agent on Bedrock (costs money)
    python -m evals.run --models bedrock --analyst us.amazon.nova-pro-v1:0   # try another model
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from bladebook_insights.config.settings import Settings
from bladebook_insights.repository.memory import MemoryExports, MemoryInsights, MemoryRuns
from bladebook_insights.service import metrics_service
from bladebook_insights.service.run_service import RunService

from . import graders, reference_analyst
from .scenarios import NOW, PERIOD, Scenario, scenarios


def run_scenario(scenario: Scenario, analyst, checker, settings: Settings, judge_model=None) -> graders.Result:
    result = graders.Result(scenario.id)
    insights, runs = MemoryInsights(scenario.previous), MemoryRuns()
    service = RunService(MemoryExports(scenario.snapshots), insights, runs, analyst, checker, settings,
                         clock=lambda: datetime.fromisoformat(NOW.replace("Z", "+00:00")))
    run = None
    try:
        run = service.run(scenario.coach_key, PERIOD)
    except Exception as error:  # noqa: BLE001 - a crashed run is a failed scenario, not a crashed eval
        result.error = f"{type(error).__name__}: {str(error)[:200]}"
        run = runs.items.get((scenario.coach_key, PERIOD))
    stored = {item.insightId: item for item in insights.list(scenario.coach_key)}
    before = {item.insightId for item in scenario.previous}
    new = [item for key, item in stored.items() if key not in before]
    result.checks = graders.grade(scenario, run, new, stored)
    result.new_insights = [item.model_dump(mode="json", include={"category", "target", "title", "recommendation",
                                                                 "rationale", "evidence"}) for item in new]
    if run:
        result.turns, result.input_tokens, result.output_tokens = run.modelTurns, run.inputTokens, run.outputTokens
    if judge_model and new:
        figures = metrics_service.summary(next(s for s in scenario.snapshots if s.period == PERIOD))
        grades = [graders.judge(judge_model, figures, item) for item in new]
        result.judge, judge_checks = graders.judge_checks([item.title for item in new], grades)
        result.checks += judge_checks
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", choices=["reference", "bedrock"], default="reference")
    parser.add_argument("--judge", action="store_true", help="also grade the writing with the judge model")
    parser.add_argument("--analyst", help="override the analyst model id")
    parser.add_argument("--only", action="append", help="run only this scenario id (repeatable)")
    parser.add_argument("--min-pass", type=float, default=0.85, help="fail below this share of scenarios passed")
    parser.add_argument("--out", default="evals/reports")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    if args.analyst:
        settings = replace(settings, analyst_model_id=args.analyst)
    judge_model = None
    if args.models == "bedrock":
        from bladebook_insights.agent.models import bedrock_model
        analyst = bedrock_model(settings.analyst_model_id, settings, settings.analyst_max_tokens)
        checker = bedrock_model(settings.checker_model_id, settings, settings.checker_max_tokens)
        if args.judge:
            judge_model = bedrock_model(settings.judge_model_id, settings, 1000, guarded=False)
    else:
        analyst, checker = reference_analyst.models(PERIOD)

    results = []
    for scenario in scenarios():
        if args.only and scenario.id not in args.only:
            continue
        result = run_scenario(scenario, analyst, checker, settings, judge_model)
        results.append(result)
        print(f"{'PASS' if result.passed else 'FAIL'}  {scenario.id}  ({result.turns} turns)")
        for check in result.checks:
            if not check.passed:
                print(f"      x {check.name}: {check.detail}")
        if result.error:
            print(f"      ! {result.error}")

    passed = sum(result.passed for result in results)
    rate = passed / len(results) if results else 0.0
    report = {
        "ranAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "models": args.models,
        "analyst": settings.analyst_model_id if args.models == "bedrock" else "reference rules (not a model)",
        "checker": settings.checker_model_id if args.models == "bedrock" else "reference rules (not a model)",
        "judge": settings.judge_model_id if judge_model else None,
        "passed": passed, "total": len(results), "passRate": round(rate, 3),
        "inputTokens": sum(r.input_tokens for r in results), "outputTokens": sum(r.output_tokens for r in results),
        "results": [{**asdict(r), "passed": r.passed} for r in results],
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"{args.models}-{report['ranAt'].replace(':', '')}.json"
    (out / name).write_text(json.dumps(report, indent=2))
    print(f"\n{passed}/{len(results)} scenarios passed ({rate:.0%}). Report: {out / name}")
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
