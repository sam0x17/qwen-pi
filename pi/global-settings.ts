import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import {
  CustomEditor,
  type ExtensionAPI,
  type ExtensionCommandContext,
  type ExtensionContext,
} from "@earendil-works/pi-coding-agent";

type Settings = {
  model: string;
  instances: number;
  idle_timeout_seconds: number;
  lightpanda: boolean;
  system_prompt: string;
  skills: { codex: boolean; claude: boolean; additional_dirs: string[] };
};
type Description = {
  settings: Settings;
  path: string;
  models: { id: string; name?: string; label?: string }[];
  max_instances: number;
};
type ApplyResult = { applied: boolean; deferred?: boolean; message?: string; reloadRequired?: boolean };
type Editor = { getText(): string; setText(value: string): void; handleInput(data: string): void };
type SubmitBindings = { matches(data: string, action: "tui.input.submit"): boolean };
const EDITOR_MARKER = Symbol.for("qwen-pi.settings-editor");

/** Keep Pi's own submit handler and keybindings; only route these two commands. */
export function wrapSettingsEditor<T extends Editor>(editor: T, keybindings: SubmitBindings): T {
  const original = editor.handleInput.bind(editor);
  editor.handleInput = (data: string) => {
    if (keybindings.matches(data, "tui.input.submit")) {
      const text = editor.getText().trim();
      if (text === "/settings") editor.setText("/qwen-settings");
      else if (text === "/pi-settings") editor.setText("/settings");
    }
    original(data);
  };
  return editor;
}

function installEditor(ctx: ExtensionContext) {
  if (ctx.mode !== "tui") return;
  const previous = ctx.ui.getEditorComponent();
  if (previous && (previous as unknown as Record<symbol, boolean>)[EDITOR_MARKER]) return;
  const factory: NonNullable<typeof previous> = (tui, theme, keybindings) =>
    wrapSettingsEditor(previous ? previous(tui, theme, keybindings) : new CustomEditor(tui, theme, keybindings), keybindings);
  Object.defineProperty(factory, EDITOR_MARKER, { value: true });
  ctx.ui.setEditorComponent(factory);
}

function paths() {
  const runtime = process.env.QWEN_PI_HOME || process.env.QWEN4_HARNESS_HOME ||
    process.env.HARNESS_RUNTIME_DIR || join(homedir(), ".local/share/qwen-pi");
  return { python: join(runtime, "venv/bin/python"), app: process.env.QWEN_PI_APP_DIR || process.env.QWEN_PI_APP || join(runtime, "current") };
}

function briefError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function helper<T>(pi: ExtensionAPI, script: string, args: string[]): Promise<T> {
  const { python, app } = paths();
  const result = await pi.exec(python, [join(app, "scripts", script), ...args], { timeout: 15000 });
  if (result.code !== 0) throw new Error(result.stderr.trim() || `${script} exited with status ${result.code}`);
  return JSON.parse(result.stdout) as T;
}

/** Prompts can exceed argv limits and should not appear in process listings. */
async function saveSettings(changes: Record<string, unknown>): Promise<void> {
  const { python, app } = paths();
  await new Promise<void>((resolve, reject) => {
    const child = spawn(python, [join(app, "scripts/settings.py"), "set-many", "-"], {
      stdio: ["pipe", "ignore", "pipe"],
      env: process.env,
    });
    let stderr = "", timedOut = false;
    const timeout = setTimeout(() => { timedOut = true; child.kill("SIGTERM"); }, 15000);
    child.stderr.on("data", (chunk) => { stderr = (stderr + chunk).slice(-65536); });
    child.stdin.on("error", () => { /* The exit handler reports a rejected write. */ });
    child.on("error", (error) => { clearTimeout(timeout); reject(error); });
    child.on("close", (code) => {
      clearTimeout(timeout);
      if (timedOut) reject(new Error("Settings are busy being applied elsewhere. Retry after that operation finishes."));
      else if (code !== 0) reject(new Error(stderr.trim() || `Could not save shared settings (exit ${code}).`));
      else resolve();
    });
    child.stdin.end(JSON.stringify(changes));
  });
}

