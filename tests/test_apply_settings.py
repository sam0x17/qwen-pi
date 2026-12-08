"""Settings application must defer safely and avoid unnecessary model restarts."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import settings
spec = importlib.util.spec_from_file_location("apply_settings", ROOT / "scripts/apply-settings.py")
application = importlib.util.module_from_spec(spec)
spec.loader.exec_module(application)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qwen apply ")
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name) / "runtime"
        self.runtime.mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"QWEN_PI_HOME": str(self.runtime), "QWEN_PI_CONFIG_HOME": str(Path(self.temp.name) / "config")}).start()
        patch.object(settings, "memory_capacity", return_value={"max_instances": 1, "total_gib": 128}).start()
        self.original = settings.init_settings()
        self.state = self.runtime / "applied-settings.json"
        self.state.write_text(json.dumps(self.original))

    def test_active_request_defers_model_switch_without_mutation(self):
        settings.update_settings({"model": "qwen4-standard"})
        with patch.object(application.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "Request active")) as run:
            result = application.apply()
        self.assertTrue(result["deferred"])
        self.assertFalse(result["applied"])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(json.loads(self.state.read_text()), self.original)

    def test_download_failure_does_not_stop_existing_service(self):
        settings.update_settings({"model": "qwen4-standard"})
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            if str(args[1]).endswith("download-model.py"):
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with patch.object(application.subprocess, "run", side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError): application.apply()
        self.assertFalse(any("stop-server.sh" in str(call) for call in calls))
        self.assertEqual(json.loads(self.state.read_text()), self.original)

    def test_idle_and_browser_changes_do_not_restart_or_download_model(self):
        settings.update_settings({"idle_timeout_seconds": 120, "lightpanda": False})
        with patch.object(application.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            result = application.apply()
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(result["applied"])
        self.assertFalse(any("stop-server.sh" in str(call) or "download-model.py" in str(call) or "--reconfigure" in call for call in commands))
        self.assertEqual(json.loads(self.state.read_text())["idle_timeout_seconds"], 120)

    def test_successful_model_switch_downloads_then_stops_and_reconfigures(self):
        settings.update_settings({"model": "qwen4-standard"})
        with patch.object(application.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            result = application.apply()
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual([Path(command[1]).name for command in commands],
                         ["start-server.sh", "download-model.py", "stop-server.sh", "setup.sh", "start-server.sh"])
        self.assertIn("--reconfigure", commands[-1])
        self.assertTrue(result["reloadRequired"])
        self.assertEqual(json.loads(self.state.read_text())["model"], "qwen4-standard")


if __name__ == "__main__":
    unittest.main()
