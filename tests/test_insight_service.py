from datetime import UTC, datetime

import pytest

from bladebook_insights.controller.api_handler import handle
from bladebook_insights.dto.insight import Insight, Outcome, Run, RunStatus
from bladebook_insights.repository.memory import MemoryInsights, MemoryRuns
from bladebook_insights.service.insight_service import InsightService, NotDismissible, NotFound

COACH, OTHER = "a" * 40, "b" * 40
ID = "1" * 16


def insight(**changes) -> Insight:
    return Insight(**{**dict(
        insightId=ID, coachKey=COACH, period="2026-11", createdAt="2026-12-01T09:00:00Z",
        retainUntil="2027-01-30T09:00:00Z", category="PRICING", title="Charge more on Saturdays",
        recommendation="Raise the Saturday price.", rationale="Saturdays are full."), **changes})


def service(now: datetime, *items: Insight, new: int = 1):
    runs = MemoryRuns()
    runs.save(Run(coachKey=COACH, period="2026-11", status=RunStatus.COMPLETED, startedAt="2026-12-01T09:00:00Z",
                  completedAt="2026-12-01T09:01:00Z", newInsightCount=new))
    return InsightService(MemoryInsights(list(items)), runs, clock=lambda: now)


DAY_59 = datetime(2027, 1, 29, 9, tzinfo=UTC)
DAY_60 = datetime(2027, 1, 30, 9, tzinfo=UTC)


def test_the_list_carries_the_last_run_date_and_hides_the_dismiss_button_until_day_60():
    assert service(DAY_59, insight()).list(COACH).insights[0].dismissible is False
    page = service(DAY_60, insight()).list(COACH)
    assert page.insights[0].dismissible is True
    assert (page.lastRunAt, page.noNewInsight) == ("2026-12-01T09:01:00Z", False)


def test_dismissing_before_60_days_is_refused_and_after_it_removes_the_insight():
    with pytest.raises(NotDismissible):
        service(DAY_59, insight()).dismiss(COACH, ID)
    late = service(DAY_60, insight())
    late.dismiss(COACH, ID)
    assert late.list(COACH).insights == []
    with pytest.raises(NotFound):
        late.dismiss(COACH, ID)


def test_ticking_stamps_the_time_and_unticking_clears_the_verdict():
    outcome = Outcome(verdict="POSITIVE", explanation="It went up.", baselinePeriod="2026-11", assessedAt="x")
    api = service(DAY_59, insight())
    assert api.set_implemented(COACH, ID, True).implementedAt == "2027-01-29T09:00:00Z"
    api._insights.update(COACH, ID, lambda item: item.model_copy(update={"outcome": outcome}))
    assert api.set_implemented(COACH, ID, True).outcome is not None  # ticking twice changes nothing
    cleared = api.set_implemented(COACH, ID, False)
    assert (cleared.implemented, cleared.implementedAt, cleared.outcome) == (False, None, None)


def test_one_coach_cannot_see_or_change_another_coachs_insight():
    api = service(DAY_60, insight())
    assert api.list(OTHER).insights == [] and api.list(OTHER).lastRunAt is None
    with pytest.raises(NotFound):
        api.set_implemented(OTHER, ID, True)
    with pytest.raises(NotFound):
        api.dismiss(OTHER, ID)


def test_no_new_insight_is_true_only_when_the_last_run_added_nothing():
    assert service(DAY_59, insight(), new=0).list(COACH).noNewInsight is True


@pytest.mark.parametrize("event,error", [
    ({"action": "LIST"}, "BAD_REQUEST"),
    ({"action": "LIST", "coachKey": "../../etc"}, "BAD_REQUEST"),
    ({"action": "LIST", "coachKey": COACH, "extra": 1}, "BAD_REQUEST"),
    ({"action": "DROP_TABLE", "coachKey": COACH}, "BAD_REQUEST"),
    ({"action": "DISMISS", "coachKey": COACH}, "BAD_REQUEST"),
    ({"action": "SET_IMPLEMENTED", "coachKey": COACH, "insightId": ID}, "BAD_REQUEST"),
    ({"action": "DISMISS", "coachKey": COACH, "insightId": "2" * 16}, "NOT_FOUND"),
    ({"action": "DISMISS", "coachKey": COACH, "insightId": ID}, "NOT_DISMISSIBLE"),
])
def test_the_api_answers_bad_requests_with_a_code(event, error):
    assert handle(event, service(DAY_59, insight()))["error"] == error


def test_the_api_lists_ticks_and_dismisses():
    api = service(DAY_60, insight())
    assert handle({"action": "LIST", "coachKey": COACH}, api)["insights"][0]["title"] == "Charge more on Saturdays"
    ticked = handle({"action": "SET_IMPLEMENTED", "coachKey": COACH, "insightId": ID, "implemented": True}, api)
    assert ticked["implemented"] is True
    assert handle({"action": "DISMISS", "coachKey": COACH, "insightId": ID}, api) == {"dismissed": True}


def test_an_unexpected_failure_tells_the_caller_nothing_about_it():
    class Broken:
        def list(self, coach_key):
            raise RuntimeError("secret detail")

    answer = handle({"action": "LIST", "coachKey": COACH}, Broken())
    assert answer == {"error": "INTERNAL", "message": "Something went wrong."}
