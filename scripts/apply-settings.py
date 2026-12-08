#!/usr/bin/env python3
"""Apply the shared settings without interrupting another agent's model request."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

from instances import runtime_path, write_json
from settings import load_settings, read_settings, settings_lock, settings_path

ROOT = Path(__file__).resolve().parents[1]


def needs_reconfigure(previous, current):
    return previous is None or any(previous.get(key) != current[key] for key in ("model", "instances"))


@contextlib.contextmanager
def install_lock(runtime):
    with (runtime / ".setup.lock").open("a+") as lock:
        os.fchmod(lock.fileno(), 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("Another setup or settings application is running; retry when it finishes") from None
        yield


def apply():
    runtime = runtime_path()
    runtime.mkdir(parents=True, exist_ok=True)
    with install_lock(runtime):
        read_settings(create=True)
        return apply_locked(runtime)


def apply_locked(runtime):
    state_path = runtime / "applied-settings.json"
    operation_env = {**os.environ, "QWEN_PI_OPERATION_LOCK": "1"}
    with (runtime / ".apply-settings.lock").open("a+") as lock, settings_lock(settings_path()):
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = load_settings(check_capacity=True)
        previous = json.loads(state_path.read_text()) if state_path.exists() else None
        if previous == current:
            return {"applied": True, "deferred": False, "reloadRequired": False, "message": "Shared settings are already applied."}

        def run(script, *args, python=False):
            executable = runtime / "venv/bin/python" if python else Path("/bin/bash")
            subprocess.run([str(executable), str(ROOT / script), *args], check=True, stdout=sys.stderr, env=operation_env)

        structural = needs_reconfigure(previous, current)
        if structural:
            guard = subprocess.run(["/bin/bash", str(ROOT / "scripts/start-server.sh"), "--check-idle"],
                                   capture_output=True, text=True, env=operation_env)
            if guard.returncode:
                return {"applied": False, "deferred": True, "reloadRequired": False,
                        "message": "Model changes are saved. Apply again when all model requests have finished. " + guard.stderr.strip()}
            # Keep the existing service available while new weights download.
            # Stop checks again after the download, before changing the inventory.
            run("scripts/download-model.py", python=True)
            run("scripts/stop-server.sh")
        run("pi/setup.sh")
        run("scripts/start-server.sh", *(["--reconfigure"] if structural else []))
        write_json(state_path, current)
        return {"applied": True, "deferred": False, "reloadRequired": True,
                "message": "Shared settings applied. Reload Pi to refresh model, browser, and skill menus."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Return a machine-readable result")
    parser.add_argument("--quiet", action="store_true", help="Suppress success output; show failures on stderr")
    args = parser.parse_args()
    try:
        result = apply()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result = {"applied": False, "deferred": False, "reloadRequired": False,
                  "message": f"Settings were saved but could not be applied: {error}. Retry Apply changes or qwen-pi setup."}
    if args.quiet:
        if not result["applied"]:
            print(result["message"], file=sys.stderr)
    else:
        print(json.dumps(result) if args.json else result["message"])
    return 0 if result["applied"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
