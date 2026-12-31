"""All configuration comes from environment variables set by the CDK stack."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    region: str
    table_name: str
    export_bucket: str
    queue_url: str
    analyst_model_id: str
    checker_model_id: str
    judge_model_id: str
    guardrail_id: str
    guardrail_version: str
    history_periods: int
    max_model_turns: int
    max_insights_per_run: int
    analyst_max_tokens: int
    checker_max_tokens: int

    @staticmethod
    def from_env() -> Settings:
        env = os.environ
        return Settings(
            region=env.get("AWS_REGION", "us-east-1"),
            table_name=env.get("INSIGHTS_TABLE", ""),
            export_bucket=env.get("INSIGHTS_EXPORT_BUCKET", ""),
            queue_url=env.get("INSIGHTS_QUEUE_URL", ""),
            analyst_model_id=env.get("INSIGHTS_ANALYST_MODEL", "us.anthropic.claude-opus-5-6"),
            checker_model_id=env.get("INSIGHTS_CHECKER_MODEL", "us.anthropic.claude-haiku-5-5"),
            judge_model_id=env.get("INSIGHTS_JUDGE_MODEL", "us.amazon.nova-pro-v1:0"),
            guardrail_id=env.get("INSIGHTS_GUARDRAIL_ID", ""),
            guardrail_version=env.get("INSIGHTS_GUARDRAIL_VERSION", "DRAFT"),
            history_periods=_int("INSIGHTS_HISTORY_PERIODS", 3),
            max_model_turns=_int("INSIGHTS_MAX_MODEL_TURNS", 14),
            max_insights_per_run=_int("INSIGHTS_MAX_INSIGHTS", 4),
            analyst_max_tokens=_int("INSIGHTS_ANALYST_MAX_TOKENS", 16000),
            checker_max_tokens=_int("INSIGHTS_CHECKER_MAX_TOKENS", 2000),
        )
