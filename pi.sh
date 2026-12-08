#!/bin/bash
set -euo pipefail
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
    SOURCE_DIR="$(cd "$(dirname "$SOURCE")" && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ "$SOURCE" = /* ]] || SOURCE="$SOURCE_DIR/$SOURCE"
done
ROOT="$(cd "$(dirname "$SOURCE")" && pwd)"
. "$ROOT/scripts/environment.sh"
"$QWEN_PI_HOME/venv/bin/python" "$ROOT/scripts/apply-settings.py" --quiet
"$ROOT/scripts/start-server.sh"
exec "$ROOT/pi/launch.sh" "$@"
