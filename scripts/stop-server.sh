#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/scripts/environment.sh"
python="$QWEN_PI_HOME/venv/bin/python"
[[ -x "$python" ]] || python=python3
exec "$python" "$ROOT/scripts/service-control.py" stop "$@"