/** Stream installer progress to a widget; settings commands never enter model context. */
async function applySettings(ctx: ExtensionCommandContext): Promise<ApplyResult> {
  const { python, app } = paths();
  ctx.ui.setWidget("qwen-pi-apply", ["Applying shared Qwen Pi settings..."]);
  try {
    return await new Promise<ApplyResult>((resolve, reject) => {
      const child = spawn(python, [join(app, "scripts/apply-settings.py"), "--json"], {
        stdio: ["ignore", "pipe", "pipe"],
        env: process.env,
      });
      let stdout = "", stderr = "", progress = "";
      child.stdout.on("data", (chunk) => { stdout += chunk; });
      child.stderr.on("data", (chunk) => {
        stderr = (stderr + chunk).slice(-65536);
        progress += chunk;
        const lines = progress.split(/[\r\n]+/);
        progress = lines.pop() || "";
        const latest = lines.filter(Boolean).at(-1);
        if (!latest) return;
        const clean = latest.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "").slice(0, 180);
        const percent = clean.match(/Model\s+(\d+(?:\.\d+)?)%/);
        const filled = percent ? Math.min(24, Math.floor(Number(percent[1]) * 24 / 100)) : 0;
        const line = percent ? `[${"=".repeat(filled)}${" ".repeat(24 - filled)}] ${clean}` : clean;
        ctx.ui.setWidget("qwen-pi-apply", ["Applying shared Qwen Pi settings...", line]);
      });
      child.on("error", reject);
      child.on("close", (code) => {
        let result: ApplyResult;
        try { result = JSON.parse(stdout); }
        catch { reject(new Error(code === 0 ? "The settings helper returned an invalid response." :
          stderr.trim().split(/[\r\n]+/).at(-1) || `Settings application failed (exit ${code}).`)); return; }
        if (code !== 0 && !result.deferred) reject(new Error(result.message || "Settings application failed."));
        else resolve(result);
      });
    });
  } finally {
    ctx.ui.setWidget("qwen-pi-apply", undefined);
  }
}

function changedFields(before: Settings, after: Settings): Record<string, unknown> {
  const changed: Record<string, unknown> = {};
  for (const key of ["model", "instances", "idle_timeout_seconds", "lightpanda", "system_prompt"] as const) {
    if (before[key] !== after[key]) changed[key] = after[key];
  }
  for (const key of ["codex", "claude", "additional_dirs"] as const) {
    if (JSON.stringify(before.skills[key]) !== JSON.stringify(after.skills[key])) changed[`skills.${key}`] = after.skills[key];
  }
  return changed;
}

async function booleanChoice(ctx: ExtensionCommandContext, title: string, current: boolean): Promise<boolean> {
  const choice = await ctx.ui.select(title, ["Enabled", "Disabled"]);
  return choice === undefined ? current : choice === "Enabled";
}

async function showSettings(pi: ExtensionAPI, ctx: ExtensionCommandContext) {
  if (!ctx.hasUI) {
    ctx.ui.notify("Open /settings in interactive Pi, or edit ~/.qwen-pi/settings.toml and run qwen-pi settings apply.", "info");
    return;
  }
  if (!ctx.isIdle()) {
    ctx.ui.notify("Wait for this agent's current request to finish before changing shared settings.", "warning");
    return;
  }
  try {
    const description = await helper<Description>(pi, "settings.py", ["describe", "--json"]);
    const original = description.settings;
    const draft: Settings = JSON.parse(JSON.stringify(original));
    while (true) {
      const model = description.models.find((item) => item.id === draft.model);
      const dirty = Object.keys(changedFields(original, draft)).length > 0;
      const options = [
        `Model: ${model?.name || model?.label || draft.model}`,
        `Separate model instances: ${draft.instances} (RAM limit ${description.max_instances})`,
        `Unload after idle: ${draft.idle_timeout_seconds === 0 ? "never" : `${draft.idle_timeout_seconds} seconds`}`,
        `Lightpanda: ${draft.lightpanda ? "enabled" : "disabled"}`,
        `System prompt additions: ${draft.system_prompt ? `${draft.system_prompt.length} characters` : "none"}`,
        `Codex skills: ${draft.skills.codex ? "enabled" : "disabled"}`,
        `Claude skills: ${draft.skills.claude ? "enabled" : "disabled"}`,
        `Additional skill directories: ${draft.skills.additional_dirs.length}`,
        dirty ? "Save and apply changes" : "Apply saved settings / reload resources",
        "Pi appearance and session preferences",
        dirty ? "Discard changes and close" : "Close",
      ];
      const choice = await ctx.ui.select(`Qwen Pi settings${dirty ? " (unsaved changes)" : ""}\n${description.path}`, options);
      const index = options.indexOf(choice || "");
      if (index < 0 || index === 10) return;
      if (index === 0) {
        const names = description.models.map((item) => `${item.name || item.label || item.id}${item.id === original.model ? " (current)" : ""}`);
        const selected = await ctx.ui.select("Model for all Qwen Pi agents (downloads missing weights when applied)", names);
        const selectedIndex = names.indexOf(selected || "");
        if (selectedIndex >= 0) draft.model = description.models[selectedIndex].id;
      } else if (index === 1) {
        const instances = Array.from({ length: description.max_instances }, (_, i) => String(i + 1));
        const selected = await ctx.ui.select("Separate model copies in RAM; each copy needs its own memory budget", instances);
        if (selected !== undefined) draft.instances = Number(selected);
      } else if (index === 2) {
        const selected = await ctx.ui.input("Idle seconds before unloading (0 keeps models loaded)", String(draft.idle_timeout_seconds));
        if (selected !== undefined) {
          const seconds = Number(selected.trim());
          if (!/^\d+$/.test(selected.trim()) || !Number.isSafeInteger(seconds) || (seconds !== 0 && seconds < 60)) {
            ctx.ui.notify("Enter at least 60 seconds, or 0 to disable idle unloading.", "error");
          } else draft.idle_timeout_seconds = seconds;
        }
      } else if (index === 3) {
        draft.lightpanda = await booleanChoice(ctx, "Enable Lightpanda web search and browsing", draft.lightpanda);
      } else if (index === 4) {
        const edited = await ctx.ui.editor("System instructions appended to Pi's default prompt (empty restores default)", draft.system_prompt);
        if (edited !== undefined) draft.system_prompt = edited;
      } else if (index === 5) {
        draft.skills.codex = await booleanChoice(ctx, "Discover global Codex skills; full instructions load only when used", draft.skills.codex);
      } else if (index === 6) {
        draft.skills.claude = await booleanChoice(ctx, "Discover global Claude skills; full instructions load only when used", draft.skills.claude);
      } else if (index === 7) {
        const edited = await ctx.ui.editor("Additional skill directories, one absolute path per line", draft.skills.additional_dirs.join("\n"));
        if (edited !== undefined) draft.skills.additional_dirs = [...new Set(edited.split("\n").map((line) => line.trim()).filter(Boolean))];
      } else if (index === 8) {
        const changes = changedFields(original, draft);
        if (Object.keys(changes).length) await saveSettings(changes);
        const result = await applySettings(ctx);
        ctx.ui.notify(result.message || (result.applied ? "Shared settings applied." : "Settings saved; application is pending."), result.deferred ? "warning" : "info");
        if (result.applied) {
          await ctx.reload();
          ctx.ui.notify("Qwen Pi settings and resources reloaded for this session. Other open sessions can use /reload.", "info");
        }
        return;
      } else if (index === 9) {
        if (dirty) ctx.ui.notify("Unsaved Qwen Pi changes were discarded.", "info");
        ctx.ui.setEditorText("/pi-settings");
        ctx.ui.notify("Press Enter to open Pi's appearance and session preferences.", "info");
        return;
      }
    }
  } catch (error) {
    ctx.ui.notify(briefError(error), "error");
  }
}

