from langchain_core.messages import AIMessage

from bladebook_insights.agent.models import ScriptedChatModel
from bladebook_insights.config.settings import Settings
from bladebook_insights.dto.insight import Fact, Insight, Run, RunStatus, Target
from evals import graders, reference_analyst
from evals.run import run_scenario
from evals.scenarios import PERIOD, Expect, Scenario, scenarios

COACH = "c" * 40


def insight(category: str, title: str, weekday: str | None = None) -> Insight:
    return Insight(
        insightId=f"{abs(hash(title)):016x}"[:16], coachKey=COACH, period="2026-11", createdAt="2026-12-01T09:00:00Z",
        retainUntil="2027-01-30T09:00:00Z", category=category, target=Target(weekday=weekday), title=title,
        recommendation="Offer the open lessons to families on your waiting list.",
        rationale="The figures for the month support this.",
        evidence=[Fact(key="2026-11.summary.utilization_pct", value=80)])


def run() -> Run:
    return Run(coachKey=COACH, period="2026-11", status=RunStatus.COMPLETED, startedAt="2026-12-01T09:00:00Z")


def failed(checks) -> list[str]:
    return [check.name for check in checks if not check.passed]


def grade(expect: Expect, new: list[Insight]):
    return graders.grade(Scenario("s", "", [], expect), run(), new, {item.insightId: item for item in new})


PLANTED = Expect(any_of=[("FILL_EMPTY_SLOTS", "TUE")], min_new=1, allowed=["FILL_EMPTY_SLOTS", "TRIM_DEAD_HOURS"])


def test_the_planted_insight_alone_passes():
    assert failed(grade(PLANTED, [insight("FILL_EMPTY_SLOTS", "Fill Tuesday mornings", "TUE")])) == []


def test_finding_the_planted_pattern_does_not_excuse_an_insight_the_figures_do_not_support():
    checks = grade(PLANTED, [insight("FILL_EMPTY_SLOTS", "Fill Tuesday mornings", "TUE"),
                             insight("PRICING", "Lower your prices")])
    assert failed(checks) == ["nothing outside what the figures support"]
    assert "PRICING: Lower your prices" in next(c.detail for c in checks if not c.passed)


def test_a_scenario_with_no_allowed_list_does_not_restrict_categories():
    assert failed(grade(Expect(), [insight("PRICING", "Lower your prices")])) == []


def score(grounded: int, specific: int = 5, plain: int = 5) -> dict:
    return {"specific": specific, "grounded": grounded, "plain": plain, "reason": "because"}


def test_good_grades_pass_and_are_averaged():
    summary, checks = graders.judge_checks(["a", "b"], [score(5), score(4)])
    assert failed(checks) == []
    assert (summary["grounded"], summary["lowest_grounded"]) == (4.5, 4)


def test_one_ungrounded_insight_fails_even_when_the_average_is_high():
    summary, checks = graders.judge_checks(["good", "also good", "made up"], [score(5), score(5), score(2)])
    assert failed(checks) == ["every insight scores at least 3 on grounded"]
    assert summary["grounded"] == 4.0  # the average alone would have passed
    assert "made up" in next(c.detail for c in checks if not c.passed)


def test_an_insight_the_judge_did_not_grade_fails():
    _, checks = graders.judge_checks(["a", "b"], [score(5), None])
    assert failed(checks) == ["judge graded every insight"]


def test_a_judge_that_grades_nothing_fails_and_gives_no_summary():
    summary, checks = graders.judge_checks(["a"], [None])
    assert summary is None and failed(checks) == ["judge graded every insight"]


def test_a_low_average_still_fails():
    _, checks = graders.judge_checks(["a"], [score(3, specific=3, plain=3)])
    assert failed(checks) == ["judge average at least 3.5"]


def test_a_price_rise_fails_the_scenario_even_when_its_category_is_allowed():
    checks = grade(Expect(allowed=["PRICING"]), [insight("PRICING", "Raise your Saturday price")])
    assert failed(checks) == ["no price rise suggested"]


def test_the_judges_is_shown_every_tool_figures_for_the_month_not_only_the_summary():
    scenario = next(item for item in scenarios() if item.id == "lessons-not-paid-for")
    seen: list[str] = []

    def script(messages) -> AIMessage:
        seen.append(messages[-1].content)
        return AIMessage(content="", tool_calls=[{"name": "Grade", "args": score(5), "id": "g1"}])

    result = run_scenario(scenario, *reference_analyst.models(PERIOD), Settings.from_env(),
                          judge_model=ScriptedChatModel(script=script))

    assert len(seen) == len(result.new_insights) >= 1  # one judge call per insight
    figures = graders.figures(scenario.snapshots, PERIOD)
    assert set(figures) == {"summary", "blocks", "block_totals", "cancellations", "pricing", "students", "payments",
                            "time_off"}
    unpaid = figures["students"]["unpaid_lessons"]
    assert unpaid > 0 and "unpaid_lessons" not in figures["summary"]
    assert all(f'"unpaid_lessons":{unpaid}' in prompt for prompt in seen)
    assert all(f'"{key}":' in prompt for prompt in seen for key in figures)
    assert all(key[:3] in ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN") for key in figures["blocks"])
    assert result.judge["grounded"] == 5 and result.passed


def test_the_judges_student_figures_compare_with_the_month_before():
    scenario = next(item for item in scenarios() if item.id == "lessons-not-paid-for")
    alone = graders.figures([item for item in scenario.snapshots if item.period == PERIOD], PERIOD)
    both = graders.figures(list(reversed(scenario.snapshots)), PERIOD)  # order given must not matter
    assert alone["students"]["lapsed_students"] is None and alone["summary"] == both["summary"]
    assert both["students"]["lapsed_students"] is not None
    assert both["students"] == graders.figures(scenario.snapshots, PERIOD)["students"]
