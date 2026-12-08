#!/bin/bash
# Exercise setup in temporary directories with fake package/browser installers.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$ROOT" <<'PY'
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(sys.argv[1])
with tempfile.TemporaryDirectory(prefix='qwen-pi setup ') as temporary:
    sandbox = pathlib.Path(temporary)
    source = sandbox / 'app'
    runtime = sandbox / 'runtime'
    for name in (
        'scripts/environment.sh', 'scripts/settings.py', 'scripts/instances.py', 'config/pi-version.txt',
        'config/model-catalog.json', 'pi/setup.sh', 'pi/launch.sh', 'pi/models.json',
        'pi/settings.json', 'pi/local-context.ts', 'pi/compaction-core.mjs', 'pi/global-settings.ts',
    ):
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, target)
    for name in ('venv/bin', 'bin'):
        (runtime / name).mkdir(parents=True)
    (runtime / 'venv/bin/python').symlink_to(sys.executable)
    (runtime / 'bin/python3').symlink_to(sys.executable)
    node = shutil.which('node')
    if node is None:
        raise SystemExit('Node.js is required to run setup tests.')
    (runtime / 'bin/node').symlink_to(node)

    install_tools = source / 'scripts/install-tools.sh'
    install_tools.write_text('''#!/bin/sh
set -eu
mkdir -p "$QWEN_PI_HOME/pi/bin"
for tool in fd rg; do
  printf '#!/bin/sh\\nexit 0\\n' > "$QWEN_PI_HOME/pi/bin/$tool"
  chmod +x "$QWEN_PI_HOME/pi/bin/$tool"
done
''')
    install_tools.chmod(0o755)
    browser_setup = source / 'browser/setup.py'
    browser_setup.parent.mkdir()
    browser_setup.write_text('print("fake browser configured")\n')

    # No network or global npm writes: the fake installer records its target and
    # installs a Pi stub that exposes argv, cwd and the isolated config directory.
    npm = runtime / 'bin/npm'
    npm.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
runtime = pathlib.Path(os.environ['QWEN_PI_HOME'])
prefix = pathlib.Path(sys.argv[sys.argv.index('--prefix') + 1])
assert prefix == runtime / 'tools/pi', prefix
marker = runtime / 'npm-invocations.json'
count = json.loads(marker.read_text()) if marker.exists() else 0
marker.write_text(json.dumps(count + 1))
binary = prefix / 'bin/pi'
binary.parent.mkdir(parents=True, exist_ok=True)
binary.write_text("#!/usr/bin/env python3\\nimport json,os,sys\\nif sys.argv[1:] == ['--version']: print(os.environ['QWEN_PI_TEST_VERSION'])\\nelse: print(json.dumps({'args':sys.argv[1:], 'cwd':os.getcwd(), 'config':os.environ.get('PI_CODING_AGENT_DIR')}))\\n")
binary.chmod(0o755)
''')
    npm.chmod(0o755)
    env = {**os.environ, 'QWEN_PI_HOME': str(runtime), 'QWEN_PI_CONFIG_HOME': str(sandbox / 'config'), 'QWEN_PI_TEST_VERSION': (root / 'config/pi-version.txt').read_text().strip(), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}
    for key in ('PI_INSTALL_PREFIX', 'PI_BIN', 'HARNESS_RUNTIME_DIR', 'QWEN4_HARNESS_HOME', 'OMLX_BASE_URL'):
        env.pop(key, None)

    def run(script, *args):
        return subprocess.run([str(source / script), *args], env=env, cwd=sandbox,
                              text=True, capture_output=True, check=True).stdout

    run('pi/setup.sh')
    (runtime / 'instance-manifest.json').write_text(json.dumps({'instances': [{'alias':'local-qwen4'}]}))
    settings_path = runtime / 'pi/settings.json'
    settings = json.loads(settings_path.read_text())
    settings['defaultThinkingLevel'] = 'xhigh'
    settings['extensions'].append('./extensions/user.ts')
    settings['userPreference'] = 'keep'
    settings['compaction']['enabled'] = False
    settings_path.write_text(json.dumps(settings))
    models_path = runtime / 'pi/models.json'
    models = json.loads(models_path.read_text())
    models['providers']['user-provider'] = {'models': []}
    models_path.write_text(json.dumps(models))
    run('pi/setup.sh')
    settings = json.loads(settings_path.read_text())
    assert settings['defaultThinkingLevel'] == 'xhigh'
    assert settings['userPreference'] == 'keep'
    assert './extensions/user.ts' in settings['extensions']
    assert settings['extensions'].count('./extensions/local-context.ts') == 1
    assert settings['compaction']['enabled'] is True
    assert json.loads(models_path.read_text())['providers']['user-provider'] == {'models': []}
    assert json.loads((runtime / 'npm-invocations.json').read_text()) == 1
    assert settings_path.stat().st_mode & 0o777 == 0o600

    launch = json.loads(run('pi/launch.sh', '--print', 'hello'))
    assert launch['args'] == ['--provider', 'omlx', '--model', 'local-qwen4', '--print', 'hello']
    assert pathlib.Path(launch['cwd']).resolve() == sandbox.resolve()
    assert pathlib.Path(launch['config']) == runtime / 'pi'
    mcp = json.loads(run('pi/launch.sh', 'mcp', 'list', '--json'))
    assert mcp['args'] == ['mcp', 'list', '--json']
    print('PASS: isolated install, paths with spaces, idempotent setup, preserved preferences, minimal PATH and MCP passthrough')
PY
