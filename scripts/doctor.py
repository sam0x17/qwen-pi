#!/usr/bin/env python3
"""Check the installed Qwen Pi runtime without starting oMLX or running inference."""
import hashlib
import json
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
LABEL = "dev.qwen-pi.omlx"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(arguments, env, timeout=15):
    result = subprocess.run(arguments, env=env, capture_output=True, text=True, timeout=timeout)
    require(result.returncode == 0, f"{pathlib.Path(arguments[0]).name} exited with status {result.returncode}; run qwen-pi setup to repair the installation")
    return result.stdout.strip()


def version_number(output):
    match = re.search(r"(?<!\d)\d+\.\d+\.\d+(?!\d)", output)
    require(match is not None, "Command did not report a version")
    return match.group()


def check_health(health, managed_pid):
    require(health.get("status") == "healthy", "oMLX is not ready")
    require(health.get("pid") == managed_pid, "Port 8000 belongs to a different process than the qwen-pi service")
    # Lazy loading is intentional: zero loaded models is a healthy idle state.
    return {"pid": managed_pid, "loaded_models": health.get("engine_pool", {}).get("loaded_count", 0)}


def check_mcp(data, expected_tools):
    require(not data.get("errors"), "Pi reported MCP connection errors")
    matches = [server for server in data.get("servers", []) if server.get("name") == "lightpanda"]
    require(len(matches) == 1, "Pi did not find exactly one Lightpanda server")
    server = matches[0]
    require(server.get("enabled") and server.get("state") == "connected", "Lightpanda did not connect")
    tools = set(server.get("tools", []))
    require(tools == set(expected_tools), "Lightpanda's available tools differ from the pinned configuration")
    return {"connected": True, "tools": len(tools)}


