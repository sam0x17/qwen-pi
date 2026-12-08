#!/usr/bin/env python3
"""Independent engine inventory and concurrent Pi slot assignment tests."""
import concurrent.futures
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("instances", ROOT / "scripts/instances.py")
instances = importlib.util.module_from_spec(spec)
spec.loader.exec_module(instances)


class InstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="qwen instance ü ")
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name)
        self.model = {"id": "qwen4-abliterated", "name": "Qwen test", "directory": "weights", "native_context": 1048576}
        self.weights = self.runtime / "models/weights"
        self.weights.mkdir(parents=True)
        (self.weights / "config.json").write_text('{}')
        (self.weights / "fixture.safetensors").write_text('weights stay in place')

    def prepare(self, count=2, model=None):
        return instances.prepare(self.runtime, {"instances": count}, model or self.model)

    def test_distinct_engines_share_only_disk_weights(self):
        report = self.prepare()
        self.assertEqual(len(report["instances"]), 2)
        self.assertEqual([entry["alias"] for entry in report["instances"]], ["local-qwen4", "local-qwen4-2"])
        self.assertEqual(len(report["model_settings"]["models"]), 2)
        for entry in report["instances"]:
            path = Path(entry["path"])
            self.assertTrue(path.is_symlink())
            self.assertEqual(path.resolve(), self.weights.resolve())
            self.assertFalse(report["model_settings"]["models"][entry["id"]]["is_pinned"])
        self.assertTrue(report["model_settings"]["models"][report["instances"][0]["id"]]["is_default"])
        self.assertFalse(report["model_settings"]["models"][report["instances"][1]["id"]]["is_default"])
        self.assertEqual((self.runtime / "instance-manifest.json").stat().st_mode & 0o777, 0o600)

    def test_planning_does_not_require_weights_or_write_runtime_state(self):
        missing = self.runtime / "not-created"
        report = instances.plan(missing, {"instances": 2}, self.model)
        self.assertEqual(len(report["instances"]), 2)
        self.assertFalse(missing.exists())

    def test_reconfigure_removes_only_recorded_links_and_preserves_weights(self):
        previous = self.prepare()
        untouched = self.runtime / "instances/user-note"
        untouched.write_text("keep")
        changed = {**self.model, "id": "qwen4-standard"}
        current = self.prepare(1, changed)
        self.assertEqual(len(current["instances"]), 1)
        for entry in previous["instances"]:
            self.assertFalse(Path(entry["path"]).exists())
        self.assertEqual(untouched.read_text(), "keep")
        self.assertEqual((self.weights / "fixture.safetensors").read_text(), "weights stay in place")

    def test_existing_real_directory_is_not_replaced(self):
        directory = self.runtime / "instances/qwen4-abliterated-instance-1"
        directory.mkdir(parents=True)
        (directory / "important").write_text("keep")
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            self.prepare()
        self.assertEqual((directory / "important").read_text(), "keep")
        self.assertFalse((self.runtime / "instance-manifest.json").exists())

    def test_missing_download_is_not_registered(self):
        with self.assertRaisesRegex(ValueError, "not downloaded"):
            self.prepare(model={**self.model, "directory": "missing"})
        self.assertFalse((self.runtime / "instances").exists())

    def test_slot_assignment_balances_preserves_and_prunes_dead_processes(self):
        self.prepare()
        alive = {10, 11, 12}
        choose = lambda pid: instances.choose_slot(self.runtime, pid, is_alive=lambda value: value in alive)
        self.assertEqual(choose(10), "local-qwen4")
        self.assertEqual(choose(11), "local-qwen4-2")
        self.assertEqual(choose(10), "local-qwen4")
        alive.remove(10)
        self.assertEqual(choose(12), "local-qwen4")
        leases = json.loads((self.runtime / "instance-leases.json").read_text())
        self.assertNotIn("10", leases)
        self.assertEqual((self.runtime / "instance-leases.json").stat().st_mode & 0o777, 0o600)

    def test_concurrent_launches_do_not_lose_or_duplicate_lease_updates(self):
        self.prepare()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            selected = list(pool.map(lambda pid: instances.choose_slot(self.runtime, pid, is_alive=lambda _: True), range(100, 104)))
        self.assertEqual(selected.count("local-qwen4"), 2)
        self.assertEqual(selected.count("local-qwen4-2"), 2)
        self.assertEqual(len(json.loads((self.runtime / "instance-leases.json").read_text())), 4)


if __name__ == "__main__":
    unittest.main()
