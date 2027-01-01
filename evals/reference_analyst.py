"""A rule-based stand-in for the analyst model.

It is not the agent and its score says nothing about the agent. It exists so the dataset
and graders can be checked without spending money: if simple thresholds cannot find a
scenario's planted pattern, the scenario is broken, not the model. Tests use it too.
"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from bladebook_insights.agent.models import ScriptedChatModel


def _call(name: str, args: dict, n: int) -> dict:
    return {"name": name, "args": args, "id": f"call-{n}", "type": "tool_call"}


def _results(messages: list[BaseMessage]) -> dict[str, dict]:
    names = {call["id"]: call["name"] for m in messages if isinstance(m, AIMessage) for call in m.tool_calls}
    found: dict[str, dict] = {}
    for message in messages:
        if isinstance(message, ToolMessage) and message.status == "success" and message.content.startswith("{"):
            found[names[message.tool_call_id] + "#" + message.tool_call_id] = json.loads(message.content)
    return found


def analyst_script(period: str):
    def script(messages: list[BaseMessage]) -> AIMessage:
        results = _results(messages)
        by_tool = {name.split("#")[0]: value for name, value in results.items()}
        n = sum(len(m.tool_calls) for m in messages if isinstance(m, AIMessage))
        if "get_previous_insights" not in by_tool:
            return AIMessage(content="", tool_calls=[
                _call("get_previous_insights", {}, n), _call("get_summary", {"period": period}, n + 1),
                _call("get_blocks", {"period": period}, n + 2), _call("get_cancellations", {"period": period}, n + 3),
                _call("get_pricing", {"period": period}, n + 4), _call("get_students", {"period": period}, n + 5),
                _call("get_payments", {"period": period}, n + 6)])
        waiting = by_tool["get_previous_insights"]["awaiting_outcome"]
        evidence = {v["insight_id"]: v for k, v in results.items() if k.startswith("get_outcome_evidence")}
        if waiting and not evidence:
            return AIMessage(content="", tool_calls=[
                _call("get_outcome_evidence", {"insight_id": item}, n + i) for i, item in enumerate(waiting)])
        recorded = any(call["name"] == "record_outcome" for m in messages if isinstance(m, AIMessage)
                       for call in m.tool_calls)
        calls = []
        if waiting and not recorded:
            calls = [_call("record_outcome", {
                "insight_id": item, "verdict": proof["verdict"],
                "explanation": f"Revenue per day changed by {proof['change_pct']} percent against the month before."},
                n + i) for i, (item, proof) in enumerate(evidence.items())]
        listed = {(item["category"], item["target"]) for item in by_tool["get_previous_insights"]["previous_insights"]}
        calls.append(_call("submit_insights", {"insights": _insights(period, by_tool, listed)}, n + 50))
        return AIMessage(content="", tool_calls=calls)

    return script


def _insights(period: str, by_tool: dict, listed: set) -> list[dict]:
    summary, blocks = by_tool["get_summary"]["data"], by_tool["get_blocks"]["data"]
    cancels, pricing, students, payments = (by_tool[name]["data"] for name in (
        "get_cancellations", "get_pricing", "get_students", "get_payments"))
    found: list[dict] = []

    def add(category: str, weekday: str | None, title: str, evidence: list[str], hour: int | None = None,
            block: int | None = None) -> None:
        if (category, weekday or "ALL") in listed or any(item["category"] == category for item in found):
            return
        found.append({"category": category, "weekday": weekday, "start_hour": hour, "block_seq": block, "title": title,
                      "recommendation": f"{title}. Start this week and review it at the end of the month.",
                      "rationale": "The monthly figures point at this more strongly than anything else.",
                      "estimated_monthly_impact_minor": None, "evidence": evidence})

    if summary["lessons_offered"] < 20 or summary["exception_month"] == "yes":
        return []
    # A time that is booked and then cancelled is not one "nobody books": count a block as dead only when at
    # least three quarters of what it offered was never booked at all.
    dead = [(name, row) for name, row in blocks.items()
            if row["offered"] >= 6 and row["never_booked"] >= 0.75 * row["offered"]]
    if dead:
        name, row = dead[0]
        add("FILL_EMPTY_SLOTS", row["weekday"], "Fill the lessons nobody books in this block",
            [f"{period}.blocks.{name}.utilization_pct"], row["start_hour"], row["block_seq"])
    by_cause = cancels["by_cause"]
    coach = sum(by_cause[cause]["count"] for cause in ("COACH", "TIME_OFF", "SCHEDULE"))
    if coach >= 0.1 * (summary["lessons_booked"] + summary["cancellations"]):
        add("REDUCE_COACH_CANCELLATIONS", None, "Cancel fewer of your own booked lessons",
            [f"{period}.cancellations.by_cause.COACH.count"])
    # A late cancellation is owed, so it is only a money problem when the coach waives it.
    if cancels["family_cancellation_rate_pct"] >= 5 and cancels["late_waived_pct"] >= 50:
        add("REDUCE_FAMILY_CANCELLATIONS", None, "Stop waiving late cancellations",
            [f"{period}.cancellations.late_waived_by_coach.value_minor"])
    if pricing["full_blocks"] >= 3 and pricing["quiet_blocks"] + (summary["utilization_pct"] < 85) >= 1:
        add("ADD_CAPACITY", None, "Add lesson times next to the blocks that always fill",
            [f"{period}.pricing.full_blocks"])
    if students["regulars_without_a_repeating_booking"] >= 3:
        add("RETENTION", None, "Move your weekly regulars onto repeating bookings",
            [f"{period}.students.regulars_without_a_repeating_booking"])
    if students["top_student_revenue_share_pct"] >= 35:
        add("CONCENTRATION_RISK", None, "Spread your income across more families",
            [f"{period}.students.top_student_revenue_share_pct"])
    # Unpaid is not overdue: only money past the coach's own deadline is worth chasing.
    if payments["overdue_pct_of_revenue"] >= 10:
        add("COLLECT_PAYMENTS", None, "Collect the payments that are overdue",
            [f"{period}.payments.overdue.value_minor"])
    return found


def checker_script(messages: list[BaseMessage]) -> AIMessage:
    """Calls it a duplicate when a candidate shares a category with something already given."""
    text = messages[-1].content
    new, old = text.split("Already given to the coach:")
    given = {line.split("] ")[1].split(" /")[0]: line[1:17] for line in old.splitlines() if line.startswith("[")}
    decisions = []
    for line in new.splitlines():
        if line.startswith("["):
            index, category = int(line[1:line.index("]")]), line.split("] ")[1].split(" /")[0]
            decisions.append({"candidate": index, "duplicate_of": given.get(category)})
    return AIMessage(content="", tool_calls=[_call("ReportDuplicates", {"decisions": decisions}, 0)])


def models(period: str) -> tuple[ScriptedChatModel, ScriptedChatModel]:
    return ScriptedChatModel(script=analyst_script(period)), ScriptedChatModel(script=checker_script)
