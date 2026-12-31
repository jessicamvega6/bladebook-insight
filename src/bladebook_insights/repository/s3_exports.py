"""Reads BladeBook's monthly export from S3 and refuses anything outside the contract."""

from __future__ import annotations

import json
import re

from botocore.exceptions import ClientError
from pydantic import ValidationError

from ..dto.export import ExportManifest, ExportSnapshot
from .ports import InvalidExport

MAX_BYTES = 8 * 1024 * 1024
_KEY = re.compile(r"^[0-9a-f]{32,64}$")
_PERIOD = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def snapshot_key(coach_key: str, period: str) -> str:
    return f"exports/v1/{period}/{coach_key}.json"


def manifest_key(period: str) -> str:
    return f"exports/v1/{period}/_manifest.json"


class S3Exports:
    def __init__(self, s3, bucket: str) -> None:
        self._s3 = s3
        self._bucket = bucket

    def _read(self, key: str) -> dict | None:
        try:
            found = self._s3.get_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        if found["ContentLength"] > MAX_BYTES:
            raise InvalidExport("export is larger than the limit")
        try:
            return json.loads(found["Body"].read())
        except ValueError:
            raise InvalidExport("export is not JSON") from None

    def manifest(self, period: str) -> ExportManifest | None:
        if not _PERIOD.match(period):
            raise InvalidExport("bad period")
        raw = self._read(manifest_key(period))
        if raw is None:
            return None
        try:
            manifest = ExportManifest.model_validate(raw)
        except ValidationError as error:
            raise InvalidExport(_safe(error)) from None
        if manifest.period != period:
            raise InvalidExport("manifest is for another period")
        return manifest

    def load(self, coach_key: str, period: str) -> ExportSnapshot | None:
        # The key is built from these two values, so they are checked before they touch a path.
        if not _KEY.match(coach_key) or not _PERIOD.match(period):
            raise InvalidExport("bad coach key or period")
        raw = self._read(snapshot_key(coach_key, period))
        if raw is None:
            return None
        try:
            snapshot = ExportSnapshot.model_validate(raw)
        except ValidationError as error:
            raise InvalidExport(_safe(error)) from None
        # A file under one coach's key that describes another coach is refused, not trusted.
        if snapshot.coachKey != coach_key or snapshot.period != period:
            raise InvalidExport("export does not match its key")
        return snapshot


def _safe(error: ValidationError) -> str:
    """Field paths and error types only: never the rejected value, which could be personal data."""
    problems = sorted({f"{'.'.join(str(p) for p in item['loc'] if not isinstance(p, int))}:{item['type']}"
                       for item in error.errors()})
    return "contract violations: " + ", ".join(problems[:10])
