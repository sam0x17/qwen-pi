#!/usr/bin/env python3
"""Exercise native idle unloading and request-driven reloading, then restore policy."""
import argparse
import json
import pathlib
import time
import urllib.request

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=pathlib.Path, required=True)
args = parser.parse_args()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(path, body=None, timeout=15):
    request = urllib.request.Request(
        "http://127.0.0.1:8000" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def policy(seconds):
    result = api("/admin/api/global-settings", {"idle_timeout_seconds": seconds})
    assert "idle_timeout_seconds" in result["runtime_applied"], result


def snapshot():
    health = api("/health")
    activity = api("/admin/api/activity")["active_models"]
    pressure = activity["memory_pressure"]
    return {
        "pid": health["pid"],
        "healthy": health["status"] == "healthy",
        "loaded_count": health["engine_pool"]["loaded_count"],
        "physical_footprint_bytes": pressure["current_bytes"] if pressure["enabled"] else None,
        "active_requests": activity["total_active_requests"],
        "waiting_requests": activity["total_waiting_requests"],
    }


def infer():
    start = time.monotonic()
    result = api("/v1/chat/completions", {
        "model": "local-qwen4",
        "messages": [{"role": "user", "content": "Reply with exactly LIFECYCLE_READY"}],
        "max_tokens": 32,
        "temperature": 0,
        "reasoning_effort": "off",
        "stream": False,
    }, timeout=600)
    choice = result["choices"][0]
    assert choice["message"]["content"].strip() == "LIFECYCLE_READY", choice
    assert choice["finish_reason"] == "stop", choice
    return {"seconds": round(time.monotonic() - start, 2), "passed": True}


saved_timeout = api("/admin/api/global-settings")["idle_timeout"]["idle_timeout_seconds"]
report = {"passed": False, "test_idle_timeout_seconds": 60, "restored_idle_timeout_seconds": saved_timeout}
try:
    report["initial_request"] = infer()
    report["loaded"] = snapshot()
    assert report["loaded"]["loaded_count"] == 1
    policy(60)
    print("Waiting for native idle unloading (at least 60 seconds)...", flush=True)
    start = time.monotonic()
    while True:
        state = snapshot()
        if state["loaded_count"] == 0:
            report["unloaded"] = state
            break
        if time.monotonic() - start > 300:
            raise TimeoutError("Model did not become idle and unload within five minutes; another session may be using it.")
        time.sleep(3)
    report["idle_wait_seconds"] = round(time.monotonic() - start, 2)
    assert report["unloaded"]["healthy"]
    assert report["unloaded"]["pid"] == report["loaded"]["pid"]
    # With no model loaded the enforcer samples every 30 seconds.
    for _ in range(30):
        state = snapshot()
        if state["physical_footprint_bytes"] is not None and state["physical_footprint_bytes"] < 2 * 1024**3:
            break
        time.sleep(2)
    report["unloaded"] = state
    assert state["loaded_count"] == 0
    assert state["physical_footprint_bytes"] is not None and state["physical_footprint_bytes"] < 2 * 1024**3, state
    print("Model unloaded and memory released; checking automatic reload...", flush=True)
    policy(saved_timeout)
    report["reload_request"] = infer()
    report["reloaded"] = snapshot()
    assert report["reloaded"]["loaded_count"] == 1
    assert report["reloaded"]["pid"] == report["loaded"]["pid"]
    report["passed"] = True
except Exception as error:
    report["error"] = str(error)
    raise
finally:
    try:
        policy(saved_timeout)
        report["policy_restored"] = True
    except Exception as error:
        report["passed"] = False
        report["restore_error"] = str(error)
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2), flush=True)
