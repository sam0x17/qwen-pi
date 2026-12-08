#!/usr/bin/env python3
"""Apply the tracked idle policy to the running local oMLX service."""
import json
import os
import pathlib
import urllib.error
import urllib.request
from settings import read_settings

ROOT = pathlib.Path(__file__).resolve().parents[1]
seconds = read_settings()["idle_timeout_seconds"] or None
if seconds is not None and (type(seconds) is not int or seconds < 60):
    raise SystemExit("Idle timeout must be null or an integer of at least 60 seconds.")

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
headers = {"Content-Type": "application/json"}
runtime = pathlib.Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", str(pathlib.Path.home() / ".local/share/qwen-pi"))))).expanduser()
runtime_settings = runtime / "omlx/settings.json"
if runtime_settings.exists():
    key = json.loads(runtime_settings.read_text()).get("auth", {}).get("api_key")
    if key:
        headers["Authorization"] = f"Bearer {key}"
request = urllib.request.Request(
    "http://127.0.0.1:8000/admin/api/global-settings",
    data=json.dumps({"idle_timeout_seconds": seconds}).encode(),
    headers=headers,
    method="POST",
)
try:
    with opener.open(request, timeout=15) as response:
        result = json.load(response)
except urllib.error.URLError as error:
    raise SystemExit(f"Could not apply the idle policy to local oMLX: {error}") from error
if "idle_timeout_seconds" not in result.get("runtime_applied", []):
    raise SystemExit("oMLX did not confirm applying the idle timeout.")
print(json.dumps({"idle_timeout_seconds": seconds, "applied_live": True}))
