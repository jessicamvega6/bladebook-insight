"""What produced a run: the code it ran on, and the words the models were given.

Two stamps, stored on every run record and eval report:
- commit: the git commit of the code, with "-dirty" when files had uncommitted changes. The deployed
  functions are told it by the stack (INSIGHTS_GIT_COMMIT); on a developer's machine git is asked.
- fingerprint: a hash of the analyst's and the checker's instructions, every tool's name and description,
  and the shape of what the models must send back. It changes only when what a model is told changes, so
  two runs with the same fingerprint and the same models were asked the same thing, whatever else was committed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from functools import cache
from pathlib import Path

from . import prompts
from .context import RunContext
from .graph import ReportDuplicates
from .guardrails import RecordOutcome, SubmitInsights
from .tools import build_tools

UNKNOWN = "unknown"


@cache
def fingerprint() -> str:
    # Tools are built for one run's months, which only changes the months their argument accepts: a tool's
    # name and description are the same for every coach and month, so any one month stands in here.
    nobody = RunContext(coach_key="", period="2000-01", snapshots={"2000-01": None},  # type: ignore[dict-item]
                        previous=[], outcome_evidence={})
    tools = build_tools(nobody)
    told = {
        "analyst": prompts.ANALYST_SYSTEM,
        "checker": prompts.CHECKER_SYSTEM,
        "nudge": prompts.NUDGE,
        "tools": [[tool.name, tool.description] for tool in tools],
        "replies": [model.model_json_schema() for model in (SubmitInsights, RecordOutcome, ReportDuplicates)],
    }
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode()).hexdigest()[:12]


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=Path(__file__).parent, capture_output=True, text=True,  # noqa: S603, S607
                          timeout=5, check=True)
    return done.stdout.strip()


@cache
def commit() -> str:
    told = os.environ.get("INSIGHTS_GIT_COMMIT", "").strip()
    if told:
        return told
    try:
        head = _git("rev-parse", "--short=12", "HEAD")
        return head + ("-dirty" if _git("status", "--porcelain", "--untracked-files=no") else "")
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN


def stamp() -> dict[str, str]:
    return {"commit": commit(), "fingerprint": fingerprint()}
