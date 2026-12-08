# Changelog

## 0.1.1

- Add `/rename <name>` and an interactive `/rename` prompt for the current chat. Saved names appear in `/resume`.

## 0.1.0

- Install the complete local Qwen setup with `qwen-pi setup`.
- Bundle versioned runtime scripts into the Rust binary.
- Install isolated Pi and Python environments, native search tools, and Lightpanda.
- Download pinned model weights with resumable progress reporting.
- Manage oMLX through launchd with automatic idle unloading and request-driven loading.
- Configure all projects through `~/.qwen-pi/settings.toml` and Pi's `/settings` menu.
- Select pinned uncensored or standard Qwen4 models and independent model instances within the RAM budget.
- Customize idle timeout, Lightpanda, appended system instructions, and global skill discovery.
- Discover Claude and Codex skills by metadata and load their full instructions when needed.
- Resume closed conversations through `/resume`, `--resume`, or `--continue`.
- Preserve existing model weights and Pi sessions when migrating from qwen4-pi.
