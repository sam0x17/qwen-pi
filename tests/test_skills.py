#!/usr/bin/env python3
"""Bounded global discovery without loading full skill instructions."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_skills", ROOT / "scripts/skills.py")
skills = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skills)


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="qwen skills ü ")
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)

    def skill(self, root, directory, name, body="PRIVATE_SKILL_BODY_SENTINEL"):
        path = self.home / root / directory / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {name}\ndescription: >\n  Useful editing\n  instructions.\n---\n{body}\n")
        return path

    def test_metadata_only_and_codex_name_precedence(self):
        codex = self.skill(".codex/skills", "fix-slop", "fix-slop")
        self.skill(".claude/skills", "also-fix-slop", "fix-slop")
        result = skills.discover({}, home=self.home)
        self.assertEqual(result["skillPaths"], [str(codex.resolve())])
        self.assertEqual(result["skills"][0]["description"], "Useful editing instructions.\n")
        self.assertNotIn("PRIVATE_SKILL_BODY_SENTINEL", json.dumps(result))
        self.assertEqual(len(result["diagnostics"]), 1)

    def test_symlink_deduplication_and_cycle_termination(self):
        target = self.skill("shared", "writing", "writing")
        codex = self.home / ".codex/skills"
        claude = self.home / ".claude/skills"
        codex.mkdir(parents=True)
        claude.mkdir(parents=True)
        (codex / "writing").symlink_to(target.parent, target_is_directory=True)
        (claude / "writing").symlink_to(target.parent, target_is_directory=True)
        (codex / "cycle").symlink_to(codex, target_is_directory=True)
        result = skills.discover({}, home=self.home)
        self.assertEqual(result["skillPaths"], [str(target.resolve())])
        self.assertEqual(result["diagnostics"], [])

    def test_toggles_explicit_paths_and_invalid_skills(self):
        self.skill(".codex/skills", "writing", "writing")
        override = self.skill("custom", "override", "writing")
        invalid = self.skill(".claude/skills", "invalid", "invalid")
        invalid.write_text("---\nname: invalid\ndescription: [bad yaml\n---\nSECRET_BODY\n")
        result = skills.discover({"skills": {"codex": False, "additional_dirs": [str(override.parent)]}}, home=self.home)
        self.assertEqual(result["skillPaths"], [str(override.resolve())])
        self.assertNotIn("SECRET_BODY", json.dumps(result))
        self.assertEqual(len(result["diagnostics"]), 1)
        self.assertEqual(skills.discover({"skills": {"codex": False, "claude": False}}, home=self.home)["skillPaths"], [])

    def test_system_skills_and_only_user_installed_plugin_versions(self):
        system = self.skill(".codex/skills/.system", "builder", "builder")
        enabled = self.skill("plugin-active/skills", "review", "review")
        self.skill("plugin-old/skills", "obsolete", "obsolete")
        self.skill("plugin-disabled/skills", "disabled", "disabled")
        manifest = self.home / ".claude/plugins/installed_plugins.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"plugins": {
            "review@example": [{"scope": "user", "installPath": str(self.home / "plugin-active")}],
            "project@example": [{"scope": "project", "installPath": str(self.home / "plugin-old")}],
            "disabled@example": [{"scope": "user", "installPath": str(self.home / "plugin-disabled")}],
        }}))
        (self.home / ".claude/settings.json").write_text(json.dumps({"enabledPlugins": {"disabled@example": False}}))
        result = skills.discover({}, home=self.home)
        self.assertEqual(result["skillPaths"], [str(system.resolve()), str(enabled.resolve())])


if __name__ == "__main__":
    unittest.main()
