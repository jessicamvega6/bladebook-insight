"""The DynamoDB repositories against DynamoDB Local (docker, port 8000). Skipped if it is not running."""

import socket
import uuid

import boto3
import pytest

from bladebook_insights.dto.insight import Insight, Run, RunStatus
from bladebook_insights.repository.dynamo import DynamoInsights, DynamoRuns

COACH, OTHER = "a" * 40, "b" * 40


def _local_dynamo_is_up() -> bool:
    try:
        socket.create_connection(("127.0.0.1", 8000), timeout=0.3).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _local_dynamo_is_up(), reason="DynamoDB Local is not running on :8000")


@pytest.fixture
def table():
    resource = boto3.resource("dynamodb", endpoint_url="http://127.0.0.1:8000", region_name="us-east-1",
                              aws_access_key_id="local", aws_secret_access_key="local")  # noqa: S106
    made = resource.create_table(
        TableName=f"insights-test-{uuid.uuid4().hex[:8]}", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"}, {"AttributeName": "SK", "AttributeType": "S"}])
    yield made
    made.delete()


def insight(insight_id="1" * 16, coach=COACH) -> Insight:
    return Insight(insightId=insight_id, coachKey=coach, period="2026-11", createdAt="2026-12-01T09:00:00Z",
                   retainUntil="2027-01-30T09:00:00Z", category="PRICING", title="Charge more on Saturdays",
                   recommendation="Raise the Saturday price.", rationale="Saturdays are full.",
                   evidence=[{"key": "2026-11.summary.utilization_pct", "value": 91.5}])


def run(status=RunStatus.STARTED, started="2026-12-01T09:00:00Z", period="2026-11", new=0) -> Run:
    return Run(coachKey=COACH, period=period, status=status, startedAt=started, newInsightCount=new)


def test_insights_round_trip_and_stay_inside_their_coachs_partition(table):
    repo = DynamoInsights(table)
    repo.add(insight())
    repo.add(insight("2" * 16, OTHER))
    assert repo.list(COACH) == [insight()]
    assert repo.get(OTHER, "1" * 16) is None and repo.get(COACH, "1" * 16).evidence[0].value == 91.5
    assert repo.update(OTHER, "1" * 16, lambda item: item) is None


def test_an_update_is_retried_when_someone_else_wrote_in_between(table):
    repo = DynamoInsights(table)
    repo.add(insight())
    calls = []

    def tick(item: Insight) -> Insight:
        if not calls:  # another writer gets in between this read and its write
            DynamoInsights(table).update(COACH, "1" * 16, lambda other: other.model_copy(update={"title": "Changed"}))
        calls.append(1)
        return item.model_copy(update={"implemented": True})

    changed = repo.update(COACH, "1" * 16, tick)
    assert len(calls) == 2 and changed.implemented and changed.title == "Changed"  # neither write was lost


def test_a_month_is_claimed_once(table):
    runs = DynamoRuns(table)
    assert runs.start(run(), stale_before="2026-12-01T08:40:00Z") is True
    assert runs.start(run(started="2026-12-01T09:05:00Z"), stale_before="2026-12-01T08:45:00Z") is False  # in progress
    runs.save(run(RunStatus.COMPLETED, new=2))
    assert runs.start(run(started="2026-12-02T09:00:00Z"), stale_before="2026-12-02T08:40:00Z") is False  # done


def test_a_failed_or_abandoned_run_can_be_claimed_again(table):
    runs = DynamoRuns(table)
    runs.save(run(RunStatus.FAILED))
    assert runs.start(run(started="2026-12-01T09:01:00Z"), stale_before="2026-12-01T08:41:00Z") is True
    assert runs.start(run(started="2026-12-01T09:30:00Z"), stale_before="2026-12-01T09:10:00Z") is True  # stale


def test_latest_completed_ignores_failed_and_started_runs(table):
    runs = DynamoRuns(table)
    assert runs.latest_completed(COACH) is None
    runs.save(run(RunStatus.COMPLETED, period="2026-10", new=1))
    runs.save(run(RunStatus.FAILED, period="2026-11"))
    assert runs.latest_completed(COACH).period == "2026-10"