export default function (pi: ExtensionAPI) {
  pi.registerCommand("rename", {
    description: "Rename the current chat",
    handler: async (args, ctx) => {
      let name = args.trim();
      if (!name) {
        if (!ctx.hasUI) {
          ctx.ui.notify("Usage: /rename <chat name>", "info");
          return;
        }
        const entered = await ctx.ui.input("Rename this chat", pi.getSessionName() || "");
        if (entered === undefined) return;
        name = entered.trim();
      }
      if (!name) {
        ctx.ui.notify("Enter a nonempty chat name.", "warning");
        return;
      }
      pi.setSessionName(name);
      ctx.ui.notify(`Chat renamed to ${pi.getSessionName() || name}`, "info");
    },
  });
  pi.registerCommand("qwen-settings", {
    description: "Shared Qwen model, memory, browser, prompt, and skill settings",
    handler: async (_args, ctx) => showSettings(pi, ctx),
  });
  pi.registerCommand("pi-settings", {
    description: "Pi appearance and session preferences",
    handler: async (_args, ctx) => ctx.ui.notify("Use /pi-settings from the interactive Pi editor.", "info"),
  });
  pi.on("session_start", (_event, ctx) => installEditor(ctx));
  pi.on("resources_discover", async () => {
    const resources = await helper<{ skillPaths: string[] }>(pi, "skills.py", ["--json"]);
    return { skillPaths: resources.skillPaths };
  });
  pi.on("tool_call", async (event) => {
    if (!event.toolName.startsWith("mcp__lightpanda__")) return;
    try {
      const settings = await helper<Settings>(pi, "settings.py", ["get", "--json"]);
      if (!settings.lightpanda) {
        return { block: true, reason: "Lightpanda is disabled in the shared Qwen Pi settings. Enable it through /settings and reload resources to use browser tools." };
      }
    } catch (error) {
      return { block: true, reason: `Cannot read the shared browser setting: ${briefError(error)}` };
    }
  });
  pi.on("before_agent_start", async (event, ctx) => {
    try {
      const settings = await helper<Settings>(pi, "settings.py", ["get", "--json"]);
      if (!settings.lightpanda) {
        const active = pi.getActiveTools();
        const withoutBrowser = active.filter((name) => !name.startsWith("mcp__lightpanda__"));
        if (withoutBrowser.length !== active.length) pi.setActiveTools(withoutBrowser);
      }
      const instance = ctx.model?.provider === "omlx" ? ctx.model.id.match(/^local-qwen4-(\d+)$/) : undefined;
      if (instance && Number(instance[1]) > settings.instances) {
        const primary = ctx.modelRegistry.find("omlx", "local-qwen4");
        if (!primary || !await pi.setModel(primary)) {
          throw new Error("This model instance was removed. Use /reload and choose the primary local model before continuing.");
        }
        ctx.ui.notify("The selected model instance was removed; this agent now uses the primary local instance.", "info");
      }
      if (settings.system_prompt.trim()) {
        return { systemPrompt: `${event.systemPrompt}\n\n${settings.system_prompt}` };
      }
    } catch (error) {
      // Pi reports extension errors without necessarily cancelling the run.
      // Do not send a request with invalid global settings or a removed slot.
      ctx.abort();
      throw error;
    }
  });
}
