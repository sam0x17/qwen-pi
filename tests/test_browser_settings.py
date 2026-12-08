"""Check browser enable/disable behavior without downloads or live configuration changes."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("browser_setup", ROOT / "browser/setup.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)


class BrowserSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="qwen-pi browser ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "app"
        self.runtime = Path(self.temporary.name) / "runtime"
        (self.root / "config").mkdir(parents=True)
        (self.root / "browser").mkdir()
        (self.runtime / "pi").mkdir(parents=True)
        self.payload = b"#!/bin/sh\nprintf '1.0.7\\n'\n"
        self.config = json.loads((ROOT / "config/browser.json").read_text())
        self.config.update({"sha256": hashlib.sha256(self.payload).hexdigest(), "url": "https://example.invalid/browser"})
        (self.root / "config/browser.json").write_text(json.dumps(self.config))
        self.mcp = self.runtime / "pi/mcp.json"
        self.other = {"command": "unused", "enabled": False, "env": {"KEEP": "unchanged"}}
        self.mcp.write_text(json.dumps({"mcpServers": {"other": self.other}, "otherSetting": "keep"}))

    def apply(self, enabled):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(browser.platform, "system", return_value="Darwin"), patch.object(browser.platform, "machine", return_value="arm64"):
            browser.setup_browser(self.root, self.runtime, enabled)

    def test_disabling_never_downloads_or_removes_existing_binary(self):
        binary = self.runtime / "bin/lightpanda-1.0.7"
        binary.parent.mkdir()
        binary.write_bytes(b"keep existing bytes untouched")
        with patch.object(browser.urllib.request, "urlopen", side_effect=AssertionError("must not download")), patch.object(browser.subprocess, "check_output", side_effect=AssertionError("must not run browser")):
            self.apply(False)
        data = json.loads(self.mcp.read_text())
        self.assertFalse(data["mcpServers"]["lightpanda"]["enabled"])
        self.assertEqual(data["mcpServers"]["other"], self.other)
        self.assertEqual(data["otherSetting"], "keep")
        self.assertEqual(binary.read_bytes(), b"keep existing bytes untouched")
        self.assertEqual(self.mcp.stat().st_mode & 0o777, 0o600)

    def test_enable_downloads_once_and_reenable_uses_verified_binary(self):
        with patch.object(browser.urllib.request, "urlopen", return_value=io.BytesIO(self.payload)) as download:
            self.apply(True)
            self.assertEqual(download.call_count, 1)
        with patch.object(browser.urllib.request, "urlopen", side_effect=AssertionError("cached binary must not download")):
            self.apply(False)
            self.apply(True)
        data = json.loads(self.mcp.read_text())
        self.assertTrue(data["mcpServers"]["lightpanda"]["enabled"])
        self.assertEqual(data["mcpServers"]["other"], self.other)
        self.assertEqual((self.runtime / "bin/lightpanda").read_bytes(), self.payload)

    def test_installed_pi_does_not_start_disabled_browser(self):
        installed = Path(os.environ.get("QWEN_PI_HOME", Path.home() / ".local/share/qwen-pi"))
        pi = installed / "tools/pi/bin/pi"
        if not pi.exists():
            self.skipTest("The installed Pi is needed for this MCP integration check")
        self.apply(False)
        marker = self.root / "browser/started"
        wrapper = self.root / "browser/lightpanda.sh"
        wrapper.write_text("#!/bin/sh\nprintf started > \"$(dirname \"$0\")/started\"\nexit 99\n")
        wrapper.chmod(0o755)
        env = {**os.environ, "PI_CODING_AGENT_DIR": str(self.runtime / "pi"), "PI_OFFLINE": "1",
               "PATH": str(installed / "bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")}
        result = subprocess.run([str(pi), "mcp", "list", "--json"], env=env,
                                cwd=self.runtime, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertFalse(data["errors"])
        entry = next(server for server in data["servers"] if server["name"] == "lightpanda")
        self.assertFalse(entry["enabled"])
        self.assertEqual(entry["tools"], [])
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
