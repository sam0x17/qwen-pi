#!/usr/bin/env node
// Real local-model validation of the production launcher and default tools.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, readFile, realpath, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const reportPath = path.resolve(process.argv[2] || '/private/tmp/qwen4-live-tools.json');
const temporary = await realpath(await mkdtemp(path.join(os.tmpdir(), 'qwen4-live-tools-')));
const cwd = path.join(temporary, 'project café');
await mkdir(path.join(cwd, 'src folder'), { recursive: true });
const source = 'src folder/café notes.txt';
const target = 'output folder/result.txt';
const original = 'Tool validation fixture\nSTATUS = before\nNEEDLE_417\n';
await writeFile(path.join(cwd, source), original);
const minimalPath = '/usr/bin:/bin:/usr/sbin:/sbin';
const shellCommand = `set -eu
fd --version
rg --version
fd --glob '*.txt' .
rg --fixed-strings 'STATUS = after' 'output folder/result.txt'
printf 'TOOLS_SHELL_OK\\n'`;
const prompt = `Validate this coding harness using its native tools. Work only in the current temporary project. Complete these steps in order, using the named tool for each step:
1. ls: list the current directory.
2. find: find files with pattern *.txt.
3. grep: search for the literal text NEEDLE_417 in the current directory.
4. read: read ${source}.
5. write: create ${target} containing exactly the same text as the source file, including its final newline character.
6. edit: replace only STATUS = before with STATUS = after in ${target}. Use the edit tool's edits array.
7. bash: run the following shell command to verify both search programs and the edited file:
${shellCommand}
Do not replace a named native tool with a shell command. Do not modify the source file or create any other files. After all seven tool types succeed, report TOOLS_READY. No further work is needed.`;
const report = { startedAt: new Date().toISOString(), status: 'running', launcher: 'pi.sh',
  productionConfiguration: true, defaultToolsUsed: true, inheritedPath: minimalPath,
  fixtureUsesSpacesAndUnicode: true, tools: [] };
const started = performance.now();
let stdout = '', stderr = '', buffer = '', timedOut = false;
const events = [];
const contentText = (content) => (content || []).filter((part) => part.type === 'text').map((part) => part.text).join('\n');

try {
  console.log('Running the installed harness with a minimal inherited PATH and its default tools.');
  const child = spawn(path.join(root, 'pi.sh'), ['--no-session', '--no-context-files', '--no-mcp',
    '--no-approve', '--mode', 'json', '-p', prompt],
  { cwd, env: { ...process.env, PATH: minimalPath }, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.on('data', (part) => {
    stdout += part; buffer += part;
    let end;
    while ((end = buffer.indexOf('\n')) !== -1) {
      const line = buffer.slice(0, end); buffer = buffer.slice(end + 1);
      let event;
      try { event = JSON.parse(line); } catch { continue; }
      events.push(event);
      if (event.type === 'tool_execution_end') {
        report.tools.push({ name: event.toolName, isError: event.isError === true,
          seconds: Number(((performance.now() - started) / 1000).toFixed(2)) });
        console.log(`${event.toolName}: ${event.isError ? 'failed' : 'completed'}`);
      }
    }
  });
  child.stderr.on('data', (part) => { stderr += part; });
  let killTimer;
  const timer = setTimeout(() => { timedOut = true; child.kill('SIGTERM');
    killTimer = setTimeout(() => child.kill('SIGKILL'), 5000); }, 600000);
  report.exitCode = await new Promise((resolve, reject) => {
    child.once('error', reject); child.once('close', resolve);
  }).finally(() => { clearTimeout(timer); clearTimeout(killTimer); });
  assert.equal(timedOut, false, 'Tool validation timed out');
  assert.equal(report.exitCode, 0, 'Pi exited unsuccessfully; inspect the diagnostic log');
  const completed = events.filter((event) => event.type === 'tool_execution_end');
  for (const name of ['ls', 'find', 'grep', 'read', 'write', 'edit', 'bash']) {
    assert.ok(completed.some((event) => event.toolName === name), `Missing native ${name} call`);
  }
  assert.ok(completed.every((event) => !event.isError && !event.result?.isError), 'A tool returned an error');
  const resultOf = (name) => completed.filter((event) => event.toolName === name).map((event) => contentText(event.result?.content)).join('\n');
  assert.ok(resultOf('ls').includes('src folder/'));
  assert.ok(resultOf('find').includes(source));
  assert.ok(resultOf('grep').includes('NEEDLE_417') && resultOf('grep').includes(source));
  assert.ok(resultOf('read').includes(original.trim()));
  assert.equal(await readFile(path.join(cwd, source), 'utf8'), original, 'Source file was modified');
  assert.equal(await readFile(path.join(cwd, target), 'utf8'), original.replace('STATUS = before', 'STATUS = after'));
  const assistants = events.filter((event) => event.type === 'message_end' && event.message?.role === 'assistant').map((event) => event.message);
  assert.ok(assistants.length && assistants.every((message) => !['error', 'aborted', 'length'].includes(message.stopReason)), 'Incomplete model response');
  const calls = assistants.flatMap((message) => message.content).filter((part) => part.type === 'toolCall' && part.name === 'bash');
  const commands = calls.map((call) => call.arguments.command).join('\n');
  for (const tool of ['fd', 'rg']) assert.match(commands, new RegExp(`(?:^|[;\\n]|&&)\\s*${tool}\\s`, 'm'));
  const shellOutput = resultOf('bash');
  assert.ok(shellOutput.includes(source) && shellOutput.includes('STATUS = after') && shellOutput.includes('TOOLS_SHELL_OK'));
  report.shell = { fdVersion: shellOutput.match(/^fd [^\r\n]+/m)?.[0],
    rgVersion: shellOutput.match(/^ripgrep [^\r\n]+/m)?.[0], foundSource: true, matchedEditedContent: true };
  assert.ok(report.shell.fdVersion && report.shell.rgVersion, 'Search-program version output is missing');
  report.model = assistants.at(-1).model; report.provider = assistants.at(-1).provider;
  report.usage = assistants.map((message) => message.usage);
  report.checks = { allSevenNativeTools: true, noToolErrors: true, exactFileTransformation: true,
    sourcePreserved: true, fdAndRgExecutedThroughBash: true, minimalInheritedPath: true };
  report.status = 'passed';
} catch (error) {
  report.status = 'failed';
  report.error = String(error.message || error).replaceAll(temporary, '<fixture>').replaceAll(os.homedir(), '~');
  process.exitCode = 1;
} finally {
  report.seconds = Number(((performance.now() - started) / 1000).toFixed(2));
  report.finishedAt = new Date().toISOString();
  await writeFile(path.join(temporary, 'events.log'), stdout);
  await writeFile(path.join(temporary, 'stderr.log'), stderr);
  await mkdir(path.dirname(reportPath), { recursive: true });
  await writeFile(reportPath, JSON.stringify(report, null, 2) + '\n');
  console.log(`Live tool validation ${report.status}. Report: ${reportPath}. Diagnostics: ${temporary}`);
  if (report.error) console.error(report.error);
}
