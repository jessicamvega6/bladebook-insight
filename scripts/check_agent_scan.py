"""Fails the build when Agentic Radar's scan of the agent finds a weakness.

    agentic-radar scan langgraph -i src/bladebook_insights -o graph.json --export-graph-json
    python scripts/check_agent_scan.py graph.json

Radar attaches its findings to tools by kind: a code interpreter or shell, web search, a document loader,
or another model. The agent's own tools (functions under `@tool`) are the kind it calls "default", and those
it only lists. So a tool of any other kind is a finding, and so is anything Radar marks as vulnerable itself.
"""

from __future__ import annotations

import json
import sys

OWN_TOOL = "default"


def findings(graph: dict) -> list[str]:
    found = []
    for tool in graph.get("tools", []):
        if tool.get("category") != OWN_TOOL:
            found.append(f"tool \"{tool['name']}\" is a {tool.get('category')} tool")
    for kind in ("tools", "agents", "nodes"):
        for item in graph.get(kind, []):
            for weakness in item.get("vulnerabilities") or []:
                found.append(f"{item['name']}: {weakness.get('name', weakness)}")
    return found


def main(path: str) -> int:
    with open(path, encoding="utf-8") as file:
        graph = json.load(file)
    own = sorted(tool["name"] for tool in graph.get("tools", []) if tool.get("category") == OWN_TOOL)
    print(f"Agentic Radar listed {len(graph.get('agents', []))} agent(s) and {len(graph.get('tools', []))} tool(s).")
    print(f"The agent's own tools: {', '.join(own) or 'none'}")
    found = findings(graph)
    if not found:
        print("No findings.")
        return 0
    for line in found:
        print(f"::error title=Agentic Radar finding::{line}")
    print(f"{len(found)} finding(s). The report linked from the pull request's checks explains each.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
