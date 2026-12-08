#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/scripts/environment.sh"
mode=start
case "${1:-}" in
    --reconfigure) mode=reconfigure ;;
    --check-idle) mode=check-idle ;;
    '') ;;
    *) echo "Usage: $0 [--reconfigure|--check-idle]" >&2; exit 2 ;;
esac
python="$QWEN_PI_HOME/venv/bin/python"
if [[ ! -x "$python" ]]; then
    if [[ "$mode" != check-idle ]]; then
        echo 'Qwen Pi is not set up. Run qwen-pi setup first.' >&2
        exit 1
    fi
    python=python3
fi
exec "$python" "$ROOT/scripts/service-control.py" "$mode"
