// Verify progressive skill prompts and closed-session reopening using installed Pi.
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import test from 'node:test';

const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME || path.join(os.homedir(), '.local/share/qwen-pi');
const pi = process.env.PI_BIN || path.join(process.env.PI_INSTALL_PREFIX || path.join(runtime, 'tools/pi'), 'bin/pi');
let packageRoot = path.dirname(await realpath(pi));
while (JSON.parse(await readFile(path.join(packageRoot, 'package.json'), 'utf8').catch(() => '{}')).name !== '@earendil-works/pi-coding-agent') {
  const parent = path.dirname(packageRoot);
  assert.notEqual(parent, packageRoot, 'Cannot locate installed Pi');
  packageRoot = parent;
}
const { loadSkills, formatSkillsForPrompt } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/skills.js')));
const { SessionManager } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/session-manager.js')));

test('native Pi advertises skill metadata without instruction bodies', async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'qwen skill metadata '));
  try {
    const file = path.join(dir, 'SKILL.md');
    await writeFile(file, '---\nname: fix-slop-fixture\ndescription: Edit technical prose for clarity.\n---\nPRIVATE_BODY_READ_ONLY_WHEN_NEEDED\n');
    const loaded = loadSkills({ cwd: dir, agentDir: path.join(dir, 'agent'), skillPaths: [file], includeDefaults: false });
    assert.equal(loaded.skills.length, 1);
    const prompt = formatSkillsForPrompt(loaded.skills);
    assert.ok(prompt.includes('fix-slop-fixture') && prompt.includes('Edit technical prose'));
    assert.ok(prompt.includes(file));
    assert.ok(!prompt.includes('PRIVATE_BODY_READ_ONLY_WHEN_NEEDED'));
    assert.ok(!JSON.stringify(loaded.skills).includes('PRIVATE_BODY_READ_ONLY_WHEN_NEEDED'));
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test('a closed conversation resumes with history, model and thinking retained', async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'qwen saved conversation '));
  const cwd = path.join(dir, 'project');
  const storage = path.join(dir, 'sessions');
  await mkdir(cwd);
  try {
    const initial = SessionManager.create(cwd, storage);
    initial.appendModelChange('omlx', 'local-qwen4');
    initial.appendThinkingLevelChange('xhigh');
    initial.appendMessage({ role: 'user', content: 'Remember receipt RESUME_731.', timestamp: Date.now() });
    initial.appendMessage({ role: 'assistant', content: [{ type: 'text', text: 'Saved RESUME_731.' }],
      api: 'openai-completions', provider: 'omlx', model: 'local-qwen4', stopReason: 'stop', timestamp: Date.now(),
      usage: { input: 7, output: 4, cacheRead: 0, cacheWrite: 0, totalTokens: 11, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } });
    const savedFile = initial.getSessionFile();
    const before = await readFile(savedFile, 'utf8');
    // These are new manager instances, as when a closed Pi process is reopened.
    const selected = SessionManager.open(savedFile, storage);
    const recent = SessionManager.continueRecent(cwd, storage);
    assert.equal(recent.getSessionFile(), savedFile);
    assert.deepEqual(selected.buildSessionContext(), recent.buildSessionContext());
    const context = recent.buildSessionContext();
    assert.ok(JSON.stringify(context.messages).includes('RESUME_731'));
    assert.equal(context.thinkingLevel, 'xhigh');
    assert.deepEqual(context.model, { provider: 'omlx', modelId: 'local-qwen4' });
    assert.equal((await SessionManager.list(cwd, storage)).length, 1);
    assert.equal(await readFile(savedFile, 'utf8'), before, 'Selecting a saved conversation must not rewrite it');
  } finally { await rm(dir, { recursive: true, force: true }); }
});
