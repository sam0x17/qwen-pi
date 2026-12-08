#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT/scripts/environment.sh"
RUNTIME="$QWEN_PI_HOME"

if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    echo 'qwen-pi requires an Apple Silicon Mac running native ARM64 tools.' >&2
    exit 1
fi
macos_version="$(sw_vers -productVersion)"
if (( ${macos_version%%.*} < 15 )); then
    echo 'qwen-pi requires macOS 15 or newer for the pinned oMLX release.' >&2
    exit 1
fi
memory_bytes="$(sysctl -n hw.memsize)"
if (( memory_bytes < 96 * 1024 * 1024 * 1024 )); then
    echo 'This model profile requires at least 96 GiB unified memory; its full 1M context was validated on a 128 GiB Mac.' >&2
    exit 1
fi
if (( memory_bytes < 128 * 1024 * 1024 * 1024 )); then
    echo 'This Mac has less than the validated 128 GiB. The memory guard may reject long prompts before the 1M context limit.' >&2
fi

disk_path="$RUNTIME"
while [[ ! -d "$disk_path" ]]; do disk_path="$(dirname "$disk_path")"; done
free_kib="$(df -Pk "$disk_path" | awk 'END {print $4}')"
existing_model_kib=0
if [[ -d "$RUNTIME/models" ]]; then
    existing_model_kib="$(du -sk "$RUNTIME/models" | awk '{print $1}')"
fi
required_kib=$((80 * 1024 * 1024 - existing_model_kib))
if (( required_kib < 10 * 1024 * 1024 )); then required_kib=$((10 * 1024 * 1024)); fi
if (( free_kib < required_kib )); then
    printf 'Insufficient disk space: need at least %s GiB free for the remaining model and dependencies; found %s GiB.\n' \
        "$(((required_kib + 1024 * 1024 - 1) / 1024 / 1024))" "$((free_kib / 1024 / 1024))" >&2
    exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
    echo 'Installing Homebrew. Its installer may request your macOS password.'
    installer="$(mktemp -t qwen-pi-homebrew.XXXXXX)"
    trap 'rm -f "$installer"' EXIT
    curl --fail --location --retry 3 --output "$installer" https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh
    /bin/bash "$installer"
    rm -f "$installer"
    trap - EXIT
fi
if ! command -v brew >/dev/null 2>&1; then
    echo 'Homebrew installation did not provide /opt/homebrew/bin/brew. Complete its installation and rerun qwen-pi setup.' >&2
    exit 1
fi
brew_prefix="$(brew --prefix)"
missing=()
[[ -x "$brew_prefix/bin/uv" ]] || missing+=(uv)
[[ -x "$brew_prefix/opt/node@24/bin/node" && -x "$brew_prefix/opt/node@24/bin/npm" ]] || missing+=(node@24)
[[ -x "$brew_prefix/bin/fd" ]] || missing+=(fd)
[[ -x "$brew_prefix/bin/rg" ]] || missing+=(ripgrep)
if (( ${#missing[@]} )); then
    HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ASK=1 brew install "${missing[@]}"
fi

mkdir -p "$RUNTIME/bin"
for executable in node npm npx; do
    ln -sfn "$brew_prefix/opt/node@24/bin/$executable" "$RUNTIME/bin/$executable"
done
ln -sfn "$brew_prefix/bin/uv" "$RUNTIME/bin/uv"
"$RUNTIME/bin/node" --version
"$RUNTIME/bin/uv" --version
