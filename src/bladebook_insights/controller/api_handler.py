"""The API BladeBook calls. Invoked directly as a Lambda: there is no public endpoint.

Thin on purpose: check the request, call a service, shape the answer.
"""

from __future__ import annotations

import logging

from pydantic import ValidationError

from ..dto.api import Action, ErrorResponse, Request
from ..service.insight_service import InsightService, NotDismissible, NotFound

log = logging.getLogger(__name__)


def _error(code: str, message: str) -> dict:
    return ErrorResponse(error=code, message=message).model_dump()


def handle(event: dict, service: InsightService) -> dict:
    try:
        request = Request.model_validate(event)
    except ValidationError:
        return _error("BAD_REQUEST", "The request does not match the contract.")
    try:
        if request.action is Action.LIST:
            return service.list(request.coachKey).model_dump(mode="json")
        if request.insightId is None:
            return _error("BAD_REQUEST", "insightId is required.")
        if request.action is Action.SET_IMPLEMENTED:
            if request.implemented is None:
                return _error("BAD_REQUEST", "implemented is required.")
            return service.set_implemented(request.coachKey, request.insightId, request.implemented).model_dump(mode="json")
        service.dismiss(request.coachKey, request.insightId)
        return {"dismissed": True}
    except NotFound:
        return _error("NOT_FOUND", "No such insight.")
    except NotDismissible:
        return _error("NOT_DISMISSIBLE", "An insight can be dismissed 60 days after it was listed.")
    except Exception as error:  # noqa: BLE001 - the caller gets a code, the log gets the type only
        log.error("api failed: %s", type(error).__name__)
        return _error("INTERNAL", "Something went wrong.")


def lambda_handler(event: dict, context: object) -> dict:
    from .. import wiring

    return handle(event, wiring.insight_service())
