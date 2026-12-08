#!/usr/bin/env python3
"""Prepare independent oMLX engines and assign Pi processes to model slots."""
import argparse
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def runtime_path():
    return Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME",
                os.environ.get("HARNESS_RUNTIME_DIR", str(Path.home() / ".local/share/qwen-pi"))))).expanduser().absolute()


@contextlib.contextmanager
def locked(runtime):
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / ".instances.lock").open("a+") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def safe_name(value):
    return bool(value) and Path(value).name == value and value not in (".", "..")


def plan(runtime, config, model, *, root=ROOT):
    """Describe the desired engine inventory without changing the filesystem."""
    runtime = Path(runtime)
    count = config["instances"]
    if type(count) is not int or count < 1:
        raise ValueError("instances must be a positive integer")
    if not safe_name(model["id"]) or not safe_name(model["directory"]):
        raise ValueError("Invalid catalog model name")
    template = json.loads((Path(root) / "config/model-settings.json").read_text())
    defaults = next(iter(template["models"].values()))
    directory = runtime / "instances"
    entries = []
    settings = {"version": template["version"], "models": {}}
    for slot in range(1, count + 1):
        name = f"{model['id']}-instance-{slot}"
        alias = "local-qwen4" if slot == 1 else f"local-qwen4-{slot}"
        entries.append({"id": name, "alias": alias, "slot": slot, "model_id": model["id"], "path": str(directory / name)})
        options = copy.deepcopy(defaults)
        options.update({"model_alias": alias, "is_default": slot == 1, "is_pinned": False,
                        "ttl_seconds": None, "max_context_window": model["native_context"]})
        settings["models"][name] = options
    manifest = {"version": 1, "model": model["id"], "instances": entries}
    return {"model_dirs": [str(directory)], "model_settings": settings, **manifest}


def prepare(runtime, config, model, *, root=ROOT):
    """Create one discovery directory per independent engine, sharing disk weights.

    The caller must stop or confirm an idle service before changing its inventory.
    Each directory is separately registered by oMLX, which loads separate weights
    and applies its process-wide memory guard and native idle timeout.
    """
    runtime = Path(runtime)
    inventory = plan(runtime, config, model, root=root)
    source = runtime / "models" / model["directory"]
    if not (source / "config.json").is_file():
        raise ValueError(f"Selected model is not downloaded: {model['name']}. Run qwen-pi setup or apply settings first.")
    directory = runtime / "instances"
    manifest_path = runtime / "instance-manifest.json"
    entries = inventory["instances"]
    manifest = {key: inventory[key] for key in ("version", "model", "instances")}
    with locked(runtime):
        previous = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"instances": []}
        directory.mkdir(parents=True, exist_ok=True)
        wanted = {entry["id"] for entry in entries}
        # Check every destination before changing anything. Never replace a real
        # model directory, and only remove links recorded in our old manifest.
        for entry in entries:
            path = directory / entry["id"]
            if path.exists() and not path.is_symlink():
                raise ValueError(f"Refusing to replace an unmanaged instance directory: {path}")
        for entry in previous.get("instances", []):
            name = entry.get("id", "")
            if not safe_name(name):
                raise ValueError("Invalid instance manifest")
            old = directory / name
            if name not in wanted and old.exists() and not old.is_symlink():
                raise ValueError(f"Refusing to remove an unmanaged instance directory: {old}")
        for entry in entries:
            path = directory / entry["id"]
            if path.is_symlink() and path.resolve() == source.resolve():
                continue
            temporary = directory / (entry["id"] + ".new")
            temporary.unlink(missing_ok=True)
            temporary.symlink_to(source.resolve(), target_is_directory=True)
            temporary.replace(path)
        for entry in previous.get("instances", []):
            if entry["id"] not in wanted:
                (directory / entry["id"]).unlink(missing_ok=True)
        write_json(manifest_path, manifest)
    return inventory


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def choose_slot(runtime, pid, *, is_alive=alive):
    """Keep a process on one slot; balance new processes across live leases."""
    if type(pid) is not int or pid <= 0:
        raise ValueError("A positive Pi process ID is required")
    runtime = Path(runtime)
    with locked(runtime):
        manifest = json.loads((runtime / "instance-manifest.json").read_text())
        aliases = [entry["alias"] for entry in manifest["instances"]]
        if not aliases:
            raise ValueError("No configured model instances; run qwen-pi setup")
        path = runtime / "instance-leases.json"
        old = json.loads(path.read_text()) if path.exists() else {}
        leases = {key: alias for key, alias in old.items()
                  if key.isdecimal() and int(key) > 0 and alias in aliases and is_alive(int(key))}
        key = str(pid)
        if key not in leases:
            counts = {alias: sum(value == alias for value in leases.values()) for alias in aliases}
            leases[key] = min(aliases, key=counts.get)
        write_json(path, leases)
        return leases[key]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("choose", "list"))
    parser.add_argument("--pid", type=int)
    args = parser.parse_args()
    runtime = runtime_path()
    if args.command == "choose":
        if args.pid is None:
            parser.error("choose requires --pid with the Pi process ID")
        print(choose_slot(runtime, args.pid))
    else:
        print((runtime / "instance-manifest.json").read_text(), end="")


if __name__ == "__main__":
    main()
