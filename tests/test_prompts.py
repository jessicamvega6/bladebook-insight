from bladebook_insights.agent.guardrails import unsafe_text
from bladebook_insights.agent.prompts import ANALYST_SYSTEM, CATEGORY_GUIDE
from bladebook_insights.dto.insight import Category


def test_every_category_is_explained_to_the_analyst():
    assert set(CATEGORY_GUIDE) == set(Category)
    for category, meaning in CATEGORY_GUIDE.items():
        assert f"- {category.value}: {meaning}" in ANALYST_SYSTEM


def test_the_analysts_instructions_end_with_the_category_list_and_hold_nothing_personal():
    assert ANALYST_SYSTEM.endswith(f"- COLLECT_PAYMENTS: {CATEGORY_GUIDE[Category.COLLECT_PAYMENTS]}\n")
    assert unsafe_text(ANALYST_SYSTEM.replace("2026-11.blocks.TUE.0600-0800.utilization_pct", "")) is None
