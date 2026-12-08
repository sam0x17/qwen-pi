#!/usr/bin/env python3
"""Exercise persistent shared settings without changing the user's configuration."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_pi_settings", ROOT / "scripts/settings.py")
settings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(settings)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="qwen pi settings ü ")
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "config" / "settings.toml"

    def test_reading_defaults_does_not_create_files(self):
        values = settings.read_settings(self.path)
        self.assertEqual(values["model"], "qwen4-abliterated")
        self.assertTrue(values["lightpanda"])
        self.assertEqual(values["instances"], 1)
        self.assertFalse(self.path.exists())
        values["skills"]["additional_dirs"].append("not persistent")
        self.assertEqual(settings.read_settings(self.path)["skills"]["additional_dirs"], [])

    def test_init_is_private_and_preserves_existing_file(self):
        settings.read_settings(self.path, create=True)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        content = '# User comment stays during init\nlightpanda = false\nsystem_prompt = "Keep this"\n'
        self.path.write_text(content)
        values = settings.init_settings(self.path)
        self.assertFalse(values["lightpanda"])
        self.assertEqual(values["system_prompt"], "Keep this")
        self.assertEqual(self.path.read_text(), content)

    def test_updates_round_trip_prompt_and_preserve_other_settings(self):
        prompt = 'Line one\n"Quoted" \\slash\ttab café 🦊 DEL:\x7f'
        settings.update_settings({"system_prompt": prompt, "skills.additional_dirs": ["~/skill folder", "/tmp/ü"]}, self.path)
        settings.update_settings({"model": "qwen4-standard", "lightpanda": False, "skills": {"codex": False}}, self.path)
        parsed = tomllib.loads(self.path.read_text())
        self.assertEqual(parsed["system_prompt"], prompt)
        self.assertEqual(parsed["model"], "qwen4-standard")
        self.assertEqual(parsed["skills"]["additional_dirs"], ["~/skill folder", "/tmp/ü"])
        self.assertFalse(parsed["skills"]["codex"])
        self.assertTrue(parsed["skills"]["claude"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_invalid_changes_leave_settings_untouched(self):
        settings.init_settings(self.path)
        previous = self.path.read_bytes()
        invalid = [
            {"model": "unlisted"}, {"instances": True}, {"instances": 0},
            {"instances": 17}, {"idle_timeout_seconds": 1}, {"idle_timeout_seconds": -1},
            {"lightpanda": "false"}, {"skills.codex": 1}, {"skills.typo": True},
            {"unexpected": 1}, {"skills.additional_dirs": [""]},
            {"skills.additional_dirs": ["relative/path"]},
            {"system_prompt": "🦊" * (settings.MAX_PROMPT_BYTES // 4 + 1)},
            {"system_prompt": "\ud800"},
        ]
        for change in invalid:
            with self.subTest(keys=list(change)), self.assertRaises(settings.SettingsError):
                settings.update_settings(change, self.path)
            self.assertEqual(self.path.read_bytes(), previous)

    def test_invalid_existing_toml_is_never_overwritten(self):
        self.path.parent.mkdir()
        invalid = 'model = "unterminated\n'
        self.path.write_text(invalid)
        with self.assertRaises(settings.SettingsError):
            settings.update_settings({"lightpanda": False}, self.path)
        self.assertEqual(self.path.read_text(), invalid)
        self.path.write_text('future_feature = true\n')
        with self.assertRaisesRegex(settings.SettingsError, "Unknown settings"):
            settings.init_settings(self.path)
        self.assertEqual(self.path.read_text(), 'future_feature = true\n')

    def test_instance_capacity_and_manual_config_recovery(self):
        self.assertEqual(settings.max_instances(128 * settings.GIB), 1)
        self.assertEqual(settings.max_instances(256 * settings.GIB), 3)
        self.assertEqual(settings.max_instances(1024 * settings.GIB), 15)
        with patch.object(settings, "total_memory_bytes", return_value=128 * settings.GIB):
            with self.assertRaisesRegex(settings.SettingsError, "at most 1"):
                settings.update_settings({"instances": 2}, self.path)
            self.assertFalse(self.path.exists())
            self.path.write_text("instances = 2\n")
            described = settings.describe_settings(self.path)
            self.assertEqual(described["max_instances"], 1)
            self.assertTrue(described["warnings"])
            with self.assertRaises(settings.SettingsError):
                settings.load_settings(self.path, check_capacity=True)
            self.assertEqual(settings.update_settings({"instances": 1}, self.path)["instances"], 1)

    def test_timeout_disabled_is_explicit(self):
        values = settings.update_settings({"idle_timeout_seconds": 0}, self.path)
        self.assertEqual(values["idle_timeout_seconds"], 0)
        self.assertEqual(settings.load_settings(self.path)["idle_timeout_seconds"], 0)

    def test_configuration_directory_override(self):
        directory = self.path.parent
        with patch.dict(os.environ, {"QWEN_PI_CONFIG_HOME": str(directory)}):
            self.assertEqual(settings.settings_path(), self.path)
            self.assertEqual(settings.describe_settings()["path"], str(self.path))

    def test_cli_concurrent_edits_keep_all_changes(self):
        changes = {"model": "qwen4-standard", "lightpanda": False,
                   "idle_timeout_seconds": 120, "system_prompt": "Keep concurrent edits\nSecond line",
                   "skills.codex": False, "skills.claude": False,
                   "skills.additional_dirs": ["~/external skills"]}
        processes = [subprocess.Popen([sys.executable, str(ROOT / "scripts/settings.py"), "--path", str(self.path),
                                       "set", key, json.dumps(value)], stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for key, value in changes.items()]
        for process in processes:
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertIsInstance(json.loads(stdout), dict)
        current = settings.load_settings(self.path)
        for key, expected in changes.items():
            parts = key.split(".")
            actual = current[parts[0]] if len(parts) == 1 else current[parts[0]][parts[1]]
            self.assertEqual(actual, expected)

    def test_large_prompt_from_stdin_avoids_command_line_limit(self):
        prompt = "Long shared prompt café\n" * 15000
        result = subprocess.run([sys.executable, str(ROOT / "scripts/settings.py"), "--path", str(self.path),
                                 "set-many", "-"], input=json.dumps({"system_prompt": prompt, "lightpanda": False}),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings.load_settings(self.path)["system_prompt"], prompt)
        self.assertFalse(settings.load_settings(self.path)["lightpanda"])

    def test_stdin_input_is_bounded_before_writing(self):
        settings.init_settings(self.path)
        previous = self.path.read_bytes()
        result = subprocess.run([sys.executable, str(ROOT / "scripts/settings.py"), "--path", str(self.path),
                                 "set-many", "-"], input=b" " * (settings.MAX_CONFIG_BYTES + 1),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"8 MiB", result.stderr)
        self.assertEqual(self.path.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
