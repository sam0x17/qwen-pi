#!/usr/bin/env python3
"""Install one consistent settings snapshot and record it only after success."""
import contextlib
import fcntl
import os
from pathlib import Path
import subprocess
import sys

from instances import runtime_path, write_json
from settings import load_settings, settings_lock, settings_path

ROOT = Path(__file__).resolve().parents[1]


@contextlib.contextmanager
def operation_lock(runtime):
    # The Rust setup command keeps this lock while its child runs. Direct
    # invocation of setup.sh needs the same protection without locking twice.
    if os.environ.get("QWEN_PI_OPERATION_LOCK") == "1":
        yield
        return
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / ".setup.lock").open("a+") as lock:
        os.fchmod(lock.fileno(), 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another setup or settings application is running; retry when it finishes.") from None
        yield


def setup():
    runtime = runtime_path()
    with operation_lock(runtime), settings_lock(settings_path()):
        snapshot = load_settings(check_capacity=True)
        env = {**os.environ, "QWEN_PI_OPERATION_LOCK": "1"}
        python = runtime / "venv/bin/python"

        def run(script, *args, python_script=False):
            executable = python if python_script else Path("/bin/bash")
            subprocess.run([str(executable), str(ROOT / script), *args], check=True, env=env)

        run("scripts/start-server.sh", "--check-idle")
        run("scripts/install-tools.sh")
        # Shared packages must not change underneath a running model server.
        # Stop repeats the idle check immediately before unloading it.
        run("scripts/stop-server.sh")
        subprocess.run([str(runtime / "bin/uv"), "pip", "install", "--python", str(python),
                        "-r", str(ROOT / "config/python-requirements.txt")], check=True, env=env)
        run("scripts/download-model.py", python_script=True)
        run("pi/setup.sh")
        run("scripts/start-server.sh", "--reconfigure")
        # Do not spawn apply-settings --record while holding the settings lock.
        # This snapshot describes what every child read during this transaction.
        write_json(runtime / "applied-settings.json", snapshot)
        return snapshot


if __name__ == "__main__":
    try:
        setup()
        print("Ready. Run qwen-pi from your project's directory.")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Setup failed: {error}. Correct the error above and run qwen-pi setup again.") from error
