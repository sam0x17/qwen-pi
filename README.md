# qwen-pi

A local Qwen coding agent for Apple Silicon Macs, packaged as a Rust command-line tool. One setup command installs Pi, oMLX, the model, web browsing, and a macOS login service.

## Install

With Rust/Cargo and Apple's Command Line Tools installed:

```sh
cargo install --locked --git https://github.com/sam0x17/qwen-pi qwen-pi && qwen-pi setup
```

Run this as your normal macOS user in a logged-in desktop session. Setup installs Homebrew if needed; its installer may request your macOS password. It then installs Node.js 24, uv, Python 3.13, Pi, fd, ripgrep, oMLX, and Lightpanda. You do not need a repository checkout after installation.

Requirements:

- Apple Silicon, macOS 15 or newer, running native ARM64 tools.
- **128 GiB unified memory recommended** for the configured 1M context. Setup accepts 96 GiB, but long prompts may exceed memory on that configuration. Smaller machines are not supported by this model preset.
- About **80 GiB free disk** for a fresh installation. Each model variant downloads about 62.1 GB; keeping both uses about twice that space. The prefix cache can subsequently grow to another 64 GB.
- Internet access during setup. Model inference runs locally afterward.

The model download shows a single progress bar with bytes, percentage, speed, and ETA. Interrupted downloads resume when you rerun `qwen-pi setup`. Redirected output uses periodic progress lines.

