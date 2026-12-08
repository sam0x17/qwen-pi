#!/usr/bin/env python3
"""Discover installed skills without adding their instruction bodies to prompts."""
import argparse
import json
from pathlib import Path
import sys

MAX_DEPTH = 6
MAX_DIRECTORIES = 1024
MAX_SKILLS = 512
MAX_FRONTMATTER_BYTES = 128 * 1024
SKIP_DIRECTORIES = {"node_modules", "target", "venv", "__pycache__"}


def metadata(path):
    """Read only YAML frontmatter; Pi loads the skill's instructions on demand."""
    import yaml

    with path.open(encoding="utf-8-sig") as source:
        if source.readline().strip() != "---":
            raise ValueError("missing YAML frontmatter")
        header = []
        size = 0
        for line in source:
            size += len(line.encode("utf-8"))
            if size > MAX_FRONTMATTER_BYTES:
                raise ValueError("frontmatter exceeds the size limit")
            if line.strip() in ("---", "..."):
                break
            header.append(line)
        else:
            raise ValueError("unclosed YAML frontmatter")
    try:
        value = yaml.safe_load("".join(header))
    except yaml.YAMLError:
        raise ValueError("invalid YAML frontmatter") from None
    if not isinstance(value, dict):
        raise ValueError("frontmatter must be a mapping")
    name = value.get("name") or path.parent.name
    description = value.get("description")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("skill name is missing")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("skill description is missing")
    return {
        "name": name,
        "description": description,
        "path": str(path.resolve()),
        "disableModelInvocation": value.get("disable-model-invocation") is True,
    }


def roots_for(settings, home):
    """Explicit paths win, followed by Codex, Claude, and user Claude plugins."""
    options = settings.get("skills", {})
    roots = [("additional", Path(value).expanduser()) for value in options.get("additional_dirs", [])]
    if options.get("codex", True):
        roots.append(("codex", home / ".codex/skills"))
    if options.get("claude", True):
        roots.append(("claude", home / ".claude/skills"))
        # Read the installed manifest, not the plugin cache: a cache may contain
        # old or disabled versions, or many unrelated packages.
        manifest = home / ".claude/plugins/installed_plugins.json"
        if manifest.is_file():
            try:
                preferences = home / ".claude/settings.json"
                enabled = json.loads(preferences.read_text()).get("enabledPlugins", {}) if preferences.is_file() else {}
                if not isinstance(enabled, dict):
                    enabled = {}
                plugins = json.loads(manifest.read_text()).get("plugins", {})
                if isinstance(plugins, dict):
                    for name in sorted(plugins):
                        if enabled.get(name) is False:
                            continue
                        entries = plugins[name]
                        if not isinstance(entries, list):
                            continue
                        for entry in entries:
                            if isinstance(entry, dict) and entry.get("scope") == "user" and isinstance(entry.get("installPath"), str):
                                roots.append(("claude-plugin", Path(entry["installPath"]) / "skills"))
            except (OSError, ValueError, TypeError):
                pass
    return roots


def discover(settings, *, home=None):
    home = Path.home() if home is None else Path(home)
    found = []
    diagnostics = []
    seen_directories = set()
    seen_files = set()
    names = {}

    def warn(path, message):
        diagnostics.append({"path": str(path), "message": message})

    def add(path, source):
        try:
            real_path = path.resolve(strict=True)
            if real_path in seen_files:
                return
            entry = metadata(path)
            seen_files.add(real_path)
            if entry["name"] in names:
                warn(path, f"Duplicate skill name {entry['name']!r}; using {names[entry['name']]}")
                return
            entry["source"] = source
            names[entry["name"]] = entry["path"]
            found.append(entry)
        except (OSError, UnicodeError, ValueError, RuntimeError) as error:
            warn(path, str(error))

    def visit(path, source, depth=0):
        try:
            if path.is_file():
                if path.name == "SKILL.md":
                    add(path, source)
                return
            if not path.is_dir():
                return
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen_directories:
                return
            if len(seen_directories) >= MAX_DIRECTORIES or len(found) >= MAX_SKILLS:
                warn(path, "Skill discovery limit reached; use more specific skill directories")
                return
            seen_directories.add(identity)
            skill = path / "SKILL.md"
            if skill.is_file():
                add(skill, source)
                return
            if depth >= MAX_DEPTH:
                return
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                if len(seen_directories) >= MAX_DIRECTORIES or len(found) >= MAX_SKILLS:
                    warn(path, "Skill discovery limit reached; use more specific skill directories")
                    break
                if (child.name.startswith(".") and child.name != ".system") or child.name in SKIP_DIRECTORIES:
                    continue
                visit(child, source, depth + 1)
        except (OSError, RuntimeError) as error:
            warn(path, str(error))

    for source, root in roots_for(settings, home):
        visit(root, source)
    return {"skillPaths": [entry["path"] for entry in found], "skills": found, "diagnostics": diagnostics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print machine-readable paths and metadata")
    parser.add_argument("--settings", type=Path, help="Read a specific global settings file")
    args = parser.parse_args()
    from settings import load_settings

    result = discover(load_settings(args.settings))
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for skill in result["skills"]:
            print(f"{skill['name']} [{skill['source']}] {skill['path']}")
        print(f"{len(result['skills'])} skills available. Only names and descriptions enter the initial prompt.")
        for diagnostic in result["diagnostics"]:
            print(f"{diagnostic['path']}: {diagnostic['message']}", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
