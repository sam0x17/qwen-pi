#!/usr/bin/env python3
"""Manage only this user's Qwen Pi launchd service, with an idle check on updates."""
import argparse
import fcntl
import json
import os
import pathlib
import plistlib
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUNTIME = pathlib.Path(os.environ.get("QWEN_PI_HOME", os.environ.get(
    "QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", str(pathlib.Path.home() / ".local/share/qwen-pi"))
))).expanduser().absolute()
LABEL = "dev.qwen-pi.omlx"
LEGACY_LABEL = "com.sam.qwen4-abliterated-harness"
DOMAIN = f"gui/{os.getuid()}"
AGENTS = pathlib.Path.home() / "Library/LaunchAgents"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def require_no_operation():
    if os.environ.get("QWEN_PI_OPERATION_LOCK") == "1":
        return
    path = RUNTIME / ".setup.lock"
    if not path.exists():
        return
    with path.open("r") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Qwen Pi setup or settings application is running. Retry this command when it finishes.") from None


def api(path):
    headers = {}
    settings_path = RUNTIME / "omlx/settings.json"
    if settings_path.exists():
        key = json.loads(settings_path.read_text()).get("auth", {}).get("api_key")
        if key:
            headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request("http://127.0.0.1:8000" + path, headers=headers)
    with OPENER.open(request, timeout=5) as response:
        return json.load(response)


def owned_plist(label):
    path = AGENTS / f"{label}.plist"
    if not path.exists():
        raise RuntimeError(f"Cannot verify ownership of launchd service {label}: its plist is missing.")
    data = plistlib.loads(path.read_bytes())
    arguments = data.get("ProgramArguments", [])
    try:
        base_path = arguments[arguments.index("--base-path") + 1]
        model_dir = arguments[arguments.index("--model-dir") + 1]
    except (ValueError, IndexError):
        raise RuntimeError(f"Refusing to modify unrelated launchd service {label}.") from None
    if (data.get("Label") != label
            or pathlib.Path(base_path).resolve() != (RUNTIME / "omlx").resolve()
            or pathlib.Path(model_dir).resolve() not in {
                (RUNTIME / "models").resolve(), (RUNTIME / "instances").resolve()}
            or not any(pathlib.Path(arg).name == "serve.py" for arg in arguments)):
        raise RuntimeError(f"Refusing to modify launchd service {label} for a different runtime.")
    return path


def job(label):
    result = subprocess.run(["launchctl", "print", f"{DOMAIN}/{label}"], capture_output=True, text=True)
    if result.returncode:
        return None
    owned_plist(label)
    match = re.search(r"^\s*pid = (\d+)\s*$", result.stdout, re.MULTILINE)
    # launchctl's output includes inherited environment values. Never print it.
    return {"label": label, "pid": int(match.group(1)) if match else None}


def jobs():
    return [entry for label in (LABEL, LEGACY_LABEL) if (entry := job(label)) is not None]


def port_busy():
    with socket.socket() as connection:
        connection.settimeout(0.5)
        return connection.connect_ex(("127.0.0.1", 8000)) == 0


def require_idle(entries):
    running = {entry["pid"] for entry in entries if entry["pid"] is not None}
    if not running:
        if port_busy():
            raise RuntimeError("Port 8000 is occupied by a server outside this Qwen Pi runtime.")
        return
    try:
        health = api("/health")
        status = api("/api/status")
    except Exception as error:
        raise RuntimeError("Cannot confirm the running service is idle; retry when it is healthy, or use qwen-pi stop --force to stop it explicitly.") from error
    if health.get("pid") not in running:
        raise RuntimeError("Port 8000 belongs to a different process; refusing to stop or replace it.")
    if not all(key in status for key in ("active_requests", "waiting_requests", "models_loading")):
        raise RuntimeError("oMLX returned incomplete request status; refusing to replace the service.")
    if status.get("active_requests", 0) or status.get("waiting_requests", 0) or status.get("models_loading", 0):
        raise RuntimeError("Qwen Pi is processing a request or loading a model. Retry setup after it finishes.")


def bootout(entries):
    for entry in entries:
        result = subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{entry['label']}"], capture_output=True, text=True)
        if result.returncode and job(entry["label"]) is not None:
            raise RuntimeError(f"Could not stop launchd service {entry['label']}: {result.stderr.strip()}")
    deadline = time.monotonic() + 60
    while any(job(entry["label"]) is not None for entry in entries) or (entries and port_busy()):
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for the Qwen Pi service to stop.")
        time.sleep(0.5)


def start(reconfigure=False):
    require_no_operation()
    entries = jobs()
    if reconfigure:
        require_idle(entries)
        bootout(entries)
        legacy = AGENTS / f"{LEGACY_LABEL}.plist"
        if legacy.exists():
            owned_plist(LEGACY_LABEL).unlink()
        entries = []
    elif any(entry["label"] == LEGACY_LABEL for entry in entries):
        raise RuntimeError("The previous qwen4-pi service is running. Run qwen-pi setup to migrate it.")
    if not entries:
        if port_busy():
            raise RuntimeError("Port 8000 is occupied by another server; stop it before starting Qwen Pi.")
        subprocess.run([sys.executable, str(ROOT / "scripts/configure.py")], check=True)
        result = subprocess.run(["launchctl", "bootstrap", DOMAIN, str(AGENTS / f"{LABEL}.plist")], capture_output=True, text=True)
        if result.returncode and job(LABEL) is None:
            raise RuntimeError(f"Could not start Qwen Pi in your macOS login session: {result.stderr.strip()}")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            current = job(LABEL)
            health = api("/health")
            models = api("/v1/models")
            if (current and current["pid"] == health.get("pid")
                    and health.get("status") == "healthy"
                    and expected_aliases().issubset({model.get("id") for model in models.get("data", [])})):
                subprocess.run([sys.executable, str(ROOT / "scripts/apply-lifecycle.py")], check=True, stdout=subprocess.DEVNULL)
                return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1)
    raise RuntimeError(f"oMLX did not become healthy; inspect {RUNTIME / 'logs/server.stderr.log'}.")


def expected_aliases():
    path = RUNTIME / "instance-manifest.json"
    if not path.exists():
        return {"local-qwen4"}
    manifest = json.loads(path.read_text())
    return {entry["alias"] for entry in manifest["instances"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "reconfigure", "check-idle", "stop"))
    parser.add_argument("--force", action="store_true", help="stop even when a request is active or health cannot be checked")
    args = parser.parse_args()
    if args.force and args.action != "stop":
        parser.error("--force is only valid with stop")
    if args.action in ("start", "reconfigure"):
        start(reconfigure=args.action == "reconfigure")
    else:
        if args.action == "check-idle":
            require_no_operation()
        entries = jobs()
        if not args.force:
            require_idle(entries)
        if args.action == "stop":
            bootout(entries)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
