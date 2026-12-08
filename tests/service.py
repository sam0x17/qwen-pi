#!/usr/bin/env python3
"""Service migration checks using temporary homes, without touching launchd."""
import importlib.util
import fcntl
import contextlib
import io
import json
import os
import pathlib
import plistlib
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("service_control", ROOT / "scripts/service-control.py")
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="qwen pi service ")
        self.addCleanup(self.directory.cleanup)
        self.home = pathlib.Path(self.directory.name)
        self.runtime = self.home / "runtime with spaces"
        self.agents = self.home / "Library/LaunchAgents"
        self.agents.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.object(service, "RUNTIME", self.runtime).start()
        patch.object(service, "AGENTS", self.agents).start()

    def write_plist(self, label, runtime=None):
        runtime = runtime or self.runtime
        path = self.agents / f"{label}.plist"
        path.write_bytes(plistlib.dumps({
            "Label": label,
            "ProgramArguments": [str(runtime / "venv/bin/python"), "/durable/app/scripts/serve.py", "serve",
                                 "--base-path", str(runtime / "omlx"), "--model-dir", str(runtime / "models")],
        }))
        return path

    def test_config_is_portable_and_preserves_credentials(self):
        base = self.runtime / "omlx"
        base.mkdir(parents=True)
        original_auth = {"api_key": "private-test-key", "secret_key": "private-cookie-key", "skip_api_key_verification": False}
        (base / "settings.json").write_text(json.dumps({"auth": original_auth}))
        model = json.loads((ROOT / "config/model.json").read_text())
        model_path = self.runtime / "models" / model["directory"]
        model_path.mkdir(parents=True)
        (model_path / "config.json").write_text('{}')
        output = io.StringIO()
        with patch.object(pathlib.Path, "home", return_value=self.home), \
             patch.dict(os.environ, {"QWEN_PI_HOME": str(self.runtime)}), \
             contextlib.redirect_stdout(output):
            runpy.run_path(str(ROOT / "scripts/configure.py"), run_name="__main__")
        settings = json.loads((base / "settings.json").read_text())
        self.assertEqual(settings["auth"], original_auth)
        self.assertEqual((base / "settings.json").stat().st_mode & 0o777, 0o600)
        plist = plistlib.loads((self.agents / f"{service.LABEL}.plist").read_bytes())
        self.assertEqual(plist["Label"], service.LABEL)
        self.assertEqual(plist["EnvironmentVariables"]["QWEN_PI_HOME"], str(self.runtime))
        self.assertIn(str(self.runtime / "instances"), plist["ProgramArguments"])
        self.assertTrue(plist["RunAtLoad"])
        self.assertNotIn("private-test-key", output.getvalue())
        self.assertEqual(settings["idle_timeout"]["idle_timeout_seconds"], 900)

    def test_migration_accepts_legacy_runtime_symlink(self):
        legacy = self.home / "old-runtime"
        legacy.mkdir()
        self.runtime.symlink_to(legacy)
        self.write_plist(service.LEGACY_LABEL, legacy)
        self.assertEqual(service.owned_plist(service.LEGACY_LABEL).name, f"{service.LEGACY_LABEL}.plist")

    def test_rejects_service_for_other_runtime(self):
        self.write_plist(service.LABEL, self.home / "someone-elses-runtime")
        with self.assertRaisesRegex(RuntimeError, "different runtime"):
            service.owned_plist(service.LABEL)

    def test_active_request_prevents_reconfiguration(self):
        entries = [{"label": service.LABEL, "pid": 123}]
        with patch.object(service, "jobs", return_value=entries), \
             patch.object(service, "api", side_effect=[{"pid": 123}, {"active_requests": 1, "waiting_requests": 0, "models_loading": 0}]), \
             patch.object(service, "bootout") as bootout:
            with self.assertRaisesRegex(RuntimeError, "processing a request"):
                service.start(reconfigure=True)
            bootout.assert_not_called()

    def test_wrong_server_pid_prevents_reconfiguration(self):
        with patch.object(service, "api", side_effect=[{"pid": 456}, {"active_requests": 0, "waiting_requests": 0, "models_loading": 0}]):
            with self.assertRaisesRegex(RuntimeError, "different process"):
                service.require_idle([{"label": service.LABEL, "pid": 123}])

    def test_queued_request_or_loading_prevents_stop(self):
        for field in ("waiting_requests", "models_loading"):
            status = {"active_requests": 0, "waiting_requests": 0, "models_loading": 0}
            status[field] = 1
            with self.subTest(field=field), patch.object(service, "api", side_effect=[{"pid": 123}, status]):
                with self.assertRaisesRegex(RuntimeError, "processing a request"):
                    service.require_idle([{"label": service.LABEL, "pid": 123}])

    def test_incomplete_status_is_not_treated_as_idle(self):
        with patch.object(service, "api", side_effect=[{"pid": 123}, {}]):
            with self.assertRaisesRegex(RuntimeError, "incomplete request status"):
                service.require_idle([{"label": service.LABEL, "pid": 123}])

    def test_unmanaged_listener_is_left_alone(self):
        with patch.object(service, "port_busy", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "outside this Qwen Pi runtime"):
                service.require_idle([])

    def test_start_does_not_reopen_service_during_setup(self):
        self.runtime.mkdir()
        with (self.runtime / ".setup.lock").open("a+") as lock, \
             patch.dict(os.environ, {"QWEN_PI_OPERATION_LOCK": ""}), \
             patch.object(service, "jobs") as jobs:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "settings application is running"):
                service.start()
            jobs.assert_not_called()
            with patch.dict(os.environ, {"QWEN_PI_OPERATION_LOCK": "1"}):
                service.require_no_operation()


if __name__ == "__main__":
    unittest.main()
