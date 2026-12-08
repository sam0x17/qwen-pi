//! Installs and runs the bundled local Qwen agent on Apple Silicon macOS.

#[cfg(unix)]
mod app;

fn main() {
    #[cfg(unix)]
    if let Err(error) = app::run() {
        eprintln!("qwen-pi: {error}");
        std::process::exit(1);
    }
    #[cfg(not(unix))]
    {
        eprintln!("qwen-pi requires Apple Silicon macOS 15 or newer.");
        std::process::exit(1);
    }
}
