#!/usr/bin/env python3
"""Exercise configured Lightpanda MCP tools on real pages, without model calls."""
import argparse
import datetime
import http.server
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import tempfile
import threading
import time

TOOLS = {"search", "goto", "markdown", "links", "tree", "extract", "evaluate",
         "click", "fill", "press", "scroll", "waitForSelector", "waitForState"}
SEARCH_KEYS = ("BRAVE_API_KEY", "TAVILY_API_KEY", "EXA_API_KEY", "PARALLEL_API_KEY", "KEENABLE_API_KEY")
PAGE = """<!doctype html><html><head><title>Local browser fixture</title></head><body>
<main><h1>LOCAL_BROWSER_CHECK</h1><a href="/next">Fixture link</a>
<label>Name <input id="name"></label><button id="apply">Apply</button>
<p id="result">Not applied</p><p id="key">No key</p><p id="scroll-state">Not scrolled</p>
<section id="long"></section><div style="height:3000px">Tall page</div></main>
<script>
document.getElementById('long').textContent = 'Long fixture line. '.repeat(1000);
document.getElementById('apply').addEventListener('click', () => {
 document.getElementById('result').textContent = 'APPLIED:' + document.getElementById('name').value;
});
document.getElementById('name').addEventListener('keydown', e => {
 document.getElementById('key').textContent = e.key;
});
window.addEventListener('scroll', () => {
 document.getElementById('scroll-state').textContent = 'SCROLLED';
 document.getElementById('scroll-state').setAttribute('data-ready', 'true');
});
setTimeout(() => fetch('/data').then(r => r.json()).then(data => {
 const p = document.createElement('p'); p.id = 'async'; p.textContent = data.value;
 document.querySelector('main').appendChild(p);
}), 75);
</script></body></html>"""


class Fixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"value": "ASYNC_READY"}) if self.path == "/data" else PAGE
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if self.path == "/data" else "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


class RPCError(RuntimeError):
    pass


