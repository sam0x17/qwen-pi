"""Contract tests for offline-safe service and MCP diagnostics."""
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

source = pathlib.Path(__file__).resolve().parents[1] / "scripts/doctor.py"
spec = importlib.util.spec_from_file_location("doctor", source)
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)
sys.path.insert(0, str(source.parent))
import settings as global_settings


class DoctorTests(unittest.TestCase):
    def test_global_settings_disable_browser_and_control_idle_and_instances(self):
        values = {**global_settings.DEFAULTS, "model": "qwen4-standard", "instances": 2,
                  "lightpanda": False, "idle_timeout_seconds": 0}
        calls = []

        def command(arguments, env, timeout=15):
            calls.append(arguments)
            name = pathlib.Path(arguments[0]).name
            return {"fd": "fd 10.5.2", "rg": "ripgrep 16.0.0", "node": "v24.20.0",
                    "pi": (source.parent.parent / "config/pi-version.txt").read_text().strip(),
                    "python": "3.13\n0.8.5"}[name]

        class Opener:
            def open(self, request, timeout):
                data = ({"data": [{"id": "local-qwen4"}, {"id": "local-qwen4-2"}]}
                        if request.full_url.endswith("/v1/models") else
                        {"idle_timeout": {"idle_timeout_seconds": None}})
                return io.BytesIO(json.dumps(data).encode())

        with tempfile.TemporaryDirectory() as directory:
            runtime = pathlib.Path(directory)
            (runtime / "pi").mkdir()
            (runtime / "pi/mcp.json").write_text(json.dumps({"mcpServers": {"lightpanda": {"enabled": False}}}))
            with patch.object(global_settings, "read_settings", return_value=values), patch.object(doctor, "run", side_effect=command), patch.object(doctor.urllib.request, "build_opener", return_value=Opener()):
                report = doctor.diagnose(source.parent.parent, runtime, runtime)
        checks = {entry["name"]: entry for entry in report["checks"]}
        self.assertTrue(checks["Lightpanda"]["detail"]["skipped"])
        self.assertTrue(checks["Lightpanda MCP"]["detail"]["skipped"])
        self.assertTrue(checks["Model API and idle policy"]["passed"])
        self.assertIsNone(checks["Model API and idle policy"]["detail"]["idle_timeout_seconds"])
        self.assertEqual(checks["Model API and idle policy"]["detail"]["models"], ["local-qwen4", "local-qwen4-2"])
        self.assertFalse(any("lightpanda" in str(argument) or "mcp" in argument for arguments in calls for argument in arguments))

    def test_version_output_with_prefixes(self):
        self.assertEqual(doctor.version_number("v24.20.0"), "24.20.0")
        self.assertEqual(doctor.version_number("ripgrep 16.0.0"), "16.0.0")
        self.assertEqual(doctor.version_number("1.8.0"), "1.8.0")
        with self.assertRaisesRegex(RuntimeError, "version"):
            doctor.version_number("unexpected output")

    def test_unloaded_model_is_healthy_and_other_process_is_rejected(self):
        health = {"status": "healthy", "pid": 42, "engine_pool": {"loaded_count": 0}}
        self.assertEqual(doctor.check_health(health, 42), {"pid": 42, "loaded_models": 0})
        with self.assertRaisesRegex(RuntimeError, "different process"):
            doctor.check_health(health, 43)
        with self.assertRaisesRegex(RuntimeError, "not ready"):
            doctor.check_health({**health, "status": "loading"}, 42)

    def test_browser_connection_requires_all_tools_and_no_errors(self):
        tools = ["goto", "search"]
        server = {"name": "lightpanda", "enabled": True, "state": "connected", "tools": tools}
        data = {"servers": [server], "errors": []}
        self.assertEqual(doctor.check_mcp(data, tools), {"connected": True, "tools": 2})
        with self.assertRaisesRegex(RuntimeError, "available tools"):
            doctor.check_mcp(data, tools + ["markdown"])
        with self.assertRaisesRegex(RuntimeError, "connection errors"):
            doctor.check_mcp({**data, "errors": ["private details must not be printed"]}, tools)
        with self.assertRaisesRegex(RuntimeError, "did not connect"):
            doctor.check_mcp({"servers": [{**server, "state": "error"}]}, tools)


if __name__ == "__main__":
    unittest.main()
