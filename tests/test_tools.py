"""The tools as the model and the agent scan see them."""

import ast
from pathlib import Path

from bladebook_insights.agent import tools as tools_module
from bladebook_insights.agent.context import RunContext
from bladebook_insights.agent.guardrails import RecordOutcome, SubmitInsights
from bladebook_insights.agent.tools import RECORD, SUBMIT, build_tools
from evals.scenarios import PERIOD, scenarios


def tool_list():
    scenario = scenarios()[0]
    ctx = RunContext(coach_key=scenario.coach_key, period=PERIOD, previous=[], outcome_evidence={},
                     snapshots={item.period: item for item in scenario.snapshots})
    return build_tools(ctx)


def built():
    return {item.name: item for item in tool_list()}


def test_the_agent_has_exactly_these_tools():
    # Giving the model a new tool widens what it can do. Adding one fails here until its name is added on purpose.
    assert sorted(item.name for item in tool_list()) == [
        "compare_months", "get_block_totals", "get_blocks", "get_cancellations", "get_outcome_evidence",
        "get_payments", "get_previous_insights", "get_pricing", "get_students", "get_summary", "get_time_off",
        "record_outcome", "submit_insights",
    ]


def test_every_tool_is_a_decorated_function_so_the_agent_scan_lists_it():
    # Agentic Radar finds a tool by a decorator named `tool` on a function, and nothing else.
    tree = ast.parse(Path(tools_module.__file__).read_text())
    decorated = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and any(
        getattr(getattr(mark, "func", mark), "id", None) == "tool" for mark in node.decorator_list)}
    assert decorated == set(built())


def test_each_description_is_one_line_and_the_two_closing_tools_say_what_their_schemas_say():
    tools = built()
    assert all(item.description and "\n" not in item.description for item in tools.values())
    assert tools[SUBMIT].description == SubmitInsights.__doc__
    assert tools[RECORD].description == RecordOutcome.__doc__