class MCP:
    def __init__(self, entry, keyless=False):
        env = dict(os.environ)
        for key, value in entry.get("env", {}).items():
            if value.startswith("!"):
                raise ValueError("This checker does not execute commands embedded in MCP env values")
            env[key] = os.path.expandvars(value)
        if keyless:
            for key in SEARCH_KEYS:
                env.pop(key, None)
        command = [os.path.expanduser(entry["command"]), *map(os.path.expanduser, entry.get("args", []))]
        self.stderr = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.stderr, text=True, bufsize=1, start_new_session=True,
                cwd=os.path.expanduser(entry.get("cwd", os.getcwd())), env=env)
        except Exception:
            self.stderr.close()
            raise
        self.responses = queue.Queue()
        self.counter = 0
        self.calls = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    self.responses.put(json.loads(line))
                except ValueError:
                    self.responses.put({"reader_error": "Non-JSON output on MCP stdout"})
        finally:
            self.responses.put({"reader_error": "MCP server closed stdout"})

    def request(self, method, params=None, timeout=40):
        self.counter += 1
        message = {"jsonrpc": "2.0", "id": self.counter, "method": method}
        if params is not None:
            message["params"] = params
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                response = self.responses.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as error:
                raise TimeoutError(f"{method} exceeded {timeout}s") from error
            if "reader_error" in response:
                raise RuntimeError(response["reader_error"])
            if response.get("id") != self.counter:
                continue
            if "error" in response:
                raise RPCError(f"{method}: {response['error']}")
            return response["result"]

    def call(self, name, args=None, expect_error=False):
        try:
            result = self.request("tools/call", {"name": name, "arguments": args or {}})
        except RPCError as error:
            if not expect_error:
                raise
            result = {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        text = "\n".join(item.get("text", "") for item in result.get("content", []) if item.get("type") == "text")
        assert bool(result.get("isError")) == expect_error, f"{name}: unexpected error state: {text[:300]}"
        self.calls.append({"tool": name, "expectedError": expect_error, "outputBytes": len(text.encode())})
        if name == "search":
            self.calls[-1]["searchEngine"] = result.get("_meta", {}).get("io.lightpanda/searchEngine")
        print(f"{name}: {'expected error' if expect_error else 'completed'}", flush=True)
        return text

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=3)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.process.pid, sig)
                    self.process.wait(timeout=2)
                    break
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    pass
        finally:
            self.process.stdout.close()
            self.stderr.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", action="store_true", help="Also verify keyless public web search and page reading")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    runtime = Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", Path.home() / ".local/share/qwen-pi")))).expanduser()
    report = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "passed": False, "web": args.web}
    server = None
    client = None
    started = time.monotonic()
    try:
        entry = json.loads((runtime / "pi/mcp.json").read_text())["mcpServers"]["lightpanda"]
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = MCP(entry, keyless=args.web)
        hello = client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "qwen4-browser-check", "version": "1"}})
        client.process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        client.process.stdin.flush()
        report["server"] = hello["serverInfo"]
        offered = {tool["name"] for tool in client.request("tools/list")["tools"]}
        assert offered == TOOLS, f"Unexpected tool set: {sorted(offered)}"
        url = f"http://127.0.0.1:{server.server_port}/"
        assert "200" in client.call("goto", {"url": url, "waitUntil": "domcontentloaded"}), "Fixture navigation did not return HTTP 200"
        client.call("waitForSelector", {"selector": "#async", "timeout": 2000})
        client.call("waitForState", {"state": "networkidle", "timeout": 2000})
        assert "ASYNC_READY" in client.call("markdown", {"selector": "#async", "maxBytes": 1000}).replace("\\_", "_"), "Async text missing from markdown"
        assert "/next" in client.call("links", {"limit": 1}), "Fixture link missing"
        tree = client.call("tree", {"maxBytes": 2048})
        assert "Name" in tree and len(tree.encode()) < 4096, "Tree missing label or exceeding output bound"
        bounded = client.call("markdown", {"selector": "#long", "maxBytes": 512})
        assert "truncated" in bounded.lower() and len(bounded.encode()) < 1024, "Markdown output cap failed"
        extracted = json.loads(client.call("extract", {"schema": '{"heading":"h1","ready":"#async"}'}))
        assert extracted == {"heading": "LOCAL_BROWSER_CHECK", "ready": "ASYNC_READY"}, extracted
        client.call("fill", {"selector": "#name", "value": "Café_417"})
        client.call("press", {"selector": "#name", "key": "Escape"})
        client.call("click", {"selector": "#apply"})
        client.call("scroll", {"y": 400})
        client.call("waitForSelector", {"selector": "#scroll-state[data-ready]", "timeout": 2000})
        observed = json.loads(client.call("evaluate", {"script": "({result:document.querySelector('#result').textContent,key:document.querySelector('#key').textContent,scroll:document.querySelector('#scroll-state').textContent})"}))
        assert observed == {"result": "APPLIED:Café_417", "key": "Escape", "scroll": "SCROLLED"}, observed
        missing = client.call("waitForSelector", {"selector": "#never-present", "timeout": 50}, expect_error=True)
        assert "NodeNotFound" in missing, missing
        assert client.call("evaluate", {"script": "6 * 7"}).strip() == "42", "Session failed to recover after selector timeout"
        report["checks"] = {"allTwelveLocalTools": True, "asyncJavaScript": True, "structuredExtraction": True,
            "formKeyboardClickAndScroll": True, "boundedOutput": True, "timeoutRecovery": True}
        if args.web:
            search = client.call("search", {"query": "Lightpanda browser GitHub", "timeout": 30000})
            assert re.search(r"https?://\S+", search) and "lightpanda" in search.lower(), "Search returned no relevant URL"
            assert client.calls[-1]["searchEngine"] == "keenable", "Unexpected keyless search provider"
            report["checks"]["keylessWebSearch"] = True
            public = client.call("markdown", {"url": "https://example.com", "maxBytes": 4000, "timeout": 20000})
            assert "documentation examples" in public, "Expected example.com content missing"
            report["checks"]["publicPageRead"] = True
        report["calls"] = client.calls
        report["passed"] = True
    except Exception as error:
        report["error"] = (str(error) or type(error).__name__).replace(str(Path.home()), "~")
    finally:
        if client:
            report["calls"] = client.calls
            client.close()
        if server:
            server.shutdown()
            server.server_close()
    report["elapsedSeconds"] = round(time.monotonic() - started, 3)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