This crate is not published on crates.io. `publish = false` prevents accidental publication. The author is [sam0x17](https://github.com/sam0x17).

## Use

From the project you want the agent to work on:

```sh
qwen-pi
```

Pi arguments pass through:

```sh
qwen-pi --thinking xhigh
qwen-pi -p "Explain this project"
qwen-pi mcp list --json
qwen-pi -- --help
```

In Pi, `/settings` opens the shared Qwen configuration and `/pi-settings` opens Pi's appearance and session preferences. `/thinking xhigh` selects maximum supported reasoning, and `/compact` summarizes the conversation immediately. High reasoning is the default. Setup preserves your chosen thinking level on subsequent runs.

Use `/rename My project` to name the current chat, or `/rename` to open a name prompt. The saved name appears in `/resume`; renaming preserves the conversation history.

Conversations are saved automatically. `/resume` opens the session picker, including conversations closed in an earlier Pi process. From the shell:

```sh
qwen-pi --resume
qwen-pi --continue
```

`--resume` opens the saved-session picker; `--continue` continues the most recent saved conversation for the current project directory. Closing Pi or unloading a model does not delete conversations. Resuming uses the current shared model configuration and retains the conversation history.

## Shared settings

`~/.qwen-pi/settings.toml` governs all qwen-pi projects and sessions for your user account. `/settings` edits this file through a model dropdown, instance selector, idle-timeout input, browser toggle, prompt editor, and skill-discovery controls. These are the defaults:

```toml
model = "qwen4-abliterated"
instances = 1
idle_timeout_seconds = 900
lightpanda = true
system_prompt = ""

[skills]
codex = true
claude = true
additional_dirs = []
```

The model dropdown contains the uncensored/abliterated Qwen4 variant and its standard counterpart. Both use the same 35B-A3B architecture and mixed 8-bit format; their exact revisions are pinned in [the model catalog](config/model-catalog.json). The uncensored variant is the default. Applying a model change downloads missing weights with the same resumable progress bar used during setup. Previously downloaded variants remain on disk for later switches.

The instance count controls how many independent model engines may load. Each engine gets a separate copy of the weights in unified memory; the downloaded weight files are shared on disk. New Pi processes are assigned across the available slots. Each slot loads on demand and unloads according to the idle timeout. More agents than slots share the available engines.

The instance selector reserves 64 GiB per copy plus 16 GiB for macOS. This permits **one instance on a 128 GiB Mac** and **three on a 256 GiB Mac**. Context caches and other applications share the remaining memory, and oMLX's memory guard remains active. The configured 1M context is a limit per conversation, not a promise that every engine can hold a full 1M context simultaneously.

Set `idle_timeout_seconds` to at least 60 seconds, or `0` to disable idle unloading. `lightpanda` enables web search and browsing by default. `system_prompt` appends your instructions to Pi's default system prompt; an empty string uses the default prompt without additions.

Choose **Save and apply changes** in `/settings` to persist changes and reload the current session's resources. If another model request is active, model or instance changes are deferred; apply again once those requests finish. Other open Pi sessions can use `/reload` to refresh their model, browser, and skill menus. Disabling Lightpanda also blocks subsequent browser calls in sessions that have not reloaded yet.

The shell provides the same configuration:

```sh
qwen-pi settings
qwen-pi settings set idle_timeout_seconds 300
qwen-pi settings set lightpanda false
qwen-pi settings set model '"qwen4-standard"'
qwen-pi settings apply
```

`settings` shows the current configuration, model choices, and RAM limit. `settings set KEY JSON_VALUE` saves a validated value; `settings apply` applies saved changes. `settings set-many -` reads a JSON object from standard input for multiple changes or long prompts. Direct TOML edits use the same apply command. The settings file is written atomically with owner-only permissions. `QWEN_PI_CONFIG_HOME` overrides its directory for testing or a separate user configuration.

### Global skills

Skill discovery is enabled for `~/.codex/skills`, `~/.claude/skills`, and enabled user-installed Claude plugin skills. `/settings` can toggle Codex and Claude discovery independently or add directories. Additional paths must be absolute or start with `~/` so they have the same meaning in every project.

Pi receives skill names and descriptions so it can select relevant skills automatically. Full `SKILL.md` instructions enter the conversation only when a skill is loaded. For example, an installed `fix-slop` skill becomes available for prose-editing tasks without adding its entire instruction document to every conversation. Existing skill files are used in place.

## Service

Service commands:

```sh
qwen-pi status
qwen-pi doctor
qwen-pi start
qwen-pi stop
qwen-pi restart
qwen-pi path
```

The login service starts at login and restarts after a crash. It loads a model on the first request, unloads it after **15 minutes idle by default**, and reloads on the next request. The shared settings control the timeout for every configured instance. Active model requests prevent idle unloading. Long-running tools can outlast the timeout; their next model call reloads normally. Closing Pi leaves the service available. `stop` and `restart` refuse to interrupt active requests; `qwen-pi stop --force` explicitly overrides that protection.

The loaded model uses about 58 GiB at idle. A measured unload reduced the server footprint to 0.6 GiB, and the next small request reloaded and answered in 7.6 seconds on an M5 Max. These times depend on the machine and disk cache.

The API and dashboard listen on loopback only: <http://127.0.0.1:8000/admin>.

## Included setup

| Component | Configuration |
| --- | --- |
| Default model | `zviratko/Qwen4-35B-A3B-Uncensored-oQ8e-mtp`, pinned revision |
| Standard model | `mlx-community/Qwen4-35B-A3B-oQ8e-mtp`, pinned revision |
| Inference | oMLX 0.8.5 with MLX/Metal and mixed 8-bit weights |
| Agent | Pi 1.8.0, isolated from a separate Pi installation |
| Coding tools | read, write, edit, bash, grep, find, ls |
| Browser | Lightpanda 1.0.7, 13 native MCP tools |
| Web search | Keenable public endpoint, no API key required |
| Context | 1,048,576 tokens; compaction around 983,040 |
| Response limit | 32,768 tokens, including reasoning |
| Service | User LaunchAgent `dev.qwen-pi.omlx` |

Searches and page requests contact external services. Keenable can rate-limit requests. The browser wrapper clears inherited search-provider API keys; Lightpanda telemetry and core dumps are disabled. Browser state lasts for the Pi process and is not persisted. The browser has a 512 MiB V8 heap, a 32 MiB response limit, and a 60-second tool timeout.

Automatic compaction summarizes older history locally, retains recent turns, and retries after context or memory-limit errors. Oversized summary chunks are split and retried. Failed summaries do not replace history. Saved sessions keep the original messages, although summaries are lossy. Compaction cannot repair a stopped server or free another application's memory.

The full context preset was tested with a 1,014,927-token prompt on an M5 Max with 128 GiB memory. That uncached request took about six minutes. MTP is disabled to leave room for long context. A version-checked fix prevents a known oMLX 0.8.5 Qwen4 cache leak; see [runtime notes](docs/runtime-notes.md) before upgrading oMLX.

## Installation layout and updates

Runtime files live under `~/.local/share/qwen-pi`:

```text
app/<version-content-id>/  embedded scripts and configuration
current/                  active application version
venv/                     isolated Python packages
tools/pi/                 isolated Pi installation
models/                   downloaded model weights
instances/                model discovery links for independent engines
pi/                       settings, extensions, MCP config, and sessions
omlx/                     server settings and caches
logs/                     server logs
```

The shared preferences live separately in `~/.qwen-pi/settings.toml`. Set `QWEN_PI_HOME` to choose a different runtime directory. The machine has one qwen-pi service on port 8000; that service manages the configured model instances. Multiple simultaneous installations with different runtime directories are not supported. Homebrew and its installed formulae are shared with your normal user account.

Updating uses the same command:

```sh
cargo install --locked --git https://github.com/sam0x17/qwen-pi qwen-pi && qwen-pi setup
```

Run setup while the agent is idle. Setup stops the idle server before updating shared dependencies and starts it again when installation finishes. If installation fails, rerun setup to resume. It reuses downloaded weights, keeps sessions and local credentials, preserves shared settings and Pi preferences, and reapplies the selected model's managed compaction configuration. Each build extracts its scripts into a separate directory, so removing a Git checkout does not break the service. Older extracted versions remain available on disk.

For the earlier `qwen4-pi` installation, setup exposes the existing runtime under the new name with a symlink. This preserves absolute virtualenv paths and avoids copying weights. It replaces the old service registration after checking that it belongs to this runtime and has no active requests. The legacy runtime environment-variable names remain accepted for migration.

## Development and checks

```sh
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo fmt --check
cargo package --locked
python3 tests/service.py
python3 tests/test_settings.py
python3 tests/test_instances.py
bash tests/setup.sh
```

The setup tests use temporary directories and fake installers. They check argument forwarding, paths with spaces, preference preservation, service ownership, and refusal to interrupt requests. They do not download model weights.

After installation, run checks against the actual runtime:

```sh
qwen-pi doctor
~/.local/share/qwen-pi/venv/bin/python tests/test_download_progress.py
node --test pi/compaction-core.test.mjs pi/integration.test.mjs pi/tools.test.mjs
~/.local/share/qwen-pi/venv/bin/python scripts/test_omlx_compat.py
python3 browser/check.py --web
python3 scripts/check-lifecycle.py --output /tmp/qwen-pi-lifecycle.json
```

The lifecycle check temporarily sets a one-minute idle timeout, verifies unloading and request-driven reloading, then restores the previous timeout. Run it while other Pi sessions are idle. The tool, browser, and long-context probes are also available in `pi/`, `browser/`, and `scripts/`. Preview the download UI without network traffic with `~/.local/share/qwen-pi/venv/bin/python scripts/download-model.py --demo`.

## License and dependencies

The installer and harness code are [MIT licensed](LICENSE). Model weights and installed third-party software retain their respective licenses. Weights, runtime state, credentials, and downloaded executables are not included in this repository or crate.

- [Pinned uncensored model](https://huggingface.co/zviratko/Qwen4-35B-A3B-Uncensored-oQ8e-mtp/tree/8bc9462d38ad77ac86149115145712cccc5f51d3)
- [Pinned standard model](https://huggingface.co/mlx-community/Qwen4-35B-A3B-oQ8e-mtp/tree/a6ecad024f2202ba0f0969d5f98d2e4498494619)
- [oMLX](https://github.com/jundot/omlx/releases/tag/v0.8.5)
- [Pi](https://github.com/earendil-works/pi)
- [Lightpanda](https://github.com/lightpanda-io/browser/releases/tag/1.0.7)
