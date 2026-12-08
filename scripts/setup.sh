#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/scripts/environment.sh"
RUNTIME="$QWEN_PI_HOME"
"$ROOT/scripts/prerequisites.sh"
mkdir -p "$RUNTIME/models" "$RUNTIME/logs"
if [[ -x "$RUNTIME/venv/bin/python" ]]; then
    "$RUNTIME/venv/bin/python" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else "The existing qwen-pi environment is not Python 3.13; move it aside before retrying setup.")'
else
    uv venv --python 3.13 "$RUNTIME/venv"
fi
"$RUNTIME/venv/bin/python" "$ROOT/scripts/settings.py" init >/dev/null
exec "$RUNTIME/venv/bin/python" "$ROOT/scripts/setup-runtime.py"
