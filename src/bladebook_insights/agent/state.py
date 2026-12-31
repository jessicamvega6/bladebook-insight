"""The state LangGraph carries between nodes. Each node returns only the keys it changes."""

from __future__ import annotations

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


def _add(left: int, right: int) -> int:
    return left + right


class AgentState(TypedDict, total=False):
    # add_messages appends instead of replacing, which is what makes the loop a conversation.
    messages: Annotated[list[AnyMessage], add_messages]
    turns: Annotated[int, _add]
    nudges: Annotated[int, _add]
    input_tokens: Annotated[int, _add]
    output_tokens: Annotated[int, _add]
    rejected_submissions: Annotated[int, _add]
    candidates: list[dict] | None  # set once a submission passes the guardrails
    rejected: int
    outcomes: dict[str, dict]
    duplicates: list[dict]
    fresh: list[dict]
    failure: str | None
