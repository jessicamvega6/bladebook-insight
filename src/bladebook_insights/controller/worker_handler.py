"""Runs the agent for one coach. Fed by SQS, one message at a time."""

from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)


def lambda_handler(event: dict, context: object) -> dict:
    from .. import wiring

    done = 0
    for record in event["Records"]:
        body = json.loads(record["body"])
        # Raising sends the message back to the queue; after two tries it lands in the
        # dead-letter queue, where an alarm is watching.
        if wiring.run_service().run(body["coachKey"], body["period"]):
            done += 1
    return {"completed": done}
