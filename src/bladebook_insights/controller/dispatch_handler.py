"""Fired by EventBridge Scheduler on the 1st of each month."""

from __future__ import annotations

import re

from ..service.clock import period_before, utc_now


def lambda_handler(event: dict, context: object) -> dict:
    from .. import wiring

    # `period` can be given by hand to run a past month; otherwise it is last month.
    period = (event or {}).get("period") or period_before(utc_now())
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
        raise ValueError("period must be YYYY-MM")
    return {"period": period, "coaches": wiring.dispatch_service().dispatch(period)}
