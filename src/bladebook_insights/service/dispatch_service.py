"""The monthly start: one queue message per coach in the export's manifest."""

from __future__ import annotations

import json
import logging

from ..repository.ports import ExportRepository

log = logging.getLogger(__name__)


class NoExport(Exception):
    pass


class DispatchService:
    def __init__(self, exports: ExportRepository, sqs, queue_url: str) -> None:
        self._exports, self._sqs, self._queue_url = exports, sqs, queue_url

    def dispatch(self, period: str) -> int:
        manifest = self._exports.manifest(period)
        if manifest is None:
            # Raising makes the schedule's retry and the error alarm do their jobs.
            raise NoExport(f"no export manifest for {period}")
        keys = manifest.coachKeys
        for start in range(0, len(keys), 10):
            entries = [{"Id": str(index), "MessageBody": json.dumps({"coachKey": key, "period": period})}
                       for index, key in enumerate(keys[start:start + 10])]
            failed = self._sqs.send_message_batch(QueueUrl=self._queue_url, Entries=entries).get("Failed")
            if failed:
                raise RuntimeError(f"{len(failed)} messages were not queued")
        log.info("dispatched %d coaches for %s", len(keys), period)
        return len(keys)
