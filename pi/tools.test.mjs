// Exercise the installed Pi tools with real files/processes and no model calls.
import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { mkdtemp, mkdir, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const testRoot = await mkdtemp(path.join(os.tmpdir(), 'qwen4-tools-'));
const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME || process.env.HARNESS_RUNTIME_DIR || path.join(os.homedir(), '.local/share/qwen-pi');
after(() => rm(testRoot, { recursive: true, force: true }));
process.env.PI_CODING_AGENT_DIR = path.join(testRoot, 'agent');
process.env.PI_OFFLINE = '1';
// A normal terminal must work without the rg bundled into Codex's private PATH.
process.env.PATH = [path.join(runtime, 'bin'), path.join(runtime, 'pi/bin'), '/opt/homebrew/bin',
  '/usr/local/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin'].join(path.delimiter);

let packageRoot = path.dirname(await realpath(process.env.PI_BIN || path.join(process.env.PI_INSTALL_PREFIX || path.join(runtime, 'tools/pi'), 'bin/pi')));
for (;;) {
  const metadata = await readFile(path.join(packageRoot, 'package.json'), 'utf8').then(JSON.parse).catch(() => null);
  if (metadata?.name === '@earendil-works/pi-coding-agent') break;
  const parent = path.dirname(packageRoot);
  assert.notEqual(parent, packageRoot, 'Cannot locate the installed Pi package from PI_BIN');
  packageRoot = parent;
}
const { createAllTools } = await import(pathToFileURL(path.join(packageRoot, 'dist/core/tools/index.js')));
const text = (result) => result.content.filter((part) => part.type === 'text').map((part) => part.text).join('\n');

async function fixture() {
  const cwd = await mkdtemp(path.join(testRoot, 'project-'));
  const tools = createAllTools(cwd, { bash: { shellPath: '/bin/bash' } });
  return { cwd, call: (name, args, signal) => tools[name].execute(`check-${name}`, args, signal) };
}

test('write, read and edit preserve Unicode and paths with spaces', async () => {
  const { cwd, call } = await fixture();
  const filename = 'nested folder/café notes.txt';
  const original = 'first line\nπ and café NEEDLE_417\nlast line\n';
  await call('write', { path: filename, content: original });
  assert.equal(await readFile(path.join(cwd, filename), 'utf8'), original);
  assert.equal(text(await call('read', { path: filename })), original);
  const ranged = text(await call('read', { path: filename, offset: 2, limit: 1 }));
  assert.ok(ranged.includes('π and café NEEDLE_417'));
  assert.ok(!ranged.includes('first line') && !ranged.includes('last line'));
  await call('edit', { path: filename, edits: [{ oldText: 'NEEDLE_417', newText: 'EDITED_829' }] });
  assert.equal(await readFile(path.join(cwd, filename), 'utf8'), original.replace('NEEDLE_417', 'EDITED_829'));
});

test('failed edits and missing reads report errors without altering files', async () => {
  const { cwd, call } = await fixture();
  await call('write', { path: 'unchanged.txt', content: 'same\nsame\n' });
  for (const oldText of ['absent', 'same']) {
    await assert.rejects(call('edit', { path: 'unchanged.txt', edits: [{ oldText, newText: 'changed' }] }));
    assert.equal(await readFile(path.join(cwd, 'unchanged.txt'), 'utf8'), 'same\nsame\n');
  }
  await assert.rejects(call('read', { path: 'does-not-exist.txt' }), /ENOENT|not found/i);
});

test('read returns an image block for a PNG fixture', async () => {
  const { cwd, call } = await fixture();
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGNUaHjAwMDAxAAGABFqAYQnoQVCAAAAAElFTkSuQmCC', 'base64');
  await writeFile(path.join(cwd, 'pixel.png'), png);
  const result = await call('read', { path: 'pixel.png' });
  const image = result.content.find((part) => part.type === 'image');
  assert.ok(image, text(result));
  assert.equal(image.mimeType, 'image/png');
  assert.ok(Buffer.from(image.data, 'base64').length > 0);
});

test('find, grep and ls use real search binaries and respect ignored files', async () => {
  const { cwd, call } = await fixture();
  await mkdir(path.join(cwd, '.git'));
  await call('write', { path: 'nested folder/café notes.txt', content: 'NEEDLE_417\n' });
  await writeFile(path.join(cwd, '.gitignore'), 'ignored.txt\n');
  await writeFile(path.join(cwd, 'ignored.txt'), 'NEEDLE_417\n');
  const found = text(await call('find', { pattern: '*.txt' }));
  assert.ok(found.includes('nested folder/café notes.txt'), found);
  assert.ok(!found.includes('ignored.txt'), found);
  const matches = text(await call('grep', { pattern: 'NEEDLE_417', literal: true }));
  assert.ok(matches.includes('nested folder/café notes.txt:1: NEEDLE_417'), matches);
  assert.ok(!matches.includes('ignored.txt'), matches);
  assert.match(text(await call('find', { pattern: '*.nonexistent' })), /No files found/i);
  assert.match(text(await call('grep', { pattern: 'NO_SUCH_MARKER' })), /No matches/i);
  const listing = text(await call('ls', {}));
  assert.ok(listing.includes('nested folder/') && listing.includes('.gitignore'), listing);
});

test('bash can invoke fd and rg from a normal offline terminal environment', async () => {
  const { cwd, call } = await fixture();
  await call('write', { path: 'shell fixture.txt', content: 'SHELL_NEEDLE_417\n' });
  const result = await call('bash', { command: "pwd; command -v fd; fd --version; command -v rg; rg --version; fd --glob '*.txt' .; rg --fixed-strings SHELL_NEEDLE_417 'shell fixture.txt'" });
  assert.equal(result.isError, undefined, text(result));
  assert.equal(result.structuredContent.exit_code, 0);
  assert.ok(text(result).includes(await realpath(cwd)), text(result));
  assert.ok(text(result).includes('fd ') && text(result).includes('ripgrep '), text(result));
  assert.ok(text(result).includes('shell fixture.txt') && text(result).includes('SHELL_NEEDLE_417'), text(result));
  assert.ok(!text(result).includes('.codex/'), text(result));
});

test('bash returns nonzero exit status and terminates timed-out commands', { timeout: 5000 }, async () => {
  const { call } = await fixture();
  const failure = await call('bash', { command: "printf 'EXPECTED_FAILURE\\n' >&2; exit 7" });
  assert.equal(failure.isError, true);
  assert.equal(failure.structuredContent.exit_code, 7);
  assert.match(text(failure), /EXPECTED_FAILURE/);
  await assert.rejects(call('bash', { command: 'sleep 30', timeout: 0.1 }), /timed out after 0.1 seconds/);
});
