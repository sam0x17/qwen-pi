#!/usr/bin/env python3
"""Read and update the per-user Qwen Pi configuration."""
from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {
    "model": "qwen4-abliterated",
    "instances": 1,
    "idle_timeout_seconds": 900,
    "lightpanda": True,
    "system_prompt": "",
    "skills": {"codex": True, "claude": True, "additional_dirs": []},
}
GIB = 1024**3
OS_RESERVE_GIB = 16
INSTANCE_BUDGET_GIB = 64
MAX_INSTANCES = 16
MAX_PROMPT_BYTES = 1024**2
MAX_CONFIG_BYTES = 8 * MAX_PROMPT_BYTES


class SettingsError(ValueError):
    """An invalid setting or configuration file that can be corrected by the user."""


def settings_path(path=None):
    if path is not None:
        return Path(path).expanduser().absolute()
    directory = Path(os.environ.get("QWEN_PI_CONFIG_HOME", str(Path.home() / ".qwen-pi")))
    return directory.expanduser().absolute() / "settings.toml"


def read_catalog():
    catalog = json.loads((ROOT / "config/model-catalog.json").read_text())
    if catalog.get("version") != 1 or not isinstance(catalog.get("models"), list):
        raise SettingsError("Unsupported bundled model catalog")
    return catalog["models"]


def model_for(settings):
    for model in read_catalog():
        if model["id"] == settings["model"]:
            return model
    raise SettingsError(f"Unknown model: {settings['model']!r}")


