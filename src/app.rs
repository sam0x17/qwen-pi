use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::{fs::PermissionsExt, process::CommandExt};
use std::path::{Path, PathBuf};
use std::process::Command;

include!(concat!(env!("OUT_DIR"), "/assets.rs"));

const HELP: &str = "qwen-pi - local Qwen + Pi + oMLX on Apple Silicon

Usage: qwen-pi [COMMAND | PI_ARGUMENTS...]

  setup       Install dependencies, model, browser tools, and login service
  start       Start the local model service
  stop        Stop the service; --force also interrupts active requests
  restart     Restart the service when no model requests are active
  status      Show service, model, memory, and idle timeout
  doctor      Check the installed runtime and browser tool connection
  settings    Show shared settings; `settings set KEY JSON` or `settings apply`
  path        Print the runtime directory
  --version   Print the crate version
  --help      Show this help

With no command, start Pi in your current working directory.
Other arguments are passed to Pi. Use `qwen-pi -- --help` for Pi's help.
QWEN_PI_HOME overrides ~/.local/share/qwen-pi.
";

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn runtime_path(home: &Path, overrides: &[Option<OsString>]) -> PathBuf {
    overrides
        .iter()
        .flatten()
        .find(|value| !value.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home.join(".local/share/qwen-pi"))
}