def diagnose(root, runtime, home):
    sys.path.insert(0, str(root / "scripts"))
    from settings import model_for, read_settings
    from instances import plan

    report = {"runtime": str(runtime), "checks": [], "passed": False}
    env = {**os.environ, "QWEN_PI_HOME": str(runtime), "QWEN4_HARNESS_HOME": str(runtime),
           "LIGHTPANDA_DISABLE_TELEMETRY": "true", "LIGHTPANDA_DISABLE_CORE_DUMP": "1"}
    env["PATH"] = os.pathsep.join([str(runtime / "bin"), str(runtime / "pi/bin"),
                                   "/opt/homebrew/opt/node@24/bin", "/opt/homebrew/bin",
                                   env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")])

    def check(name, action):
        try:
            detail = action()
            report["checks"].append({"name": name, "passed": True, "detail": detail})
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
            # Never print subprocess stderr, full admin responses, or credentials.
            report["checks"].append({"name": name, "passed": False, "error": str(error)})

    user_settings = read_settings()
    model = model_for(user_settings)
    inventory = plan(runtime, user_settings, model, root=root)
    backend = json.loads((root / "config/model.json").read_text())
    browser = json.loads((root / "config/browser.json").read_text())
    pi_version = (root / "config/pi-version.txt").read_text().strip()
    expected_idle = user_settings["idle_timeout_seconds"] or None

    def binary_version(name, binary, argument="--version", expected=None):
        output = run([str(binary), argument], env)
        value = version_number(output)
        require(expected is None or value == expected, f"{name} version differs from the pinned {expected}")
        if name == "Node.js":
            require(int(value.split(".")[0]) >= 24, "Node.js 24 or newer is required")
        return {"version": value}

    for name, binary in (("fd", runtime / "pi/bin/fd"), ("ripgrep", runtime / "pi/bin/rg"), ("Node.js", runtime / "bin/node")):
        check(name, lambda name=name, binary=binary: binary_version(name, binary))
    pi = pathlib.Path(env.get("PI_BIN", str(pathlib.Path(env.get("PI_INSTALL_PREFIX", str(runtime / "tools/pi"))) / "bin/pi")))
    check("Pi", lambda: binary_version("Pi", pi, expected=pi_version))

    def check_browser():
        binary = runtime / "bin/lightpanda"
        version = binary_version("Lightpanda", binary, "version", browser["version"])
        digest = hashlib.sha256()
        with binary.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        require(digest.hexdigest() == browser["sha256"], "Lightpanda's checksum differs from the pinned release")
        return version

    if user_settings["lightpanda"]:
        check("Lightpanda", check_browser)
    else:
        report["checks"].append({"name": "Lightpanda", "passed": True,
                                 "detail": {"skipped": True, "reason": "Disabled in global settings"}})

    def check_python():
        version = run([str(runtime / "venv/bin/python"), "-c",
                       "import importlib.metadata,sys; print('.'.join(map(str,sys.version_info[:2]))); print(importlib.metadata.version('omlx'))"], env).splitlines()
        require(version == ["3.13", backend["omlx_version"]], "Python or oMLX version differs from the pinned environment")
        return {"python": version[0], "omlx": version[1]}

    check("Python and oMLX", check_python)

    def check_model():
        directory = runtime / "models" / model["directory"]
        require((directory / "config.json").is_file(), "Model configuration is missing; run qwen-pi setup")
        index_path = directory / "model.safetensors.index.json"
        if index_path.exists():
            index = json.loads(index_path.read_text())
            shards = set(index["weight_map"].values())
        else:
            shards = {"model.safetensors"}
        require(shards and all((directory / name).is_file() and (directory / name).stat().st_size > 0 for name in shards), "Model weights are incomplete; run qwen-pi setup")
        return {"model": model["alias"], "weight_files": len(shards)}

    check("Model files", check_model)

    def check_instances():
        manifest = json.loads((runtime / "instance-manifest.json").read_text())
        require(manifest.get("model") == model["id"], "The installed model differs from global settings; apply settings first")
        expected = {(entry["id"], entry["alias"]) for entry in inventory["instances"]}
        actual = {(entry.get("id"), entry.get("alias")) for entry in manifest.get("instances", [])}
        require(actual == expected, "The installed instance count differs from global settings; apply settings first")
        source = (runtime / "models" / model["directory"]).resolve()
        require(all(pathlib.Path(entry["path"]).resolve() == source for entry in inventory["instances"]),
                "A model instance does not point to the selected weights; apply settings first")
        return {"model": model["id"], "instances": len(expected)}

    check("Model instances", check_instances)

    def check_pi_config():
        settings = json.loads((runtime / "pi/settings.json").read_text())
        require(settings.get("compaction", {}).get("enabled") is True, "Automatic compaction is disabled")
        require((runtime / "pi/extensions/local-context.ts").is_file() and
                (runtime / "pi/extensions/compaction-core.mjs").is_file(), "Compaction extension files are missing")
        require("./extensions/local-context.ts" in settings.get("extensions", []), "Local compaction extension is not enabled")
        return {"automatic_compaction": True}

    check("Pi configuration", check_pi_config)

    headers = {}
    settings_path = runtime / "omlx/settings.json"
    if settings_path.exists():
        key = json.loads(settings_path.read_text()).get("auth", {}).get("api_key")
        if key:
            headers["Authorization"] = f"Bearer {key}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read_api(path):
        request = urllib.request.Request("http://127.0.0.1:8000" + path, headers=headers)
        with opener.open(request, timeout=5) as response:
            return json.load(response)

    def check_service():
        plist_path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
        require(plist_path.is_file(), "Login service is missing; run qwen-pi setup")
        plist = plistlib.loads(plist_path.read_bytes())
        arguments = plist.get("ProgramArguments", [])
        require(len(arguments) > 1 and pathlib.Path(arguments[1]).resolve() == (root / "scripts/serve.py").resolve(),
                "Login service points to another app version; run qwen-pi setup")
        require(plist.get("Label") == LABEL and plist.get("RunAtLoad") is True, "Login service configuration is incomplete")
        result = subprocess.run(["/bin/launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
                                env=env, capture_output=True, text=True, timeout=15)
        require(result.returncode == 0, "The login service is stopped; run qwen-pi start")
        output = result.stdout
        pid = re.search(r"^\s*pid = (\d+)\s*$", output, re.MULTILINE)
        require(pid is not None, "The login service is stopped; run qwen-pi start")
        return check_health(read_api("/health"), int(pid.group(1)))

    check("Managed service", check_service)

    def check_api():
        models = read_api("/v1/models")
        expected = {entry["alias"] for entry in inventory["instances"]}
        advertised = {item.get("id") for item in models.get("data", [])}
        require(expected <= advertised, "oMLX does not advertise all configured model instances")
        settings = read_api("/admin/api/global-settings")
        idle = settings.get("idle_timeout", {}).get("idle_timeout_seconds")
        require(idle == expected_idle, "The live idle timeout differs from the configured policy; run qwen-pi start")
        return {"models": sorted(expected), "idle_timeout_seconds": idle}

    check("Model API and idle policy", check_api)
    if user_settings["lightpanda"]:
        check("Lightpanda MCP", lambda: check_mcp(json.loads(run(
            [str(root / "pi/launch.sh"), "mcp", "list", "--json"], env, timeout=90)), browser["tools"]))
    else:
        def check_disabled_browser():
            mcp = json.loads((runtime / "pi/mcp.json").read_text())
            require(mcp.get("mcpServers", {}).get("lightpanda", {}).get("enabled") is False,
                    "Lightpanda is still enabled in Pi; apply settings first")
            return {"skipped": True, "reason": "Disabled in global settings"}
        check("Lightpanda MCP", check_disabled_browser)
    report["passed"] = all(item["passed"] for item in report["checks"])
    return report


def main():
    home = pathlib.Path.home()
    runtime = pathlib.Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME", os.environ.get("HARNESS_RUNTIME_DIR", str(home / ".local/share/qwen-pi"))))).expanduser()
    report = diagnose(ROOT, runtime, home)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