def total_memory_bytes():
    try:
        if platform.system() == "Darwin":
            result = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"],
                                    check=True, capture_output=True, text=True, timeout=5)
            return int(result.stdout.strip())
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def max_instances(total_memory_bytes=None):
    if total_memory_bytes is None:
        return memory_capacity()["max_instances"]
    return max(1, min(MAX_INSTANCES, (total_memory_bytes // GIB - OS_RESERVE_GIB) // INSTANCE_BUDGET_GIB))


def memory_capacity():
    total = total_memory_bytes()
    return {
        "total_gib": round(total / GIB, 2) if total is not None else None,
        "os_reserve_gib": OS_RESERVE_GIB,
        "instance_budget_gib": INSTANCE_BUDGET_GIB,
        "max_instances": max_instances(total) if total is not None else 1,
    }


def _unknown_keys(values, allowed, prefix=""):
    unknown = set(values) - set(allowed)
    if unknown:
        names = ", ".join(prefix + str(key) for key in sorted(unknown))
        raise SettingsError(f"Unknown settings: {names}. No changes were written.")


def validate_settings(values, *, check_capacity=False):
    if not isinstance(values, dict):
        raise SettingsError("Settings must be a TOML table")
    _unknown_keys(values, DEFAULTS)
    result = copy.deepcopy(DEFAULTS)
    for key, value in values.items():
        if key == "skills":
            if not isinstance(value, dict):
                raise SettingsError("skills must be a table")
            _unknown_keys(value, DEFAULTS["skills"], "skills.")
            result["skills"].update(copy.deepcopy(value))
        else:
            result[key] = copy.deepcopy(value)
    if not isinstance(result["model"], str):
        raise SettingsError("model must be a catalog model ID")
    model_for(result)
    instances = result["instances"]
    if type(instances) is not int or not 1 <= instances <= MAX_INSTANCES:
        raise SettingsError(f"instances must be an integer between 1 and {MAX_INSTANCES}")
    timeout = result["idle_timeout_seconds"]
    if type(timeout) is not int or (timeout != 0 and not 60 <= timeout <= 365 * 24 * 60 * 60):
        raise SettingsError("idle_timeout_seconds must be 0 (disabled), or 60 through 31536000 seconds")
    for key in ("lightpanda",):
        if type(result[key]) is not bool:
            raise SettingsError(f"{key} must be true or false")
    prompt = result["system_prompt"]
    try:
        prompt_size = len(prompt.encode("utf-8")) if isinstance(prompt, str) else MAX_PROMPT_BYTES + 1
    except UnicodeEncodeError:
        raise SettingsError("system_prompt must contain valid Unicode text") from None
    if prompt_size > MAX_PROMPT_BYTES:
        raise SettingsError("system_prompt must be text of at most 1 MiB")
    skills = result["skills"]
    for key in ("codex", "claude"):
        if type(skills[key]) is not bool:
            raise SettingsError(f"skills.{key} must be true or false")
    directories = skills["additional_dirs"]
    if (not isinstance(directories, list)
            or any(not isinstance(path, str) or not path.strip() or "\x00" in path for path in directories)):
        raise SettingsError("skills.additional_dirs must be an array of nonempty directory paths")
    if any(not (Path(path).is_absolute() or path == "~" or path.startswith("~/")) for path in directories):
        raise SettingsError("skills.additional_dirs must use absolute paths or ~/ paths so they work in every project")
    try:
        if len(directories) > 256 or any(len(path.encode("utf-8")) > 4096 for path in directories):
            raise SettingsError("skills.additional_dirs allows at most 256 paths of at most 4096 bytes each")
    except UnicodeEncodeError:
        raise SettingsError("skills.additional_dirs must contain valid Unicode paths") from None
    if check_capacity:
        capacity = memory_capacity()
        if instances > capacity["max_instances"]:
            raise SettingsError(
                f"This machine supports at most {capacity['max_instances']} configured model instance(s): "
                f"each reserves {INSTANCE_BUDGET_GIB} GiB for weights and context, with "
                f"{OS_RESERVE_GIB} GiB reserved for macOS. No changes were written."
            )
    return result


def load_settings(path=None, *, check_capacity=False):
    filename = settings_path(path)
    try:
        raw = filename.read_bytes()
    except FileNotFoundError:
        return validate_settings({}, check_capacity=check_capacity)
    if len(raw) > MAX_CONFIG_BYTES:
        raise SettingsError(f"Configuration file is too large: {filename}")
    try:
        parsed = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SettingsError(f"Could not parse {filename}: {error}") from error
    return validate_settings(parsed, check_capacity=check_capacity)


@contextlib.contextmanager
def settings_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lockfile = path.with_name(".settings.lock")
    with os.fdopen(os.open(lockfile, os.O_RDWR | os.O_CREAT, 0o600), "a") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def render_toml(values):
    # JSON string escaping is a subset of TOML basic-string escaping except
    # JSON's optional slash escape, which json.dumps does not emit.
    def quoted(value):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")

    prompt = values["system_prompt"]
    lines = [
        "# Qwen Pi settings, shared by all projects and Pi sessions.",
        "# Edit this file or use /settings in Pi. Idle timeout 0 disables unloading.",
        f"model = {quoted(values['model'])}",
        f"instances = {values['instances']}",
        f"idle_timeout_seconds = {values['idle_timeout_seconds']}",
        f"lightpanda = {str(values['lightpanda']).lower()}",
        f"system_prompt = {quoted(prompt)}",
        "",
        "[skills]",
        f"codex = {str(values['skills']['codex']).lower()}",
        f"claude = {str(values['skills']['claude']).lower()}",
        f"additional_dirs = {quoted(values['skills']['additional_dirs'])}",
        "",
    ]
    return "\n".join(lines)


def _write_settings(path, values):
    descriptor, temporary = tempfile.mkstemp(prefix=".settings-", suffix=".toml", dir=path.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(render_toml(values))
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def init_settings(path=None):
    filename = settings_path(path)
    with settings_lock(filename):
        values = load_settings(filename)
        if not filename.exists():
            _write_settings(filename, values)
        return values


def read_settings(path=None, create=False):
    return init_settings(path) if create else load_settings(path)


def update_settings(changes, path=None):
    if not isinstance(changes, dict) or not changes:
        raise SettingsError("Changes must be a nonempty JSON object")
    filename = settings_path(path)
    with settings_lock(filename):
        values = load_settings(filename)
        for key, value in changes.items():
            if key == "skills" and isinstance(value, dict):
                _unknown_keys(value, DEFAULTS["skills"], "skills.")
                values["skills"].update(copy.deepcopy(value))
            elif key.startswith("skills."):
                subkey = key.removeprefix("skills.")
                _unknown_keys({subkey: value}, DEFAULTS["skills"], "skills.")
                values["skills"][subkey] = copy.deepcopy(value)
            else:
                _unknown_keys({key: value}, DEFAULTS)
                values[key] = copy.deepcopy(value)
        values = validate_settings(values, check_capacity=True)
        _write_settings(filename, values)
        return values


def describe_settings(path=None):
    values = load_settings(path)
    capacity = memory_capacity()
    warnings = []
    if values["instances"] > capacity["max_instances"]:
        warnings.append(f"Reduce instances to {capacity['max_instances']} before applying settings on this machine.")
    return {
        "settings": values,
        "path": str(settings_path(path)),
        "models": read_catalog(),
        "max_instances": capacity["max_instances"],
        "memory": capacity,
        "warnings": warnings,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, help="Use this settings file instead of the per-user default")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("get", "describe", "init", "validate", "catalog"):
        command = commands.add_parser(name)
        command.add_argument("--json", action="store_true", help="Print JSON (the default)")
    setting = commands.add_parser("set")
    setting.add_argument("key")
    setting.add_argument("value", help="A JSON value, including JSON quotes around text")
    multiple = commands.add_parser("set-many")
    multiple.add_argument("changes", help="A JSON object of keys and values, or - to read from standard input")
    args = parser.parse_args()
    if args.command == "get":
        result = load_settings(args.path)
    elif args.command == "describe":
        result = describe_settings(args.path)
    elif args.command == "init":
        result = init_settings(args.path)
    elif args.command == "validate":
        result = {"valid": True, "settings": load_settings(args.path, check_capacity=True), "path": str(settings_path(args.path))}
    elif args.command == "catalog":
        result = read_catalog()
    elif args.command == "set":
        result = update_settings({args.key: json.loads(args.value)}, args.path)
    else:
        if args.changes == "-":
            raw = sys.stdin.buffer.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise SettingsError("Standard input exceeds the 8 MiB settings input limit")
            try:
                changes = json.loads(raw.decode("utf-8"))
            except UnicodeDecodeError:
                raise SettingsError("Standard input must be valid UTF-8 JSON") from None
        else:
            changes = json.loads(args.changes)
        result = update_settings(changes, args.path)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, SettingsError, json.JSONDecodeError) as error:
        print(f"Settings error: {error}", file=sys.stderr)
        sys.exit(1)
