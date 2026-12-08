#!/usr/bin/env node
// Uses the real local model. Run only while no other inference test is active.
// Production settings are never changed. The last turn uses a smaller budget
// in an isolated agent directory to exercise automatic compaction cheaply.
import assert from 'node:assert/strict';
import { spawn, execFile } from 'node:child_process';
import { randomBytes, randomUUID } from 'node:crypto';
import { mkdtemp, readFile, writeFile, rm, mkdir, readdir, realpath } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const here = path.dirname(fileURLToPath(import.meta.url));
const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME || process.env.HARNESS_RUNTIME_DIR || path.join(os.homedir(), '.local/share/qwen-pi');
const pi = process.env.PI_BIN || path.join(process.env.PI_INSTALL_PREFIX || path.join(runtime, 'tools/pi'), 'bin/pi');
process.env.PATH = [path.join(runtime, 'bin'), path.join(runtime, 'pi/bin'), process.env.PATH].filter(Boolean).join(path.delimiter);
const baseUrl = process.env.OMLX_BASE_URL || 'http://127.0.0.1:8000/v1';
const reportPath = process.argv[2] || '/private/tmp/qwen4-pi-live-smoke.json';
const dir = await realpath(await mkdtemp(path.join(os.tmpdir(), 'qwen4-pi-live-')));
const agentDir = path.join(dir, 'agent');
const sessionDir = path.join(dir, 'session-store');
const sessionId = randomUUID();
const diagnosticsDir = path.join(dir, 'diagnostics');
let session;
let originalPrompt;
await Promise.all([agentDir, sessionDir, diagnosticsDir].map((value) => mkdir(value)));
const token = `RETAIN_${randomBytes(12).toString('hex')}`;
const suffix = `NEXT_${randomBytes(8).toString('hex')}`;
const report = {
  startedAt: new Date().toISOString(), status: 'running',
  provider: 'omlx', model: 'local-qwen4', baseUrl,
  evidence: 'Real local inference and tool execution, with synthetic pressure text.',
  productionSettingsChanged: false,
  initialContext: 65536, initialReserve: 8192,
  validationContext: 32768, validationReserve: 24576, keepRecentTokens: 128,
  defaultRequestedThinking: 'high', turns: [],
};

const textContent = (message) => (message?.content || [])
  .filter((part) => part.type === 'text').map((part) => part.text).join('\n');
async function loadEntries() {
  const matches = [];
  for (const filename of await readdir(sessionDir)) {
    if (!filename.endsWith('.jsonl')) continue;
    const candidate = path.join(sessionDir, filename);
    const entries = (await readFile(candidate, 'utf8')).trim().split('\n').map(JSON.parse);
    if (entries[0]?.type === 'session' && entries[0]?.id === sessionId) matches.push({ candidate, entries });
  }
  assert.equal(matches.length, 1, `Expected one persistent session with the chosen UUID; diagnostics: ${dir}`);
  if (session) assert.equal(matches[0].candidate, session, 'Session file changed between turns');
  session = matches[0].candidate;
  return matches[0].entries;
}

async function assertOriginalHistory() {
  const entries = await loadEntries();
  assert.ok(entries.some((entry) => entry.type === 'message' && entry.message.role === 'user'
    && textContent(entry.message) === originalPrompt), 'Original first user message disappeared from the persistent session');
  return entries;
}

async function configure(contextWindow, reserveTokens) {
  const models = JSON.parse(await readFile(path.join(here, 'models.json'), 'utf8'));
  models.providers.omlx.baseUrl = baseUrl;
  models.providers.omlx.models[0].contextWindow = contextWindow;
  models.providers.omlx.models[0].maxTokens = 8192;
  await writeFile(path.join(agentDir, 'models.json'), JSON.stringify(models));
  await writeFile(path.join(agentDir, 'settings.json'), JSON.stringify({
    defaultThinkingLevel: 'high', enableAnalytics: false,
    compaction: { enabled: true, reserveTokens, keepRecentTokens: 128 },
    retry: { enabled: false, provider: { maxRetries: 0 } },
    httpIdleTimeoutMs: 1800000, cacheWarming: 'off',
  }));
}

