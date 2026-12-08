#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/scripts/environment.sh"
RUNTIME="$QWEN_PI_HOME"
if ! command -v brew >/dev/null 2>&1; then
    echo 'Homebrew is required to install fd and ripgrep. Run qwen-pi setup.' >&2
    exit 1
fi
BREW_PREFIX="$(brew --prefix)"
missing=()
[[ -x "$BREW_PREFIX/bin/fd" ]] || missing+=(fd)
[[ -x "$BREW_PREFIX/bin/rg" ]] || missing+=(ripgrep)
if (( ${#missing[@]} )); then
    HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ASK=1 brew install "${missing[@]}"
fi

# Pi resolves structured tools here, and prepends this directory to shell PATH.
# Existing sessions also see these links on their next tool invocation.
mkdir -p "$RUNTIME/pi/bin"
for tool in fd rg; do
    "$BREW_PREFIX/bin/$tool" --version
    ln -sfn "$BREW_PREFIX/bin/$tool" "$RUNTIME/pi/bin/$tool"
done
