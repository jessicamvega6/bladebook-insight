"""Uploads SYNTHETIC export months to the export bucket, so the agent can be run where BladeBook
has little or no lesson data (dev's seed data has 18 lessons).

    python scripts/seed_synthetic_export.py --bucket bladebook-insights-dev-exports-793581837527 \\
        --profile bladebook-dev --coach-id <cognito sub of a dev test coach> --scenario dead-tuesday-mornings

The data is generated from a seed (evals/synth.py); no real coach's lessons are involved. With
--coach-id the months are filed under that coach's stand-in key, so the coach sees the result
on their Insights page in BladeBook.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bladebook_insights.repository.s3_exports import manifest_key, snapshot_key  # noqa: E402
from evals.scenarios import scenarios  # noqa: E402


def coach_key(coach_id: str) -> str:
    return hashlib.sha256(f"bladebook-insights:v1:coach:{coach_id}".encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--coach-id", action="append", default=[], help="a BladeBook coach id (Cognito sub)")
    parser.add_argument("--scenario", action="append", default=[], help="one per --coach-id; default: all scenarios")
    args = parser.parse_args()
    by_id = {item.id: item for item in scenarios()}
    if args.coach_id:
        if len(args.scenario) != len(args.coach_id):
            parser.error("give one --scenario for each --coach-id")
        plan = [(coach_key(coach), by_id[name]) for coach, name in zip(args.coach_id, args.scenario, strict=True)]
    else:
        plan = [(item.coach_key, item) for item in by_id.values() if not args.scenario or item.id in args.scenario]

    s3 = boto3.Session(profile_name=args.profile).client("s3")
    months: dict[str, list[str]] = {}
    for key, scenario in plan:
        for snapshot in scenario.snapshots:
            body = snapshot.model_copy(update={"coachKey": key}).model_dump_json(exclude_none=True)
            s3.put_object(Bucket=args.bucket, Key=snapshot_key(key, snapshot.period), Body=body,
                          ContentType="application/json")
            months.setdefault(snapshot.period, []).append(key)
        print(f"{scenario.id}: {key[:12]}…  months {[s.period for s in scenario.snapshots]}")
    for period, keys in months.items():
        manifest = {"schemaVersion": 1, "period": period, "generatedAt": f"{period}-28T06:00:10Z",
                    "coachKeys": sorted(set(keys))}
        s3.put_object(Bucket=args.bucket, Key=manifest_key(period), Body=json.dumps(manifest),
                      ContentType="application/json")
    print(f"manifests written for {sorted(months)}")


if __name__ == "__main__":
    main()
