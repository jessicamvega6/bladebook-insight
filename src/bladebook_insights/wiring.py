"""Builds the AWS-backed services once per Lambda container."""

from __future__ import annotations

import logging
from functools import cache

import boto3

from .config.settings import Settings
from .repository.dynamo import DynamoInsights, DynamoRuns
from .repository.s3_exports import S3Exports
from .service.dispatch_service import DispatchService
from .service.insight_service import InsightService

logging.getLogger().setLevel(logging.INFO)


@cache
def settings() -> Settings:
    return Settings.from_env()


@cache
def _table():
    return boto3.resource("dynamodb").Table(settings().table_name)


@cache
def _exports() -> S3Exports:
    return S3Exports(boto3.client("s3"), settings().export_bucket)


@cache
def insight_service() -> InsightService:
    return InsightService(DynamoInsights(_table()), DynamoRuns(_table()))


@cache
def dispatch_service() -> DispatchService:
    return DispatchService(_exports(), boto3.client("sqs"), settings().queue_url)


@cache
def run_service():
    # Imported here so the API and dispatcher never load LangGraph: their cold starts stay short.
    from .agent.models import bedrock_model
    from .service.run_service import RunService

    conf = settings()
    return RunService(
        _exports(), DynamoInsights(_table()), DynamoRuns(_table()),
        analyst=bedrock_model(conf.analyst_model_id, conf, conf.analyst_max_tokens),
        checker=bedrock_model(conf.checker_model_id, conf, conf.checker_max_tokens),
        settings=conf)
