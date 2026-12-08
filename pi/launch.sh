#!/bin/sh
set -eu
pi_source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$pi_source_dir/../scripts/environment.sh"
harness_runtime=$QWEN_PI_HOME
pi_prefix=${PI_INSTALL_PREFIX:-"$harness_runtime/tools/pi"}
export PATH="$harness_runtime/pi/bin:$pi_prefix/bin:$PATH"
pi_binary=${PI_BIN:-"$pi_prefix/bin/pi"}
if [ ! -x "$pi_binary" ] || [ ! -f "$harness_runtime/pi/models.json" ]; then
  printf '%s\n' 'Pi is not set up. Run qwen-pi setup first.' >&2
  exit 1
fi
for tool in fd rg; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    printf 'Missing %s. Run qwen-pi setup first.\n' "$tool" >&2
    exit 1
  fi
done
export PI_CODING_AGENT_DIR="$harness_runtime/pi"
export PI_OFFLINE=1
QWEN_PI_APP_DIR=$(CDPATH= cd -- "$pi_source_dir/.." && pwd)
export QWEN_PI_APP_DIR
if [ "${1:-}" = mcp ]; then
  exec "$pi_binary" "$@"
fi
model_alias=$("$harness_runtime/venv/bin/python" "$QWEN_PI_APP_DIR/scripts/instances.py" choose --pid "$$")
exec "$pi_binary" --provider omlx --model "$model_alias" "$@"
