#!/usr/bin/env bash
# Builds the Lambda bundle: the dependencies as Linux/arm64 wheels, plus our source.
# No Docker: pip is told which platform to fetch wheels for, and refuses to compile anything.
# Every version is pinned in requirements-lambda.txt, so two builds ship the same code.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=infra/.build/lambda
STAMP=infra/.build/requirements.sha
PY=${PYTHON:-.venv/bin/python}
WANT=$(shasum infra/requirements-lambda.txt | cut -d' ' -f1)
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$WANT" ]; then
  rm -rf "$OUT" && mkdir -p "$OUT"
  "$PY" -m pip install --quiet --target "$OUT" --platform manylinux2014_aarch64 --implementation cp \
    --python-version 3.13 --only-binary=:all: --no-deps -r infra/requirements-lambda.txt
  find "$OUT" -name '__pycache__' -type d -prune -exec rm -rf {} +
  rm -rf "$OUT"/bin "$OUT"/*.dist-info/RECORD
  echo "$WANT" > "$STAMP"
fi
rm -rf "$OUT/bladebook_insights"
cp -R src/bladebook_insights "$OUT/bladebook_insights"
find "$OUT/bladebook_insights" -name '__pycache__' -type d -prune -exec rm -rf {} +
