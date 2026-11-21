#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON_BIN="${PYTHON_BIN:-python3.13}"
"$PYTHON_BIN" -c 'import sys; assert (3,12) <= sys.version_info < (3,14), "tau2 requires Python 3.12 or 3.13"'
"$PYTHON_BIN" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
