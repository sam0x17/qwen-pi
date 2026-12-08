#!/bin/sh
set -eu
# This wrapper is also invoked through runtime/pi/bin/lightpanda, so it must
# not resolve application files relative to the symlink used to launch it.
harness_runtime=${QWEN_PI_HOME:-${QWEN4_HARNESS_HOME:-${HARNESS_RUNTIME_DIR:-"$HOME/.local/share/qwen-pi"}}}
browser_binary="$harness_runtime/bin/lightpanda"
if [ ! -x "$browser_binary" ]; then
  printf '%s\n' 'Lightpanda is not installed. Run qwen-pi setup.' >&2
  exit 1
fi
export LIGHTPANDA_DISABLE_TELEMETRY=true
export LIGHTPANDA_DISABLE_CORE_DUMP=1
# Use the public Keenable endpoint consistently, without consuming unrelated
# search-provider credentials inherited from the user's shell or applications.
unset BRAVE_API_KEY TAVILY_API_KEY EXA_API_KEY PARALLEL_API_KEY KEENABLE_API_KEY
exec "$browser_binary" "$@"
