#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec "${EVAL_PYTHON:-.venv/bin/python}" -m dashboard.server "$@"
