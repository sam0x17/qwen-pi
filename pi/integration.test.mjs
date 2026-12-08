// Runs the installed Pi against a local fake OpenAI endpoint. No model inference.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, writeFile, mkdir } from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const here = path.dirname(fileURLToPath(import.meta.url));
const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME || process.env.HARNESS_RUNTIME_DIR || path.join(os.homedir(), '.local/share/qwen-pi');
const pi = process.env.PI_BIN || path.join(process.env.PI_INSTALL_PREFIX || path.join(runtime, 'tools/pi'), 'bin/pi');
process.env.PATH = [path.join(runtime, 'bin'), path.join(runtime, 'pi/bin'), process.env.PATH].filter(Boolean).join(path.delimiter);

for (const scenario of ['threshold', 'http-memory', 'sse-memory', 'persistent-memory', 'giant-tool', 'double-giant-tool']) {
  test(`real Pi compacts and continues after ${scenario}`, { timeout: 30000 }, async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), 'qwen4-pi-test-'));
    const fixture = path.join(dir, 'fixture.txt');
    await writeFile(fixture, 'EVIDENCE_TOKEN\n' + 'test evidence '.repeat(300));
    const requests = [];
    let regular = 0;
    let summaries = 0;
    const isGiant = scenario.includes('giant-tool');
    const server = http.createServer(async (request, response) => {
      let data = '';
      for await (const chunk of request) data += chunk;
      const body = JSON.parse(data);
      requests.push(body);
      const isSummary = body.messages.some((m) => typeof m.content === 'string' && m.content.includes('You maintain a handoff summary'));
      if (isSummary) summaries += 1;
      else regular += 1;
      if (!isSummary && ((regular === 2 && scenario === 'http-memory') ||
          (regular >= 2 && scenario === 'persistent-memory') ||
          (isGiant && body.messages.some((m) => m.role === 'tool' && JSON.stringify(m.content).length > 20000)))) {
        response.writeHead(400, { 'content-type': 'application/json' });
        response.end(JSON.stringify({ error: { message: 'oMLX prefill memory guard rejected this prompt',
          type: 'invalid_request_error', omlx_code: 'prefill_memory_exceeded' } }));
        return;
      }
      response.writeHead(200, { 'content-type': 'text/event-stream' });
      const send = (value) => response.write(`data: ${JSON.stringify(value)}\n\n`);
      if (!isSummary && regular === 2 && scenario === 'sse-memory') {
        send({ error: { message: 'oMLX memory guard aborted this request mid-prefill',
          type: 'invalid_request_error', omlx_code: 'prefill_memory_aborted' } });
        response.end('data: [DONE]\n\n');
        return;
      }
      const base = { id: `test-${requests.length}`, object: 'chat.completion.chunk', created: 1, model: 'local-qwen4' };
      if (!isSummary && (regular === 1 || (scenario === 'double-giant-tool' && regular === 3))) {
        send({ ...base, choices: [{ index: 0, delta: { role: 'assistant', tool_calls: [{ index: 0,
          id: `read-fixture-${regular}`, type: 'function', function: { name: 'read', arguments: JSON.stringify({ path: fixture }) } }] }, finish_reason: null }] });
        send({ ...base, choices: [{ index: 0, delta: {}, finish_reason: 'tool_calls' }] });
      } else {
        send({ ...base, choices: [{ index: 0, delta: { role: 'assistant', content: isSummary
          ? 'Goal: finish the fixture test. Read fixture.txt; EVIDENCE_TOKEN was present. Next: report HARNESS_OK.' : 'HARNESS_OK' }, finish_reason: null }] });
        send({ ...base, choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
      }
      const promptTokens = !isSummary && regular === 1 && scenario === 'threshold' ? 29000 : 300;
      send({ ...base, choices: [], usage: { prompt_tokens: promptTokens, completion_tokens: 20, total_tokens: promptTokens + 20 } });
      response.end('data: [DONE]\n\n');
    });
    await new Promise((resolve, reject) => { server.on('error', reject); server.listen(0, '127.0.0.1', resolve); });
    try {
      const models = JSON.parse(await readFile(path.join(here, 'models.json'), 'utf8'));
      models.providers.omlx.baseUrl = `http://127.0.0.1:${server.address().port}/v1`;
      models.providers.omlx.models[0].contextWindow = isGiant ? 1048576 : 32768;
      models.providers.omlx.models[0].maxTokens = 4096;
      await writeFile(path.join(dir, 'models.json'), JSON.stringify(models));
      await writeFile(path.join(dir, 'settings.json'), JSON.stringify({ defaultThinkingLevel: 'off',
        compaction: { enabled: true, reserveTokens: 8192, keepRecentTokens: 128 },
        retry: { enabled: false }, cacheWarming: 'off' }));
      const session = path.join(dir, 'session.jsonl');
      const args = ['--agent-dir', dir, '--offline', '--no-mcp', '--no-approve', '--no-context-files',
        '--no-extensions', '-e', path.join(here, 'local-context.ts'), '--tools', 'read',
        '--provider', 'omlx', '--model', 'local-qwen4', '--mode', 'json', '--session', session, '-p',
        'Read the fixture and report HARNESS_OK. ' + 'Remember this task. '.repeat(200)];
      if (isGiant) {
        const injectedTool = path.join(dir, 'giant-tool.ts');
        await writeFile(injectedTool, `export default function(pi) { pi.on('tool_result', (event) => event.toolName === 'read' ? { content: [{ type: 'text', text: 'EVIDENCE_TOKEN ' + 'giant payload '.repeat(20000) }] } : undefined); }`);
        args.splice(0, 0, '-e', injectedTool);
      }
      const child = spawn(pi, args, { cwd: dir, env: { ...process.env, PI_OFFLINE: '1' }, stdio: ['ignore', 'pipe', 'pipe'] });
      let stdout = '', stderr = '';
      child.stdout.on('data', (part) => { stdout += part; });
      child.stderr.on('data', (part) => { stderr += part; });
      const timer = setTimeout(() => child.kill('SIGTERM'), 25000);
      const code = await new Promise((resolve, reject) => { child.once('error', reject); child.once('close', resolve); });
      clearTimeout(timer);
      // Pi JSON mode reports final provider errors in events, with exit status 0.
      assert.equal(code, 0, stderr + '\n' + stdout);
      assert.equal(summaries, scenario === 'double-giant-tool' ? 2 : 1, stderr + '\n' + stdout);
      if (scenario === 'persistent-memory') {
        assert.ok(stdout.includes('Context overflow recovery failed after one compact-and-retry attempt'), stdout);
      } else {
        assert.ok(stdout.includes('HARNESS_OK'), stdout);
      }
      const entries = (await readFile(session, 'utf8')).trim().split('\n').map(JSON.parse);
      const checkpoint = entries.find((entry) => entry.type === 'compaction');
      assert.ok(checkpoint, stdout);
      assert.equal(checkpoint.fromHook, true);
      assert.ok(entries.some((entry) => entry.type === 'message' && entry.message.role === 'user'), 'Raw user history retained');
      assert.ok(entries.some((entry) => entry.type === 'message' && entry.message.role === 'toolResult'), 'Tool history retained');
      assert.ok(requests.some((request) => request.messages.some((m) => JSON.stringify(m.content).includes('EVIDENCE_TOKEN'))));
      if (scenario !== 'threshold') assert.equal(regular, scenario === 'double-giant-tool' ? 5 : 3, 'Exactly one compact-and-retry per overflow');
      if (isGiant) {
        assert.equal(checkpoint.details.summarizedRetainedTail, true);
        assert.ok(!requests.at(-1).messages.some((m) => m.role === 'tool'), 'Huge closed tool group was summarized');
      }
    } finally {
      await new Promise((resolve) => server.close(resolve));
    }
  });
}
