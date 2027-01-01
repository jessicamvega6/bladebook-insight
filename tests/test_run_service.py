"""The whole run, end to end, with scripted models and in-memory storage."""

from datetime import UTC, datetime

import pytest
from langchain_core.messages import AIMessage

from bladebook_insights.agent.models import ScriptedChatModel
from bladebook_insights.config.settings import Settings
from bladebook_insights.dto.insight import RunStatus
from bladebook_insights.repository.memory import MemoryExports, MemoryInsights, MemoryRuns
from bladebook_insights.service.insight_service import InsightService
from bladebook_insights.service.run_service import RunFailed, RunService
from evals import reference_analyst
from evals.scenarios import PERIOD, scenarios

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
BY_ID = {scenario.id: scenario for scenario in scenarios()}


def service_for(name, analyst=None, checker=None, turns=14):
    scenario = BY_ID[name]
    insights, runs = MemoryInsights(scenario.previous), MemoryRuns()
    reference = reference_analyst.models(PERIOD)
    settings = Settings.from_env()
    settings = settings.__class__(**{**settings.__dict__, "max_model_turns": turns})
    service = RunService(MemoryExports(scenario.snapshots), insights, runs, analyst or reference[0],
                         checker or reference[1], settings, clock=lambda: NOW)
    return scenario, service, insights, runs


def call(name, args, n=0):
    return {"name": name, "args": args, "id": f"c{n}", "type": "tool_call"}


def good_insight(**changes):
    return {"category": "ADD_CAPACITY", "weekday": None, "start_hour": None, "title": "Add a second Saturday block",
            "recommendation": "Add an afternoon block on Saturdays next to the morning one from next month.",
            "rationale": "Saturday lessons are full every week while other days have room.",
            "estimated_monthly_impact_minor": 8000, "evidence": [f"{PERIOD}.summary.revenue_minor"], **changes}


def scripted(*steps):
    """A model that plays `steps` in order, whatever it is told."""
    left = list(steps)
    return ScriptedChatModel(script=lambda messages: fresh(left.pop(0)))


def fresh(message):
    """LangGraph merges messages by id, so a message played twice needs a new id each time."""
    return message.model_copy(update={"id": None})


SUMMARY = AIMessage(content="", tool_calls=[call("get_summary", {"period": PERIOD})])


def test_a_new_insight_is_stored_with_evidence_values_from_code_not_from_the_model():
    scenario, service, insights, _ = service_for("dead-tuesday-mornings")
    run = service.run(scenario.coach_key, PERIOD)
    assert run.status is RunStatus.COMPLETED and run.newInsightCount >= 1
    stored = insights.list(scenario.coach_key)
    tuesday = next(item for item in stored if item.target.weekday == "TUE")
    assert tuesday.evidence[0].key.startswith(f"{PERIOD}.blocks.TUE.06")
    assert isinstance(tuesday.evidence[0].value, float)
    assert tuesday.retainUntil == "2027-01-30T09:00:00Z"  # 60 days after 1 December


def test_the_same_month_is_never_run_twice():
    scenario, service, insights, _ = service_for("dead-tuesday-mornings")
    service.run(scenario.coach_key, PERIOD)
    count = len(insights.list(scenario.coach_key))
    assert service.run(scenario.coach_key, PERIOD) is None
    assert len(insights.list(scenario.coach_key)) == count


def test_an_insight_already_listed_is_not_listed_again_and_the_page_says_no_new_insight():
    repeat = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight(
        category="FILL_EMPTY_SLOTS", weekday="TUE", title="Fill Tuesday mornings again")]}, 1)])
    scenario, service, insights, runs = service_for("same-problem-as-last-month", analyst=scripted(SUMMARY, repeat))
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.duplicateCount) == (0, 1)
    assert len(insights.list(scenario.coach_key)) == 1
    page = InsightService(insights, runs, clock=lambda: NOW).list(scenario.coach_key)
    assert page.noNewInsight is True and page.lastRunAt == "2026-12-01T09:00:00Z"


def test_the_checker_model_catches_a_repeat_the_rule_missed():
    scenario, service, insights, _ = service_for("reworded-repeat")
    run = service.run(scenario.coach_key, PERIOD)
    assert run.duplicateCount == 1
    assert all(item.category != "REDUCE_FAMILY_CANCELLATIONS" or item.insightId == "b" * 16
               for item in insights.list(scenario.coach_key))


def test_a_checker_that_invents_an_insight_id_is_ignored():
    liar = scripted(AIMessage(content="", tool_calls=[call("ReportDuplicates", {
        "decisions": [{"candidate": 0, "duplicate_of": "9" * 16}]})]))
    submit = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight()]}, 1)])
    scenario, service, _, _ = service_for("reworded-repeat", analyst=scripted(SUMMARY, submit), checker=liar)
    assert service.run(scenario.coach_key, PERIOD).newInsightCount == 1


