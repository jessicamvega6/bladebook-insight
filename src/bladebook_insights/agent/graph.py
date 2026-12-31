"""The agent, as a LangGraph state machine.

    START -> analyst <-> tools -> dedupe -> END
                 \\-> nudge -/

`analyst` is the model choosing what to look at. `tools` runs what it asked for, applies the
guardrails to anything it tries to submit, and counts turns. `dedupe` removes anything the
coach has already been told. A second, cheaper model judges that, so a different action for a
time the coach has already had advice about gets through; the fingerprint rule (same category
and target) only stands in when that model gives no usable answer.
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from ..dto.insight import Insight, Target
from . import guardrails, prompts
from .context import RunContext
from .state import AgentState
from .tools import RECORD, SUBMIT, build_tools

MAX_REJECTED_SUBMISSIONS = 2


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate: int = Field(ge=0, description="Index of the new suggestion.")
    duplicate_of: str | None = Field(default=None, description="insight_id it repeats, or null if it is new.")


class ReportDuplicates(BaseModel):
    """Say, for every candidate, whether it repeats an existing suggestion."""

    model_config = ConfigDict(extra="forbid")
    decisions: list[Decision]


def _usage(message: AIMessage) -> dict:
    used = message.usage_metadata or {}
    return {"input_tokens": used.get("input_tokens", 0), "output_tokens": used.get("output_tokens", 0)}


def fingerprint(candidate: dict) -> str:
    target = Target(weekday=candidate.get("weekday"), startHour=candidate.get("start_hour"),
                    blockSeq=candidate.get("block_seq"))
    return f"{candidate['category']}|{target.label()}"


def build_graph(analyst: BaseChatModel, checker: BaseChatModel, ctx: RunContext):
    tools = build_tools(ctx)
    by_name = {tool.name: tool for tool in tools}
    analyst_with_tools = analyst.bind_tools(tools)
    checker_with_tool = checker.bind_tools([ReportDuplicates])

    def analyst_node(state: AgentState) -> dict:
        reply = analyst_with_tools.invoke([SystemMessage(prompts.ANALYST_SYSTEM), *state["messages"]])
        return {"messages": [reply], "turns": 1, **_usage(reply)}

    def tools_node(state: AgentState) -> dict:
        update: dict = {"messages": []}
        outcomes = dict(state.get("outcomes") or {})
        for call in state["messages"][-1].tool_calls:
            status, content = "success", ""
            if call["name"] == SUBMIT:
                passed, problems = guardrails.check_submission(call["args"], ctx)
                last_chance = state.get("rejected_submissions", 0) >= MAX_REJECTED_SUBMISSIONS
                if problems and not last_chance:
                    status, content = "error", "Not accepted. Fix and call submit_insights again:\n" + "\n".join(problems)
                    update["rejected_submissions"] = 1
                else:
                    # Either clean, or out of retries: keep what passed and drop the rest.
                    update["candidates"] = passed
                    update["rejected"] = len(call["args"].get("insights") or []) - len(passed)
                    content = "Accepted."
            elif call["name"] == RECORD:
                outcome, problem = guardrails.check_outcome(call["args"], ctx)
                if problem:
                    status, content = "error", problem
                else:
                    outcomes[outcome["insight_id"]] = outcome
                    ctx.outcome_recorded.add(outcome["insight_id"])
                    content = "Recorded."
            elif call["name"] in by_name:
                try:
                    content = by_name[call["name"]].invoke(call["args"])
                except Exception as error:  # noqa: BLE001 - a bad argument is the model's to fix
                    status, content = "error", f"{type(error).__name__}: {str(error)[:300]}"
            else:
                status, content = "error", f"No tool named {call['name']}."
            update["messages"].append(ToolMessage(content=content, tool_call_id=call["id"], status=status))
        update["outcomes"] = outcomes
        if update.get("candidates") is None and state.get("turns", 0) >= ctx.max_turns:
            update["failure"] = "turn budget used up before a submission was accepted"
        return update

    def nudge_node(state: AgentState) -> dict:
        if state.get("nudges", 0) >= 1:
            return {"failure": "the model stopped without submitting"}
        return {"messages": [HumanMessage(prompts.NUDGE)], "nudges": 1}

    def dedupe_node(state: AgentState) -> dict:
        fresh, duplicates = list(state.get("candidates") or []), []
        usage = {"input_tokens": 0, "output_tokens": 0}
        if fresh and ctx.previous:
            verdicts, usage = _ask_checker(checker_with_tool, fresh, ctx.previous)
            by = "checker"
            if verdicts is None:
                # No judgement to go on, so be strict: anything with the category and target of an old insight goes.
                known = {item.fingerprint: item.insightId for item in ctx.previous}
                verdicts = {index: known[fingerprint(candidate)] for index, candidate in enumerate(fresh)
                            if fingerprint(candidate) in known}
                by = "rule"
            still_fresh = []
            for index, candidate in enumerate(fresh):
                if index in verdicts:
                    duplicates.append({"title": candidate["title"], "duplicate_of": verdicts[index], "by": by})
                else:
                    still_fresh.append(candidate)
            fresh = still_fresh
        return {"fresh": fresh, "duplicates": duplicates, **usage}

    def after_analyst(state: AgentState) -> str:
        return "tools" if state["messages"][-1].tool_calls else "nudge"

    def after_tools(state: AgentState) -> str:
        if state.get("failure"):
            return END
        return "dedupe" if state.get("candidates") is not None else "analyst"

    def after_nudge(state: AgentState) -> str:
        return END if state.get("failure") else "analyst"

    graph = StateGraph(AgentState)
    graph.add_node("analyst", analyst_node)
    graph.add_node("tools", tools_node)
    graph.add_node("nudge", nudge_node)
    graph.add_node("dedupe", dedupe_node)
    graph.add_edge(START, "analyst")
    graph.add_conditional_edges("analyst", after_analyst, ["tools", "nudge"])
    graph.add_conditional_edges("tools", after_tools, ["analyst", "dedupe", END])
    graph.add_conditional_edges("nudge", after_nudge, ["analyst", END])
    graph.add_edge("dedupe", END)
    return graph.compile()


def _ask_checker(checker, fresh: list[dict], previous: list[Insight]) -> tuple[dict[int, str] | None, dict]:
    """Asks the checker model which candidates repeat an old insight. Returns {index: insight_id}, or None
    when it never gave a usable answer."""
    lines = ["New suggestions:"]
    lines += [f"[{index}] {item['category']} / {fingerprint(item).split('|')[1]}: {item['title']}. "
              f"{item['recommendation']}" for index, item in enumerate(fresh)]
    lines.append("\nAlready given to the coach:")
    lines += [f"[{item.insightId}] {item.category.value} / {item.target.label()}: {item.title}. "
              f"{item.recommendation}" for item in previous]
    lines.append("\nCall report_duplicates.")
    messages = [SystemMessage(prompts.CHECKER_SYSTEM), HumanMessage("\n".join(lines))]
    usage = {"input_tokens": 0, "output_tokens": 0}
    ids = {item.insightId for item in previous}
    for _ in range(2):  # one retry if the model answers in prose instead of calling the tool
        reply = checker.invoke(messages)
        for key, value in _usage(reply).items():
            usage[key] += value
        calls = [call for call in reply.tool_calls if call["name"] == ReportDuplicates.__name__]
        if calls:
            try:
                report = ReportDuplicates.model_validate(calls[0]["args"])
            except ValueError:
                continue
            # An id the checker invented, or an index out of range, is ignored rather than trusted.
            return ({d.candidate: d.duplicate_of for d in report.decisions
                     if d.duplicate_of in ids and d.candidate < len(fresh)}, usage)
    return None, usage


def initial_state(ctx: RunContext) -> AgentState:
    return {"messages": [HumanMessage(prompts.analyst_task(ctx))], "candidates": None, "outcomes": {}}