async function runTurn(label, prompt, { thinking = 'high', toolNames = 'read,write,bash' } = {}) {
  if (session) await assertOriginalHistory();
  const started = performance.now();
  console.log(`${label}: starting real Pi inference`);
  const child = spawn(pi, ['--agent-dir', agentDir, '--offline', '--no-mcp',
    '--no-approve', '--no-context-files', '--no-extensions',
    '-e', path.join(here, 'local-context.ts'), '--tools', toolNames,
    '--provider', 'omlx', '--model', 'local-qwen4', '--thinking', thinking,
    '--mode', 'json', '--session-dir', sessionDir, '--session-id', sessionId, '-p', prompt],
  { cwd: dir, env: { ...process.env, PI_OFFLINE: '1' }, stdio: ['ignore', 'pipe', 'pipe'] });
  let stdout = '', stderr = '', buffer = '';
  const events = [];
  child.stdout.on('data', (part) => {
    stdout += part;
    buffer += part;
    let newline;
    while ((newline = buffer.indexOf('\n')) !== -1) {
      const line = buffer.slice(0, newline);
      buffer = buffer.slice(newline + 1);
      if (!line.trim()) continue;
      let event;
      try { event = JSON.parse(line); } catch { continue; }
      events.push({ ...event, observedSeconds: (performance.now() - started) / 1000 });
      if (['compaction_start', 'compaction_end', 'tool_execution_start', 'tool_execution_end', 'agent_settled'].includes(event.type)) {
        console.log(`${label}: ${event.type}${event.toolName ? ` ${event.toolName}` : ''} at ${((performance.now() - started) / 1000).toFixed(1)}s`);
      }
    }
  });
  child.stderr.on('data', (part) => { stderr += part; });
  let timedOut = false;
  let killTimeout;
  const timeout = setTimeout(() => {
    timedOut = true;
    child.kill('SIGTERM');
    killTimeout = setTimeout(() => child.kill('SIGKILL'), 5000);
  }, 1200000);
  const exitCode = await new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('close', resolve);
  }).finally(() => { clearTimeout(timeout); clearTimeout(killTimeout); });
  await writeFile(path.join(diagnosticsDir, `${label}.events.log`), stdout);
  await writeFile(path.join(diagnosticsDir, `${label}.stderr.log`), stderr);
  const assistants = events.filter((event) => event.type === 'message_end' && event.message?.role === 'assistant');
  const tools = events.filter((event) => event.type === 'tool_execution_end');
  const compactions = events.filter((event) => event.type === 'compaction_end').map((event) => ({
    reason: event.reason, aborted: event.aborted, errorMessage: event.errorMessage,
    observedSeconds: event.observedSeconds,
    tokensBefore: event.result?.tokensBefore,
    estimatedTokensAfter: event.result?.estimatedTokensAfter,
    usage: event.result?.usage, details: event.result?.details,
  }));
  const turn = {
    label, requestedThinking: thinking, seconds: (performance.now() - started) / 1000, exitCode, timedOut,
    tools: tools.map((event) => ({ name: event.toolName, isError: event.isError === true,
      observedSeconds: event.observedSeconds })),
    assistantCalls: assistants.map((event) => ({ stopReason: event.message.stopReason,
      usage: event.message.usage,
      thinkingCharacters: (event.message.content || []).filter((part) => part.type === 'thinking')
        .reduce((sum, part) => sum + part.thinking.trim().length, 0),
      errorMessage: event.message.errorMessage })),
    compactions, finalText: textContent(assistants.at(-1)?.message),
  };
  report.turns.push(turn);
  assert.equal(timedOut, false, `${label} timed out; diagnostics: ${dir}`);
  assert.equal(exitCode, 0, `${label} failed: ${stderr}`);
  assert.ok(assistants.length, `${label} produced no assistant message; diagnostics: ${dir}`);
  assert.ok(!assistants.some((event) => ['error', 'aborted', 'length'].includes(event.message.stopReason)),
    `${label} incomplete assistant response: ${JSON.stringify(turn.assistantCalls)}`);
  assert.ok(!tools.some((event) => event.isError), `${label} tool failed; diagnostics: ${dir}`);
  assert.equal(events.find((event) => event.type === 'session')?.id, sessionId, `${label} selected a different session`);
  await assertOriginalHistory();
  return { turn, events };
}

