#!/usr/bin/env python3
"""Materialize this harness's isolated oMLX configuration and launch agent."""
import json
import os
import pathlib
import plistlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from instances import prepare
from settings import load_settings, model_for
RUNTIME = pathlib.Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", str(pathlib.Path.home() / ".local/share/qwen-pi"))))).expanduser().absolute()
LABEL = "dev.qwen-pi.omlx"
BASE = RUNTIME / "omlx"
for path in (BASE, RUNTIME / "logs", RUNTIME / "models", RUNTIME / "reports"):
    path.mkdir(parents=True, exist_ok=True)
settings = json.loads((ROOT / "config/omlx.json").read_text())
preferences = load_settings(check_capacity=True)
inventory = prepare(RUNTIME, preferences, model_for(preferences), root=ROOT)
settings["model"] = {"model_dirs": inventory["model_dirs"], "model_fallback": False}
settings["idle_timeout"] = {"idle_timeout_seconds": preferences["idle_timeout_seconds"] or None}
previous = BASE / "settings.json"
if previous.exists():
    old_auth = json.loads(previous.read_text()).get("auth", {})
    # Preserve local credentials and the user's authentication choices.
    settings.setdefault("auth", {}).update(old_auth)


def write_private(path, content):
    temporary = path.with_suffix(path.suffix + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w") as output:
            output.write(content)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    temporary.replace(path)


write_private(BASE / "settings.json", json.dumps(settings, indent=2) + "\n")
write_private(BASE / "model_settings.json", json.dumps(inventory["model_settings"], indent=2) + "\n")
agent = pathlib.Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
agent.parent.mkdir(parents=True, exist_ok=True)
plist = {
    "Label": LABEL,
    "ProgramArguments": [str(RUNTIME / "venv/bin/python"), str(ROOT / "scripts/serve.py"), "serve", "--base-path", str(BASE), "--model-dir", inventory["model_dirs"][0], "--no-hf-cache"],
    "WorkingDirectory": str(ROOT),
    "EnvironmentVariables": {"PATH": f"{RUNTIME}/venv/bin:{RUNTIME}/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin", "QWEN_PI_HOME": str(RUNTIME), "PYTHONUNBUFFERED": "1", "HF_HUB_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false"},
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},
    "ThrottleInterval": 20,
    "StandardOutPath": str(RUNTIME / "logs/server.stdout.log"),
    "StandardErrorPath": str(RUNTIME / "logs/server.stderr.log"),
    "ProcessType": "Interactive",
}
write_private(agent, plistlib.dumps(plist).decode())
print(f"Configured {BASE}")
print(f"Launch agent: {agent}")
