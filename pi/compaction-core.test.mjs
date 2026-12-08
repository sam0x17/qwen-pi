import assert from 'node:assert/strict';
import test from 'node:test';
import { checkedSummary, isOmlxMemoryError, splitText, summarizeInChunks } from './compaction-core.mjs';

const answer = (text, stopReason = 'stop') => ({ stopReason, content: [{ type: 'text', text }] });

test('capacity chunking consumes every character, preserves Unicode and previous context', async () => {
  const text = 'A🦊B\n'.repeat(2000);
  const consumed = [];
  let expectedPrevious = 'Original goal';
  let rejected = 0;
  const result = await summarizeInChunks({ text, previousSummary: expectedPrevious,
    chunkChars: 9000, minimumChunkChars: 512,
    summarize: async (chunk, previous) => {
      assert.equal(previous, expectedPrevious);
      if (chunk.length > 2500) {
        rejected += 1;
        throw new Error('oMLX prefill memory guard rejected this prompt');
      }
      consumed.push(chunk);
      expectedPrevious = `Checkpoint ${consumed.length}`;
      return answer(expectedPrevious);
    } });
  assert.equal(consumed.join(''), text);
  assert.equal(result.summary, expectedPrevious);
  assert.equal(result.chunks, consumed.length);
  assert.ok(rejected > 0);
  assert.ok(consumed.length > 1);
  for (const chunk of splitText('🙂'.repeat(100), 7)) assert.ok(!/^[\uDC00-\uDFFF]|[\uD800-\uDBFF]$/.test(chunk));
});

test('an unresolved memory failure is bounded and does not create a checkpoint', async () => {
  let calls = 0;
  await assert.rejects(summarizeInChunks({ text: 'x'.repeat(16384), chunkChars: 16384,
    minimumChunkChars: 4096,
    summarize: async () => { calls += 1; throw new Error('prefill_memory_exceeded'); } }), /prefill_memory_exceeded/);
  assert.equal(calls, 3);
});

test('partial, empty, aborted, error, and tool-calling summaries are rejected', () => {
  for (const reason of ['length', 'aborted', 'error']) assert.throws(() => checkedSummary(answer('partial', reason)));
  assert.throws(() => checkedSummary(answer('  ')));
  assert.throws(() => checkedSummary({ stopReason: 'toolUse', content: [{ type: 'toolCall' }] }));
});

test('user cancellation stops compaction before another request', async () => {
  const controller = new AbortController();
  controller.abort();
  let calls = 0;
  await assert.rejects(summarizeInChunks({ text: 'some history', signal: controller.signal,
    summarize: async () => { calls += 1; return answer('summary'); } }));
  assert.equal(calls, 0);
});

test('normalizes only known oMLX memory errors', () => {
  assert.ok(isOmlxMemoryError('400 prefill_memory_exceeded'));
  assert.ok(isOmlxMemoryError('oMLX memory guard aborted this request mid-prefill'));
  assert.equal(isOmlxMemoryError('401 unauthorized'), false);
});
