"""Insights and runs in the service's own DynamoDB table.

One partition per coach key: `PK = COACH#<coachKey>`, `SK = INSIGHT#<id>` or `RUN#<period>`.
Each item keeps its document as one JSON string plus a version number for optimistic locking.
"""

from __future__ import annotations

from collections.abc import Callable

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from ..dto.insight import Insight, Run, RunStatus


def _pk(coach_key: str) -> str:
    return f"COACH#{coach_key}"


def _conflict(error: ClientError) -> bool:
    return error.response["Error"]["Code"] == "ConditionalCheckFailedException"


class DynamoInsights:
    def __init__(self, table) -> None:
        self._table = table

    def _query(self, coach_key: str, prefix: str) -> list[dict]:
        items, start = [], None
        while True:
            extra = {"ExclusiveStartKey": start} if start else {}
            page = self._table.query(
                KeyConditionExpression=Key("PK").eq(_pk(coach_key)) & Key("SK").begins_with(prefix),
                ConsistentRead=True, **extra)
            items += page["Items"]
            start = page.get("LastEvaluatedKey")
            if not start:
                return items

    def list(self, coach_key: str) -> list[Insight]:
        return [Insight.model_validate_json(item["doc"]) for item in self._query(coach_key, "INSIGHT#")]

    def _item(self, coach_key: str, insight_id: str) -> dict | None:
        return self._table.get_item(
            Key={"PK": _pk(coach_key), "SK": f"INSIGHT#{insight_id}"}, ConsistentRead=True).get("Item")

    def get(self, coach_key: str, insight_id: str) -> Insight | None:
        item = self._item(coach_key, insight_id)
        return Insight.model_validate_json(item["doc"]) if item else None

    def add(self, insight: Insight) -> None:
        self._table.put_item(
            Item={"PK": _pk(insight.coachKey), "SK": f"INSIGHT#{insight.insightId}",
                  "doc": insight.model_dump_json(), "version": 1},
            ConditionExpression=Attr("PK").not_exists())

    def update(self, coach_key: str, insight_id: str, change: Callable[[Insight], Insight]) -> Insight | None:
        for _ in range(4):
            item = self._item(coach_key, insight_id)
            if item is None:
                return None
            changed = change(Insight.model_validate_json(item["doc"]))
            try:
                self._table.put_item(
                    Item={**item, "doc": changed.model_dump_json(), "version": item["version"] + 1},
                    ConditionExpression=Attr("version").eq(item["version"]))
                return changed
            except ClientError as error:
                if not _conflict(error):
                    raise
        raise RuntimeError("insight was changed by someone else four times in a row")


class DynamoRuns:
    def __init__(self, table) -> None:
        self._table = table

    def _put(self, run: Run, **condition) -> None:
        self._table.put_item(
            Item={"PK": _pk(run.coachKey), "SK": f"RUN#{run.period}", "doc": run.model_dump_json(),
                  "runStatus": run.status.value, "startedAt": run.startedAt},
            **condition)

    def start(self, run: Run, stale_before: str) -> bool:
        # Claim the month once. A crashed run (STARTED long ago) or a FAILED one may be retried.
        free = (Attr("PK").not_exists() | Attr("runStatus").eq(RunStatus.FAILED.value)
                | (Attr("runStatus").eq(RunStatus.STARTED.value) & Attr("startedAt").lt(stale_before)))
        try:
            self._put(run, ConditionExpression=free)
            return True
        except ClientError as error:
            if _conflict(error):
                return False
            raise

    def save(self, run: Run) -> None:
        self._put(run)

    def latest_completed(self, coach_key: str) -> Run | None:
        page = self._table.query(
            KeyConditionExpression=Key("PK").eq(_pk(coach_key)) & Key("SK").begins_with("RUN#"),
            ScanIndexForward=False, Limit=24, ConsistentRead=True)
        for item in page["Items"]:
            if item["runStatus"] == RunStatus.COMPLETED.value:
                return Run.model_validate_json(item["doc"])
        return None