@pytest.mark.parametrize("name,verdict", [("implemented-and-it-worked", "POSITIVE"),
                                           ("implemented-and-it-hurt", "NEGATIVE"),
                                           ("implemented-no-real-change", "NEUTRAL"),
                                           ("implemented-too-recently", "PENDING")])
def test_an_implemented_insight_gets_its_verdict(name, verdict):
    scenario, service, insights, _ = service_for(name)
    service.run(scenario.coach_key, PERIOD)
    outcome = insights.get(scenario.coach_key, scenario.previous[0].insightId).outcome
    assert outcome.verdict == verdict
    assert (outcome.changePct is None) == (verdict == "PENDING")


def test_the_model_cannot_overrule_the_verdict_the_numbers_give():
    scenario = BY_ID["implemented-and-it-hurt"]
    insight_id = scenario.previous[0].insightId
    wrong = AIMessage(content="", tool_calls=[
        call("record_outcome", {"insight_id": insight_id, "verdict": "POSITIVE",
                                "explanation": "It clearly worked very well for the coach."}, 2),
        call("submit_insights", {"insights": []}, 3)])
    look = AIMessage(content="", tool_calls=[call("get_outcome_evidence", {"insight_id": insight_id}, 1)])
    empty = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": []}, 4)])
    scenario, service, insights, _ = service_for("implemented-and-it-hurt", analyst=scripted(look, wrong, empty, empty))
    service.run(scenario.coach_key, PERIOD)
    outcome = insights.get(scenario.coach_key, insight_id).outcome
    assert outcome.verdict == "NEGATIVE"  # the code's verdict, with a plain fallback explanation
    assert "Revenue per day went from" in outcome.explanation


def test_a_submission_citing_numbers_the_model_never_saw_is_sent_back_then_dropped():
    made_up = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight(
        evidence=[f"{PERIOD}.summary.profit_margin"])]}, 1)])
    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, made_up, made_up, made_up))
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.rejectedCount, run.modelTurns) == (0, 1, 4)
    assert insights.list(scenario.coach_key) == []


@pytest.mark.parametrize("text", ["Email dana@example.com about Saturday lessons this month.",
                                  "Call the family on 312-555-0142 about Saturday lessons.",
                                  "See https://example.com/pricing for Saturday lesson ideas.",
                                  "Student 3f9a1c2b7d4e5f60a1b2 cancels Saturday lessons too often."])
def test_text_with_contact_details_links_or_ids_never_reaches_the_coach(text):
    bad = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight(rationale=text)]}, 1)])
    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, bad, bad, bad))
    assert service.run(scenario.coach_key, PERIOD).rejectedCount == 1
    assert insights.list(scenario.coach_key) == []


def test_a_model_that_never_submits_runs_out_of_turns_and_the_run_fails():
    forever = ScriptedChatModel(script=lambda messages: fresh(SUMMARY))
    scenario, service, _, runs = service_for("healthy-business", analyst=forever, turns=5)
    with pytest.raises(RunFailed):
        service.run(scenario.coach_key, PERIOD)
    run = runs.items[(scenario.coach_key, PERIOD)]
    assert (run.status, run.modelTurns) == (RunStatus.FAILED, 5)
    assert runs.latest_completed(scenario.coach_key) is None  # "last checked" does not move


def test_a_model_that_answers_in_prose_is_nudged_once_then_the_run_fails():
    chatty = ScriptedChatModel(script=lambda messages: AIMessage(content="Here are my thoughts."))
    scenario, service, _, _ = service_for("healthy-business", analyst=chatty)
    with pytest.raises(RunFailed, match="stopped without submitting"):
        service.run(scenario.coach_key, PERIOD)


def test_a_failed_run_can_be_retried():
    scenario, service, _, _ = service_for("healthy-business",
                                          analyst=ScriptedChatModel(script=lambda m: AIMessage(content="no")))
    with pytest.raises(RunFailed):
        service.run(scenario.coach_key, PERIOD)
    service._analyst = reference_analyst.models(PERIOD)[0]
    assert service.run(scenario.coach_key, PERIOD).status is RunStatus.COMPLETED


def test_no_export_for_the_month_fails_the_run():
    scenario, service, _, _ = service_for("healthy-business")
    with pytest.raises(RunFailed, match="no export"):
        service.run(scenario.coach_key, "2027-03")


def test_the_model_can_only_ask_for_months_that_were_loaded():
    other = AIMessage(content="", tool_calls=[call("get_summary", {"period": "2025-01"})])
    done = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": []}, 1)])
    seen = []

    def script(messages):
        seen.append(messages[-1])
        return other if len(seen) == 1 else done

    scenario, service, _, _ = service_for("healthy-business", analyst=ScriptedChatModel(script=script))
    service.run(scenario.coach_key, PERIOD)
    assert seen[1].status == "error"


@pytest.mark.parametrize("change", [{"title": "Raise your Saturday price by ten dollars"},
                                    {"recommendation": "Charge more for the Saturday block from next month onward."},
                                    {"category": "PRICING", "title": "Put your prices up in the new year"}])
