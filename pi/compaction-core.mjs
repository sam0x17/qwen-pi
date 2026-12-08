// Pure helpers shared by the Pi extension and its regression tests.
export function isOmlxMemoryError(message) {
  return /prefill_memory_(?:exceeded|aborted)|oMLX prefill memory guard rejected|oMLX memory guard aborted/i.test(message);
}

export function isCapacityError(message) {
  return isOmlxMemoryError(message) || /context.{0,30}(?:exceed|overflow|too (?:long|large))|maximum context|prompt.{0,20}too long/i.test(message);
}

export function splitText(text, limit) {
  const result = [];
  while (text.length > limit) {
    let cut = text.lastIndexOf("\n", limit);
    if (cut < limit / 2) cut = limit;
    else cut += 1;
    const before = text.charCodeAt(cut - 1);
    if (before >= 0xd800 && before <= 0xdbff) cut -= 1;
    result.push(text.slice(0, cut));
    text = text.slice(cut);
  }
  if (text) result.push(text);
  return result;
}

export function checkedSummary(response) {
  if (response.stopReason === "error" || response.stopReason === "aborted") {
    throw new Error(response.errorMessage || `Summary ${response.stopReason}`);
  }
  if (response.stopReason === "length") throw new Error("Summary hit the output token limit");
  if (response.content.some((part) => part.type === "toolCall")) throw new Error("Summary attempted a tool call");
  const text = response.content.filter((part) => part.type === "text").map((part) => part.text).join("\n").trim();
  if (!text) throw new Error("Summary was empty");
  return text;
}

// Every completed chunk updates a rolling summary. If the server rejects a
// chunk, halve it and retry, bounded by minimumChunkChars. Never drop raw input.
export async function summarizeInChunks({ text, previousSummary = "", chunkChars = 262144,
  minimumChunkChars = 4096, summarize, signal, onProgress = () => {} }) {
  const chunks = splitText(text, chunkChars);
  let summary = previousSummary;
  let completed = 0;
  while (chunks.length) {
    signal?.throwIfAborted();
    const chunk = chunks.shift();
    try {
      summary = checkedSummary(await summarize(chunk, summary));
      completed += 1;
      onProgress(completed, chunks.length);
    } catch (error) {
      signal?.throwIfAborted();
      if (isCapacityError(String(error)) && chunk.length > minimumChunkChars) {
        const smaller = splitText(chunk, Math.max(minimumChunkChars, Math.floor(chunk.length / 2)));
        chunks.unshift(...smaller);
      } else {
        throw error;
      }
    }
  }
  if (!summary.trim()) throw new Error("Nothing available to summarize");
  return { summary, chunks: completed };
}
