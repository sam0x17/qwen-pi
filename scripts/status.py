#!/usr/bin/env python3
"""Print non-secret service, model and memory status."""
import json
import pathlib
import os
import subprocess
import urllib.request

runtime = pathlib.Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", str(pathlib.Path.home() / ".local/share/qwen-pi"))))).expanduser()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
headers = {}
runtime_settings = runtime / "omlx/settings.json"
if runtime_settings.exists():
    key = json.loads(runtime_settings.read_text()).get("auth", {}).get("api_key")
    if key:
        headers["Authorization"] = f"Bearer {key}"


def read_json(path):
    request = urllib.request.Request("http://127.0.0.1:8000" + path, headers=headers)
    with opener.open(request, timeout=5) as response:
        return json.load(response)


report = {"runtime": str(runtime), "service": "dev.qwen-pi.omlx"}
for name, path in (("health", "/health"), ("models", "/v1/models")):
    try:
        report[name] = read_json(path)
    except Exception as error:
        report[name] = {"error": str(error)}

# Admin responses can contain credentials or request details. Copy only the
# lifecycle and memory fields; polling these endpoints does not reset idle time.
report["lifecycle"] = {}
try:
    settings = read_json("/admin/api/global-settings")
    report["lifecycle"]["idle_timeout_seconds"] = settings.get("idle_timeout", {}).get("idle_timeout_seconds")
except Exception as error:
    report["lifecycle"]["settings_error"] = str(error)
try:
    activity = read_json("/admin/api/activity")["active_models"]
    report["lifecycle"]["models"] = [
        {
            "id": model["id"],
            "state": "loading" if model.get("is_loading") else "loaded",
            **{key: model.get(key) for key in (
                "pinned", "active_requests", "waiting_requests",
                "idle_seconds", "ttl_remaining_seconds",
            )},
        }
        for model in activity["models"]
    ]
    report["lifecycle"]["active_requests"] = activity["total_active_requests"]
    report["lifecycle"]["waiting_requests"] = activity["total_waiting_requests"]
    pressure = activity.get("memory_pressure", {})
    # With the memory guard disabled oMLX reports estimated model size instead.
    # Do not label that estimate as the process's physical footprint.
    footprint = pressure.get("current_bytes") if pressure.get("enabled") else None
    report["process_memory"] = {
        "physical_footprint_bytes": footprint,
        "physical_footprint_gib": round(footprint / 1024**3, 2) if footprint is not None else None,
        "memory_guard_enabled": pressure.get("enabled", False),
    }
except Exception as error:
    report["lifecycle"]["activity_error"] = str(error)

settings_file = runtime / "pi/settings.json"
if settings_file.exists():
    report["compaction"] = json.loads(settings_file.read_text()).get("compaction")
report["swap"] = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout.strip()
print(json.dumps(report, indent=2))
