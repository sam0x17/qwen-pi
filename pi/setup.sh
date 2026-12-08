#!/bin/sh
set -eu

pi_source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$pi_source_dir/../scripts/environment.sh"
"$pi_source_dir/../scripts/install-tools.sh"
harness_runtime=$QWEN_PI_HOME
pi_prefix=${PI_INSTALL_PREFIX:-"$harness_runtime/tools/pi"}
pi_context=${1:-1048576}
pi_version=$(cat "$pi_source_dir/../config/pi-version.txt")
pi_python="$harness_runtime/venv/bin/python"
if [ ! -x "$pi_python" ]; then
  printf '%s\n' 'The qwen-pi Python environment is missing. Run qwen-pi setup.' >&2
  exit 1
fi
if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  printf '%s\n' 'Node.js and npm are missing. Run qwen-pi setup.' >&2
  exit 1
fi
node -e 'if (Number(process.versions.node.split(".")[0]) < 24) { console.error("qwen-pi requires Node.js 24 or newer. Run qwen-pi setup."); process.exit(1); }'

if [ ! -x "$pi_prefix/bin/pi" ] || [ "$("$pi_prefix/bin/pi" --version)" != "$pi_version" ]; then
  npm install --global --prefix "$pi_prefix" --ignore-scripts --no-fund --no-audit "@earendil-works/pi-coding-agent@$pi_version"
fi

"$pi_python" - "$pi_source_dir" "$harness_runtime/pi" "$pi_context" <<'PY'
import copy, json, os, pathlib, shutil, sys

source, target = map(pathlib.Path, sys.argv[1:3])
sys.path.insert(0, str(source.parent / 'scripts'))
from settings import read_settings, model_for
shared = read_settings()
selected = model_for(shared)
context = int(sys.argv[3])
if not 131072 <= context <= 1048576:
    raise SystemExit('Context must be between 131072 and the native 1048576 tokens')
target.mkdir(parents=True, exist_ok=True, mode=0o700)
target.chmod(0o700)
(target / 'extensions').mkdir(exist_ok=True)
for name in ('models.json', 'settings.json'):
    data = json.loads((source / name).read_text())
    path = target / name
    existing = json.loads(path.read_text()) if path.exists() else {}
    if name == 'models.json':
        base_model = data['providers']['omlx']['models'][0]
        models = []
        for slot in range(1, shared['instances'] + 1):
            entry = copy.deepcopy(base_model)
            entry['id'] = 'local-qwen4' if slot == 1 else f'local-qwen4-{slot}'
            entry['name'] = selected['name'] + (f' (instance {slot})' if shared['instances'] > 1 else '')
            entry['contextWindow'] = context
            models.append(entry)
        data['providers']['omlx']['models'] = models
        data['providers']['omlx']['baseUrl'] = os.environ.get('OMLX_BASE_URL', 'http://127.0.0.1:8000/v1')
        # The local provider is managed here; keep any other user providers.
        data = {**existing, **data, 'providers': {**existing.get('providers', {}), **data['providers']}}
    else:
        defaults = data
        data = {**defaults, **existing}
        for key in ('defaultProvider', 'defaultModel', 'enabledModels'):
            data[key] = defaults[key]
        data['enabledModels'] = ['omlx/local-qwen4' if slot == 1 else f'omlx/local-qwen4-{slot}'
                                 for slot in range(1, shared['instances'] + 1)]
        for key in ('compaction', 'branchSummary', 'retry'):
            data[key] = {**existing.get(key, {}), **defaults[key]}
        for key in ('defaultTools', 'extensions'):
            data[key] = list(dict.fromkeys(defaults[key] + existing.get(key, [])))
        data['extensions'] = [value for value in data['extensions'] if value != './extensions/global-settings.ts'] + ['./extensions/global-settings.ts']
    rendered = json.dumps(data, indent=2) + '\n'
    if path.exists() and path.read_text() != rendered:
        shutil.copy2(path, path.with_suffix('.json.previous'))
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(rendered)
    tmp.chmod(0o600)
    tmp.replace(path)
for name in ('local-context.ts', 'compaction-core.mjs', 'global-settings.ts'):
    shutil.copy2(source / name, target / 'extensions' / name)
print(f'Pi configured in {target}; context {context:,}; automatic compaction above {context - 65536:,} tokens')
PY
"$pi_python" "$pi_source_dir/../browser/setup.py"
