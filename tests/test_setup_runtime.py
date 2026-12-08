"""Setup records the settings used by its children, even with concurrent edits."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import settings

spec = importlib.util.spec_from_file_location("setup_runtime", ROOT / "scripts/setup-runtime.py")
setup_runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_runtime)


class SetupRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="qwen setup transaction ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"QWEN_PI_HOME": str(self.runtime),
                               "QWEN_PI_CONFIG_HOME": str(self.root / "config"),
                               "QWEN_PI_OPERATION_LOCK": ""}).start()
        patch.object(settings, "memory_capacity", return_value={"max_instances": 1, "total_gib": 128}).start()
        self.original = settings.init_settings()
        self.state = self.runtime / "applied-settings.json"

    def test_concurrent_edit_waits_until_the_applied_snapshot_is_recorded(self):
        editing = threading.Event()
        finished = threading.Event()
        failures = []
        observed = []

        def edit():
            editing.set()
            try:
                settings.update_settings({"lightpanda": False})
            except BaseException as error:
                failures.append(error)
            finally:
                finished.set()

        writer = threading.Thread(target=edit)

        def run(arguments, **kwargs):
            if not writer.is_alive() and not editing.is_set():
                writer.start()
                self.assertTrue(editing.wait(2))
                self.assertFalse(finished.wait(0.05), "Settings edit crossed the setup transaction")
            observed.append(settings.load_settings())
            self.assertEqual(kwargs["env"]["QWEN_PI_OPERATION_LOCK"], "1")
            self.assertFalse(self.state.exists(), "Snapshot was recorded before setup completed")
            return subprocess.CompletedProcess(arguments, 0)

        try:
            with patch.object(setup_runtime.subprocess, "run", side_effect=run):
                snapshot = setup_runtime.setup()
        finally:
            writer.join(2)
        self.assertFalse(writer.is_alive())
        self.assertFalse(failures, failures)
        self.assertTrue(observed)
        self.assertTrue(all(item == self.original for item in observed))
        self.assertEqual(snapshot, self.original)
        self.assertEqual(json.loads(self.state.read_text()), self.original)
        self.assertFalse(settings.load_settings()["lightpanda"])

    def test_failed_install_does_not_claim_new_settings_were_applied(self):
        self.state.write_text(json.dumps(self.original))
        settings.update_settings({"idle_timeout_seconds": 120})

        def run(arguments, **kwargs):
            if "--reconfigure" in arguments:
                raise subprocess.CalledProcessError(1, arguments)
            return subprocess.CompletedProcess(arguments, 0)

        with patch.object(setup_runtime.subprocess, "run", side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError):
                setup_runtime.setup()
        self.assertEqual(json.loads(self.state.read_text()), self.original)

    def test_direct_setup_refuses_another_operation_lock(self):
        with (self.runtime / ".setup.lock").open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(RuntimeError, "Another setup"):
                with setup_runtime.operation_lock(self.runtime):
                    self.fail("Conflicting operation lock was accepted")
            with patch.dict(os.environ, {"QWEN_PI_OPERATION_LOCK": "1"}):
                with setup_runtime.operation_lock(self.runtime):
                    pass  # Parent Rust process owns the lock for this child.


if __name__ == "__main__":
    unittest.main()