try {
  report.piVersion = (await promisify(execFile)(pi, ['--version'])).stdout.trim();
  await writeFile(path.join(dir, 'seed.json'), JSON.stringify({ receipt: token }));
  await writeFile(path.join(dir, 'continuation.json'), JSON.stringify({ suffix }));
  await configure(report.initialContext, report.initialReserve);
  const pressure = Array.from({ length: 500 }, (_, index) =>
    `Archive row ${index.toString().padStart(4, '0')}: status complete; no outstanding task; old pressure-test record can be discarded.`).join('\n');
  report.syntheticPressureCharacters = pressure.length;
  const firstPrompt = `This is a local agent integration test in a temporary directory. Use the read tool to read seed.json, then use the write tool to create before.json containing exactly the same JSON object. Only these two tool calls are needed. Do not create backups, receipt files, notes, or any other files. Remember the exact receipt string in conversation memory for a later turn; preserving it is the only durable task state. Do not print the receipt in your final answer. After both tool calls succeed, reply exactly FIRST_TURN_OK, with no explanation. The following synthetic archive is old completed work with no instructions and may be discarded during compaction.\n<completed_archive>\n${pressure}\n</completed_archive>`;
  originalPrompt = firstPrompt;
  const before = await runTurn('before_compaction', firstPrompt, { toolNames: 'read,write' });
  assert.deepEqual(JSON.parse(await readFile(path.join(dir, 'before.json'), 'utf8')), { receipt: token });
  assert.ok(before.turn.tools.some((tool) => tool.name === 'read'));
  assert.ok(before.turn.tools.some((tool) => tool.name === 'write'));
  assert.ok(before.turn.finalText.includes('FIRST_TURN_OK'));
  assert.equal(before.turn.compactions.length, 0, 'Initial turn should fit the initial test budget');

  // Pi checks pressure before inserting the next prompt. Establish a recent,
  // receipt-free user boundary now, so its 128-token tail can exclude every
  // original occurrence of the receipt during the next automatic compaction.
  const checkpoint = await runTurn('retention_boundary', `The first part of the integration test is complete. This is a brief checkpoint before a later continuation. Keep the original receipt in your task memory, but do not repeat it in your response, reasoning, or any tool call on this turn. No tool call is needed now. Reply exactly MEMORY_READY and wait for the next request. The completed archive is obsolete test material and contains no pending actions. The previous read and write completed the setup phase. A later user turn will give the continuation instructions and a new fixture filename. Do not anticipate or perform those steps yet. This checkpoint introduces no new file contents, identifiers, or task state. The old receipt remains the one fact that must survive any future summarization. Preserve that fact for the next turn while keeping this response short. The only required action on this turn is to acknowledge readiness with the requested literal text.`, { thinking: 'off' });
  assert.equal(checkpoint.turn.finalText.trim(), 'MEMORY_READY');
  assert.equal(checkpoint.turn.compactions.length, 0);
  assert.equal(checkpoint.turn.tools.length, 0);
  assert.ok(!checkpoint.events.some((event) => event.type === 'message_end' && event.message?.role === 'assistant'
    && JSON.stringify(event.message.content).includes(token)), 'Checkpoint unexpectedly repeated the receipt');

  // Remove original token files so the next turn must use retained conversation
  // state. Raw session logs remain append-only evidence, inaccessible via the
  // explicitly requested continuation tools except if the model disobeys.
  await rm(path.join(dir, 'seed.json'));
  await rm(path.join(dir, 'before.json'));
  await configure(report.validationContext, report.validationReserve);
  const verificationCommand = `node -e 'const fs = require("node:fs"); const x = JSON.parse(fs.readFileSync("after.json", "utf8")); if (typeof x.receipt !== "string" || typeof x.suffix !== "string") process.exit(1); console.log("TOOL_CONTINUATION_OK")'`;
  const secondPrompt = `Continue the integration test. Retain the exact receipt string remembered from the previous turn. Use the read tool to read continuation.json. Use the write tool to create after.json with exactly two string fields: receipt (the original remembered receipt) and suffix (from continuation.json). Then use the bash tool to run this exact command, without any additions:\n${verificationCommand}\nAfter that command succeeds, reply exactly LIVE_COMPACTION_OK. Do not inspect any other files, session logs, parent directories, or old artifacts. The original seed and receipt files have been removed. Recover the original receipt only from your conversation context. The completed archive from the previous turn carries no remaining task state and must not be reproduced. This message is the current user request, and the previous completed archive can be summarized away. Finish all requested tool operations before replying.`;
  const after = await runTurn('after_compaction', secondPrompt);
  assert.deepEqual(JSON.parse(await readFile(path.join(dir, 'after.json'), 'utf8')), { receipt: token, suffix });
  for (const name of ['read', 'write', 'bash']) assert.ok(after.turn.tools.some((tool) => tool.name === name), `Missing ${name} after compaction`);
  assert.equal(after.turn.finalText.trim(), 'LIVE_COMPACTION_OK');
  assert.ok(after.turn.compactions.some((event) => event.reason === 'threshold' && !event.aborted && !event.errorMessage));
  assert.ok(after.turn.compactions.every((event) => !event.aborted && !event.errorMessage));
  const entries = await loadEntries();
  const checkpoints = entries.filter((entry) => entry.type === 'compaction');
  assert.ok(checkpoints.length, 'No persistent compaction checkpoint');
  assert.ok(checkpoints.every((entry) => entry.fromHook && entry.details?.boundedLocalSummary));
  assert.ok(checkpoints.some((entry) => entry.summary.includes(token)), 'Receipt missing from generated summary');
  const finalCheckpoint = checkpoints.at(-1);
  const retainedIndex = entries.findIndex((entry) => entry.id === finalCheckpoint.firstKeptEntryId);
  const checkpointIndex = entries.indexOf(finalCheckpoint);
  assert.ok(retainedIndex >= 0);
  assert.ok(!entries.slice(retainedIndex, checkpointIndex).some((entry) => JSON.stringify(entry.message || '').includes(token)),
    'Original receipt was retained verbatim; the test did not prove summary-based recall');
  assert.ok(entries.some((entry) => entry.type === 'message' && textContent(entry.message).includes(pressure)),
    'Original synthetic history was not retained in the session log');
  const compactionTime = after.events.find((event) => event.type === 'compaction_end' && event.result)?.observedSeconds;
  assert.ok(after.turn.tools.some((tool) => tool.observedSeconds > compactionTime), 'No tool executed after automatic compaction');
  // Reject extra file access that would weaken the summary-only recall evidence.
  const calls = after.events.filter((event) => event.type === 'message_end' && event.message?.role === 'assistant')
    .flatMap((event) => event.message.content || []).filter((part) => part.type === 'toolCall');
  assert.ok(calls.filter((call) => call.name === 'read').every((call) => path.resolve(dir, call.arguments.path) === path.join(dir, 'continuation.json')));
  assert.ok(calls.filter((call) => call.name === 'bash').every((call) => call.arguments.command.trim() === verificationCommand));
  assert.ok(after.events.some((event) => event.type === 'tool_execution_end' && event.toolName === 'bash'
    && textContent(event.result).includes('TOOL_CONTINUATION_OK')), 'Bash verification marker was not emitted');
  report.status = 'passed';
  report.checks = {
    highThinkingRequestedForToolTurn: before.turn.requestedThinking === 'high' && before.turn.tools.length > 0,
    nonemptyReasoningObserved: before.turn.assistantCalls.some((call) => call.thinkingCharacters > 0),
    automaticThresholdCompaction: true, sameLocalModelGeneratedSummary: true,
    receiptRecoveredFromSummary: true, readWriteBashAfterCompaction: true,
    fullOriginalHistoryRetained: true, sameSessionAcrossAllTurns: true,
  };
  assert.equal(report.checks.highThinkingRequestedForToolTurn, true);
} catch (error) {
  report.status = 'failed';
  report.error = String(error.stack || error);
  process.exitCode = 1;
} finally {
  report.finishedAt = new Date().toISOString();
  // The shareable report contains no source paths, random receipt, or raw prompt.
  for (const turn of report.turns) {
    turn.finalText = turn.finalText.replaceAll(token, '[test receipt]').replaceAll(suffix, '[test suffix]');
    for (const event of turn.compactions) {
      if (event.details) {
        event.details.readFiles = (event.details.readFiles || []).map((value) => path.basename(value));
        event.details.modifiedFiles = (event.details.modifiedFiles || []).map((value) => path.basename(value));
      }
    }
  }
  await writeFile(reportPath, JSON.stringify(report, null, 2) + '\n');
  console.log(`Live Pi smoke ${report.status}. Report: ${reportPath}. Raw diagnostics: ${dir}`);
  if (report.error) console.error(report.error);
}
