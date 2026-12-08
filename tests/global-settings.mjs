// Exercise the real TypeScript extension through Pi's installed extension loader.
// Settings and skills are isolated; no model request or service change is made.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { after, test } from 'node:test';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME || path.join(os.homedir(), '.local/share/qwen-pi');
const python = path.join(runtime, 'venv/bin/python');
let packageRoot = path.dirname(await realpath(process.env.PI_BIN || path.join(runtime, 'tools/pi/bin/pi')));
while ((await readFile(path.join(packageRoot, 'package.json'), 'utf8').then(JSON.parse).catch(() => null))?.name !== '@earendil-works/pi-coding-agent') {
  const parent = path.dirname(packageRoot);
  assert.notEqual(parent, packageRoot, 'Cannot locate installed Pi');
  packageRoot = parent;
}
const { loadExtensions } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/extensions/loader.js')));
const { SessionManager } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/session-manager.js')));
const { AgentSession } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/agent-session.js')));
const temporary = await mkdtemp(path.join(os.tmpdir(), 'qwen settings ü '));
const oldEnvironment = Object.fromEntries(['QWEN_PI_APP_DIR', 'QWEN_PI_CONFIG_HOME'].map((key) => [key, process.env[key]]));
process.env.QWEN_PI_APP_DIR = root;
process.env.QWEN_PI_CONFIG_HOME = temporary;
after(async () => {
  for (const [key, value] of Object.entries(oldEnvironment)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
  await rm(temporary, { recursive: true, force: true });
});
function settings(changes) {
  return JSON.parse(execFileSync(python, [path.join(root, 'scripts/settings.py'), 'set-many', JSON.stringify(changes)], {
    env: process.env, encoding: 'utf8',
  }));
}
settings({ lightpanda: true, system_prompt: '', 'skills.codex': false, 'skills.claude': false });
const loaded = await loadExtensions([path.join(root, 'pi/global-settings.ts')], root);
assert.deepEqual(loaded.errors, []);
assert.equal(loaded.extensions.length, 1);
const extension = loaded.extensions[0];
const hook = (name) => {
  const handlers = extension.handlers.get(name);
  assert.equal(handlers?.length, 1, `Expected one ${name} handler`);
  return handlers[0];
};
function context(overrides = {}) {
  const notices = [];
  return {
    hasUI: true, mode: 'tui', isIdle: () => true, abort() { this.aborted = true; },
    model: { provider: 'omlx', id: 'local-qwen4' },
    ui: { notify: (text, level) => notices.push({ text, level }), select: async () => undefined },
    notices, ...overrides,
  };
}

test('rename persists in the session picker without changing chat history', async () => {
  const storage = path.join(temporary, 'rename-sessions');
  const manager = SessionManager.create(temporary, storage);
  manager.appendMessage({ role: 'user', content: 'Preserve this conversation.', timestamp: Date.now() });
  const before = manager.buildSessionContext();
  const events = [];
  const nativeSession = { sessionManager: manager, _emit: (event) => events.push(event),
    _extensionRunner: { emit: async () => {} } };
  loaded.runtime.setSessionName = (name) => AgentSession.prototype.setSessionName.call(nativeSession, name);
  loaded.runtime.getSessionName = () => manager.getSessionName();
  const command = extension.commands.get('rename');
  const ctx = context();
  await command.handler('  Project café  ', ctx);
  assert.equal(manager.getSessionName(), 'Project café');
  assert.deepEqual(events.at(-1), { type: 'session_info_changed', name: 'Project café' });
  assert.deepEqual(manager.buildSessionContext(), before);
  assert.equal(SessionManager.open(manager.getSessionFile(), storage).getSessionName(), 'Project café');
  assert.equal((await SessionManager.list(temporary, storage))[0].name, 'Project café');
  ctx.ui.input = async (_title, current) => { assert.equal(current, 'Project café'); return 'Updated title'; };
  await command.handler('', ctx);
  assert.equal(manager.getSessionName(), 'Updated title');
  for (const input of [undefined, '   ']) {
    ctx.ui.input = async () => input;
    await command.handler('', ctx);
    assert.equal(manager.getSessionName(), 'Updated title');
  }
  await command.handler('', context({ hasUI: false }));
  assert.equal(manager.getSessionName(), 'Updated title');
});

test('editor routes settings with the configured submit key and preserves other input', async () => {
  let text = '', currentFactory, installations = 0;
  const received = [];
  const previous = () => ({
    getText: () => text,
    setText: (value) => { text = value; },
    handleInput: (data) => received.push({ data, text }),
  });
  currentFactory = previous;
  const ctx = context({ ui: {
    getEditorComponent: () => currentFactory,
    setEditorComponent: (factory) => { currentFactory = factory; installations += 1; },
    onTerminalInput: () => assert.fail('Routing must stay scoped to editor focus'),
  } });
  await hook('session_start')({}, ctx);
  const wrappedFactory = currentFactory;
  await hook('session_start')({}, ctx);
  assert.equal(installations, 1);
  assert.equal(currentFactory, wrappedFactory);
  for (const submit of ['\r', 'custom-submit']) {
    const editor = currentFactory(null, null, { matches: (data, action) => action === 'tui.input.submit' && data === submit });
    for (const [before, data, expected] of [
      ['/settings', submit, '/qwen-settings'],
      [' /settings  ', submit, '/qwen-settings'],
      ['/pi-settings', submit, '/settings'],
      ['/settings', '\n', '/settings'],
      ['/settings argument', submit, '/settings argument'],
      ['/model', submit, '/model'],
      ['ordinary message', submit, 'ordinary message'],
    ]) {
      text = before;
      editor.handleInput(data);
      assert.deepEqual(received.at(-1), { data, text: expected });
    }
  }
});

test('the settings menu exposes every requested control and the two-model catalog', async () => {
  const menus = [];
  const ctx = context();
  ctx.ui.select = async (title, options) => {
    menus.push({ title, options });
    return menus.length === 1 ? options[0] : undefined;
  };
  await extension.commands.get('qwen-settings').handler('', ctx);
  assert.equal(ctx.notices.length, 0);
  const initial = menus[0].options.join('\n');
  for (const field of ['Model:', 'Separate model instances:', 'Unload after idle:', 'Lightpanda:',
    'System prompt additions:', 'Codex skills:', 'Claude skills:', 'Additional skill directories:']) {
    assert.ok(initial.includes(field), `Missing ${field}`);
  }
  assert.ok(menus[0].title.includes(path.join(temporary, 'settings.toml')));
  assert.equal(menus[1].options.length, 2);
  assert.ok(menus[1].title.includes('downloads missing weights'));
});

test('system prompt additions preserve the existing prompt and do not accumulate', async () => {
  settings({ lightpanda: true, system_prompt: 'Keep the fixture instruction: café π.' });
  const ctx = context();
  const event = { systemPrompt: 'Default Pi prompt and discovered skill metadata.' };
  const first = await hook('before_agent_start')(event, ctx);
  const second = await hook('before_agent_start')(event, ctx);
  assert.equal(first.systemPrompt, `${event.systemPrompt}\n\nKeep the fixture instruction: café π.`);
  assert.deepEqual(second, first);
  assert.equal(ctx.aborted, undefined);
});

test('resource discovery returns paths without injecting skill instruction bodies', async () => {
  const skillDirectory = path.join(temporary, 'skills', 'fixture-skill');
  await mkdir(skillDirectory, { recursive: true });
  const skill = path.join(skillDirectory, 'SKILL.md');
  const body = 'PRIVATE_BODY_LOADED_ONLY_ON_REQUEST_819721';
  await writeFile(skill, `---\nname: fixture-skill\ndescription: Use for the isolated fixture only.\n---\n${body}\n`);
  settings({ 'skills.codex': false, 'skills.claude': false, 'skills.additional_dirs': [path.dirname(skillDirectory)] });
  const result = await hook('resources_discover')({}, context());
  assert.deepEqual(result.skillPaths, [await realpath(skill)]);
  assert.equal(JSON.stringify(result).includes(body), false);
  assert.deepEqual(Object.keys(result), ['skillPaths']);
});

test('global browser disable blocks existing tools and removes them before the next turn', async () => {
  settings({ lightpanda: false, system_prompt: '' });
  const blocked = await hook('tool_call')({ toolName: 'mcp__lightpanda__goto' }, context());
  assert.equal(blocked.block, true);
  assert.match(blocked.reason, /disabled/);
  assert.equal(await hook('tool_call')({ toolName: 'read' }, context()), undefined);
  let active = ['read', 'bash', 'mcp__lightpanda__goto', 'mcp__lightpanda__search'];
  loaded.runtime.getActiveTools = () => active;
  loaded.runtime.setActiveTools = (tools) => { active = tools; };
  await hook('before_agent_start')({ systemPrompt: 'base' }, context());
  assert.deepEqual(active, ['read', 'bash']);
});

test('a removed model slot switches to the primary model', async () => {
  settings({ lightpanda: true, instances: 1 });
  const primary = { provider: 'omlx', id: 'local-qwen4' };
  let selected;
  loaded.runtime.setModel = async (model) => { selected = model; return true; };
  const ctx = context({ model: { provider: 'omlx', id: 'local-qwen4-2' }, modelRegistry: {
    find: (provider, id) => { assert.equal(provider, 'omlx'); assert.equal(id, 'local-qwen4'); return primary; },
  } });
  await hook('before_agent_start')({ systemPrompt: 'base' }, ctx);
  assert.equal(selected, primary);
  assert.equal(ctx.aborted, undefined);
});

test('invalid global settings block browser calls and abort model requests, while other tools pass through', async () => {
  await writeFile(path.join(temporary, 'settings.toml'), 'invalid = [\n');
  try {
    assert.equal(await hook('tool_call')({ toolName: 'bash' }, context()), undefined);
    const blocked = await hook('tool_call')({ toolName: 'mcp__lightpanda__search' }, context());
    assert.equal(blocked.block, true);
    const ctx = context();
    await assert.rejects(hook('before_agent_start')({ systemPrompt: 'base' }, ctx), /Settings error/);
    assert.equal(ctx.aborted, true);
  } finally {
    await rm(path.join(temporary, 'settings.toml'));
  }
});