def test_a_price_rise_is_sent_back_then_dropped_whatever_category_it_arrives_in(change):
    bad = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight(**change)]}, 1)])
    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, bad, bad, bad))
    assert service.run(scenario.coach_key, PERIOD).rejectedCount == 1
    assert insights.list(scenario.coach_key) == []


def test_a_lower_price_and_talk_of_fill_rates_are_not_mistaken_for_a_price_rise():
    from bladebook_insights.agent.guardrails import suggests_price_rise

    for text in ["Lower the price of your Tuesday 6 AM block", "Raise your fill rate on Tuesday mornings",
                 "Families cancel at a higher rate on Fridays", "Use one hourly rate for both morning blocks",
                 "Turn on the late-payment fee"]:
        assert not suggests_price_rise(text), text


def test_an_insight_about_one_block_keeps_its_block_number_and_a_made_up_number_is_refused():
    def submit(block):
        return AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [good_insight(block_seq=block)]}, 1)])

    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, submit(1)))
    service.run(scenario.coach_key, PERIOD)
    stored = insights.list(scenario.coach_key)[0]
    assert (stored.target.blockSeq, stored.target.weekday, stored.fingerprint) == (1, None, "ADD_CAPACITY|B1")

    refused = scripted(SUMMARY, submit(77), submit(77), submit(77))
    scenario, service, insights, _ = service_for("healthy-business", analyst=refused)
    assert service.run(scenario.coach_key, PERIOD).rejectedCount == 1
    assert insights.list(scenario.coach_key) == []


def two_ways(n):
    return [good_insight(category="FILL_EMPTY_SLOTS", weekday="TUE", title=f"Fill Tuesday mornings, way {index}")
            for index in range(n)]


def test_two_insights_may_share_a_category_and_target_but_a_third_is_sent_back_then_dropped():
    def submit(n):
        return AIMessage(content="", tool_calls=[call("submit_insights", {"insights": two_ways(n)}, 1)])

    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, submit(2)))
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.rejectedCount) == (2, 0)
    assert {item.fingerprint for item in insights.list(scenario.coach_key)} == {"FILL_EMPTY_SLOTS|TUE"}

    scenario, service, insights, _ = service_for("healthy-business", analyst=scripted(SUMMARY, *[submit(3)] * 3))
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.rejectedCount) == (2, 1)


def test_a_different_action_for_a_time_already_advised_on_is_kept_when_the_checker_calls_it_new():
    new = scripted(AIMessage(content="", tool_calls=[call("ReportDuplicates", {
        "decisions": [{"candidate": 0, "duplicate_of": None}]})]))
    submit = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": two_ways(1)}, 1)])
    scenario, service, insights, _ = service_for("same-problem-as-last-month", analyst=scripted(SUMMARY, submit),
                                                 checker=new)
    assert scenario.previous[0].fingerprint == "FILL_EMPTY_SLOTS|TUE"
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.duplicateCount) == (1, 0)
    assert len(insights.list(scenario.coach_key)) == 2


def test_when_the_checker_never_answers_the_category_and_target_rule_decides():
    silent = scripted(*[AIMessage(content="I would rather not say.")] * 2)
    submit = AIMessage(content="", tool_calls=[call("submit_insights", {"insights": [
        *two_ways(1), good_insight()]}, 1)])
    scenario, service, insights, _ = service_for("same-problem-as-last-month", analyst=scripted(SUMMARY, submit),
                                                 checker=silent)
    run = service.run(scenario.coach_key, PERIOD)
    assert (run.newInsightCount, run.duplicateCount) == (1, 1)


def test_every_run_record_says_which_code_and_which_instructions_produced_it(monkeypatch):
    from bladebook_insights.agent import prompts, version

    monkeypatch.setenv("INSIGHTS_GIT_COMMIT", "abc123def456")
    version.commit.cache_clear()
    scenario, service, _, runs = service_for("dead-tuesday-mornings")
    run = service.run(scenario.coach_key, PERIOD)
    assert run.agent == {"commit": "abc123def456", "fingerprint": version.fingerprint()}
    assert runs.items[(scenario.coach_key, PERIOD)].agent == run.agent
    version.commit.cache_clear()

    # The fingerprint follows what the models are told, and nothing else.
    before = version.fingerprint()
    assert len(before) == 12 and version.fingerprint() == before
    monkeypatch.setattr(prompts, "ANALYST_SYSTEM", prompts.ANALYST_SYSTEM + "One more rule.")
    version.fingerprint.cache_clear()
    assert version.fingerprint() != before
    monkeypatch.undo()
    version.fingerprint.cache_clear()
    assert version.fingerprint() == before


def test_a_failed_run_is_stamped_too():
    silent = ScriptedChatModel(script=lambda _: AIMessage(content="no"))
    scenario, service, _, runs = service_for("dead-tuesday-mornings", analyst=silent)
    with pytest.raises(RunFailed):
        service.run(scenario.coach_key, PERIOD)
    assert set(runs.items[(scenario.coach_key, PERIOD)].agent) == {"commit", "fingerprint"}