fn ensure_runtime(runtime: &Path, home: &Path, explicit: bool) -> Result<()> {
    if !runtime.exists() {
        if runtime.symlink_metadata().is_ok() {
            return Err(format!(
                "{} is a broken symlink; repair it before setup",
                runtime.display()
            )
            .into());
        }
        fs::create_dir_all(runtime.parent().ok_or("Invalid runtime directory")?)?;
        let legacy = home.join(".local/share/qwen4-abliterated-harness");
        if !explicit && legacy.is_dir() {
            // Existing virtualenv entry points contain absolute paths. Keep
            // their directory in place and expose it under the canonical name.
            std::os::unix::fs::symlink(&legacy, runtime)?;
            eprintln!(
                "Reusing existing model weights and Pi sessions at {}",
                legacy.display()
            );
        } else {
            fs::create_dir_all(runtime)?;
        }
    }
    fs::set_permissions(runtime, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

struct SetupLock(File);

impl SetupLock {
    fn acquire(runtime: &Path) -> Result<Self> {
        let file = File::options()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(runtime.join(".setup.lock"))?;
        unsafe extern "C" {
            fn flock(fd: i32, operation: i32) -> i32;
        }
        // SAFETY: the file owns a live descriptor. LOCK_EX | LOCK_NB is 2 | 4
        // on our macOS target (and Linux, where the crate tests also run).
        if unsafe { flock(file.as_raw_fd(), 2 | 4) } != 0 {
            return Err(format!(
                "Another setup is running, or the runtime cannot be locked: {}",
                io::Error::last_os_error()
            )
            .into());
        }
        Ok(Self(file))
    }
}

impl Drop for SetupLock {
    fn drop(&mut self) {
        // Closing the file releases flock, including after process termination.
        let _ = self.0.as_raw_fd();
    }
}

fn verify_assets(destination: &Path) -> Result<()> {
    for (name, content) in ASSETS {
        let path = destination.join(name);
        if fs::read(&path)? != *content {
            return Err(format!(
                "Bundled file {} has been modified; restore it before setup",
                path.display()
            )
            .into());
        }
    }
    Ok(())
}

fn materialize(runtime: &Path) -> Result<PathBuf> {
    let parent = runtime.join("app");
    let destination = parent.join(ASSET_ID);
    if destination.is_dir() {
        verify_assets(&destination)?;
        return Ok(destination);
    }
    fs::create_dir_all(&parent)?;
    let staging = parent.join(format!(".{ASSET_ID}.{}.tmp", std::process::id()));
    fs::create_dir(&staging)?;
    let result = (|| -> Result<()> {
        for (name, content) in ASSETS {
            let relative = Path::new(name);
            if relative.is_absolute()
                || relative
                    .components()
                    .any(|part| !matches!(part, std::path::Component::Normal(_)))
            {
                return Err("Invalid embedded asset path".into());
            }
            let path = staging.join(relative);
            fs::create_dir_all(path.parent().unwrap())?;
            fs::write(&path, content)?;
            let mode = if name.ends_with(".sh") { 0o755 } else { 0o644 };
            fs::set_permissions(&path, fs::Permissions::from_mode(mode))?;
        }
        fs::rename(&staging, &destination)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_dir_all(&staging);
    }
    result?;
    Ok(destination)
}

fn activate(runtime: &Path, app: &Path) -> Result<()> {
    let temporary = runtime.join(format!(".current.{}", std::process::id()));
    std::os::unix::fs::symlink(app, &temporary)?;
    fs::rename(temporary, runtime.join("current"))?;
    Ok(())
}

fn installed_app(runtime: &Path) -> Result<PathBuf> {
    let app = runtime.join("current");
    if !app.join("pi.sh").is_file() {
        return Err("Setup is incomplete. Run `qwen-pi setup` first.".into());
    }
    Ok(app)
}

fn command(program: impl AsRef<OsStr>, runtime: &Path) -> Command {
    let mut command = Command::new(program);
    command
        .env("QWEN_PI_HOME", runtime)
        .env("QWEN4_HARNESS_HOME", runtime);
    command
}

fn shell(app: &Path, script: &str, runtime: &Path) -> Command {
    let mut cmd = command("/bin/bash", runtime);
    cmd.arg(app.join(script));
    cmd
}

fn succeed(cmd: &mut Command) -> Result<()> {
    let status = cmd.status()?;
    if !status.success() {
        return Err(format!("Command failed ({status}); correct the error above and retry").into());
    }
    Ok(())
}

fn exec(cmd: &mut Command) -> Result<()> {
    Err(cmd.exec().into())
}

pub fn run() -> Result<()> {
    let mut args: Vec<OsString> = env::args_os().skip(1).collect();
    let action = args
        .first()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_owned();
    if action == "--version" || action == "-V" {
        println!("qwen-pi {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    if action == "--help" || action == "-h" || action == "help" {
        print!("{HELP}");
        return Ok(());
    }
    let home = PathBuf::from(env::var_os("HOME").ok_or("HOME is not set")?);
    let overrides = [
        env::var_os("QWEN_PI_HOME"),
        env::var_os("QWEN4_HARNESS_HOME"),
        env::var_os("HARNESS_RUNTIME_DIR"),
    ];
    let runtime = runtime_path(&home, &overrides);
    let runtime = if runtime.is_absolute() {
        runtime
    } else {
        env::current_dir()?.join(runtime)
    };
    if action == "path" {
        println!("{}", runtime.display());
        return Ok(());
    }
    if !cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        return Err("Running the agent requires Apple Silicon macOS 15 or newer.".into());
    }
    if action == "setup" {
        if args.len() != 1 {
            return Err("Usage: qwen-pi setup".into());
        }
        ensure_runtime(
            &runtime,
            &home,
            overrides.iter().flatten().any(|v| !v.is_empty()),
        )?;
        let _lock = SetupLock::acquire(&runtime)?;
        let app = materialize(&runtime)?;
        succeed(shell(&app, "scripts/setup.sh", &runtime).env("QWEN_PI_OPERATION_LOCK", "1"))?;
        activate(&runtime, &app)?;
        eprintln!("Setup complete. Run qwen-pi from a project directory.");
        return Ok(());
    }
    let app = installed_app(&runtime)?;
    match action.as_str() {
        "settings" => {
            let rest = &args[1..];
            if rest.first().is_some_and(|value| value == "apply") {
                if rest.len() != 1 {
                    return Err("Usage: qwen-pi settings apply".into());
                }
                exec(
                    command(runtime.join("venv/bin/python"), &runtime)
                        .arg(app.join("scripts/apply-settings.py")),
                )
            } else {
                let mut cmd = command(runtime.join("venv/bin/python"), &runtime);
                cmd.arg(app.join("scripts/settings.py"));
                if rest.is_empty() {
                    cmd.args(["describe", "--json"]);
                } else {
                    cmd.args(rest);
                }
                exec(&mut cmd)
            }
        }
        "stop" if args.len() == 2 && args[1] == "--force" => {
            exec(shell(&app, "scripts/stop-server.sh", &runtime).arg("--force"))
        }
        "start" | "stop" | "restart" | "status" | "doctor" if args.len() != 1 => {
            Err(format!("Usage: qwen-pi {action}").into())
        }
        "start" => exec(&mut shell(&app, "scripts/start-server.sh", &runtime)),
        "stop" => exec(&mut shell(&app, "scripts/stop-server.sh", &runtime)),
        "restart" => {
            succeed(&mut shell(&app, "scripts/stop-server.sh", &runtime))?;
            exec(&mut shell(&app, "scripts/start-server.sh", &runtime))
        }
        "status" | "doctor" => exec(
            command(runtime.join("venv/bin/python"), &runtime)
                .arg(app.join(format!("scripts/{action}.py"))),
        ),
        _ => {
            if action == "--" {
                args.remove(0);
            }
            exec(shell(&app, "pi.sh", &runtime).args(args))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct Temporary(PathBuf);
    impl Temporary {
        fn new() -> Self {
            let path = env::temp_dir().join(format!(
                "qwen-pi space ü-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Temporary {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn embeds_complete_executable_runtime_independent_of_source() {
        let dir = Temporary::new();
        let app = materialize(&dir.0).unwrap();
        verify_assets(&app).unwrap();
        for name in [
            "scripts/setup.sh",
            "scripts/omlx_compat.py",
            "pi/compaction-core.mjs",
            "config/python-requirements.txt",
            "browser/lightpanda.sh",
        ] {
            assert!(app.join(name).is_file(), "missing {name}");
        }
        assert_ne!(
            fs::metadata(app.join("pi.sh"))
                .unwrap()
                .permissions()
                .mode()
                & 0o111,
            0
        );
        activate(&dir.0, &app).unwrap();
        assert!(installed_app(&dir.0).unwrap().join("pi.sh").is_file());
        assert_eq!(materialize(&dir.0).unwrap(), app);
        fs::write(app.join("pi.sh"), "changed").unwrap();
        assert!(materialize(&dir.0).is_err());
    }

    #[test]
    fn migration_keeps_absolute_venv_paths_and_sessions() {
        let home = Temporary::new();
        let legacy = home.0.join(".local/share/qwen4-abliterated-harness");
        fs::create_dir_all(legacy.join("pi/sessions")).unwrap();
        fs::write(legacy.join("pi/sessions/existing"), "keep").unwrap();
        let runtime = runtime_path(&home.0, &[]);
        ensure_runtime(&runtime, &home.0, false).unwrap();
        assert_eq!(
            fs::canonicalize(&runtime).unwrap(),
            fs::canonicalize(&legacy).unwrap()
        );
        assert_eq!(
            fs::read_to_string(runtime.join("pi/sessions/existing")).unwrap(),
            "keep"
        );
        let custom = home.0.join("custom");
        ensure_runtime(&custom, &home.0, true).unwrap();
        assert!(!custom.is_symlink());
    }

    #[test]
    fn lock_prevents_concurrent_install_and_releases_on_close() {
        let dir = Temporary::new();
        let first = SetupLock::acquire(&dir.0).unwrap();
        assert!(SetupLock::acquire(&dir.0).is_err());
        drop(first);
        assert!(SetupLock::acquire(&dir.0).is_ok());
    }

    #[test]
    fn commands_preserve_arguments_and_working_directory() {
        let dir = Temporary::new();
        let script = dir.0.join("argument check.sh");
        fs::write(
            &script,
            "printf '%s\\n' \"$PWD\" \"$QWEN_PI_HOME\" \"$@\"\n",
        )
        .unwrap();
        let output = shell(&dir.0, "argument check.sh", &dir.0)
            .args(["a b", "$(no-execution)", "--flag"])
            .output()
            .unwrap();
        assert!(output.status.success());
        let lines = String::from_utf8(output.stdout).unwrap();
        assert_eq!(
            lines.lines().collect::<Vec<_>>(),
            [
                env::current_dir().unwrap().to_str().unwrap(),
                dir.0.to_str().unwrap(),
                "a b",
                "$(no-execution)",
                "--flag"
            ]
        );
    }
}
