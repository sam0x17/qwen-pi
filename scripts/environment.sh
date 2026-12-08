#!/bin/sh
# Shared paths for installed scripts and development checkouts.
QWEN_PI_HOME=${QWEN_PI_HOME:-${QWEN4_HARNESS_HOME:-${HARNESS_RUNTIME_DIR:-"$HOME/.local/share/qwen-pi"}}}
QWEN4_HARNESS_HOME=$QWEN_PI_HOME
QWEN_PI_SERVICE_LABEL=dev.qwen-pi.omlx
export QWEN_PI_HOME QWEN4_HARNESS_HOME QWEN_PI_SERVICE_LABEL
export PATH="$QWEN_PI_HOME/pi/bin:$QWEN_PI_HOME/bin:$QWEN_PI_HOME/tools/pi/bin:/opt/homebrew/opt/node@24/bin:/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"
