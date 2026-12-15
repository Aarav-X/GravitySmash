//! `freefall-tray`: Freefall for the Linux desktop. A tray icon with a
//! popover to ask, pick the mode, watch the steps, approve or deny, and stop;
//! push to talk (hold Ctrl+Space); spoken replies; a marker where it is about
//! to act. It starts its own brain (`freefall serve`) with the key from the
//! Secret Service and runs the session with the `freefall-linux` backends.
//!
//! ```text
//! freefall-tray [--background]        start (hidden with --background, as at login)
//! freefall-tray --talk-start|--talk-stop|--show|--quit|--ask TEXT
//! freefall-tray --snapshot popover|settings|onboarding:FILE.png   (render a window, for docs and tests)
//!                                     tell the running app (bind these to keys
//!                                     where the desktop has no shortcut portal)
//! ```

#![cfg_attr(not(target_os = "linux"), allow(dead_code))]

// Pure logic: builds and is tested on any OS.
mod autostart;
mod brain;
mod checks;
mod overlay_map;
mod pcm;
mod settings;
mod speech;
mod state;
mod tap;

#[cfg(target_os = "linux")]
mod app;
#[cfg(target_os = "linux")]
mod mic;
#[cfg(target_os = "linux")]
mod msg;
#[cfg(target_os = "linux")]
mod overlay;
#[cfg(target_os = "linux")]
mod probe;
#[cfg(target_os = "linux")]
mod ptt;
#[cfg(target_os = "linux")]
mod secrets;
#[cfg(target_os = "linux")]
mod tray;
#[cfg(target_os = "linux")]
mod ui;
#[cfg(target_os = "linux")]
mod worker;

const USAGE: &str = "usage: freefall-tray [--background] | --talk-start | --talk-stop | --show | --quit | --ask TEXT | --snapshot WINDOW:FILE.png";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let known = ["--background", "--talk-start", "--talk-stop", "--show", "--quit"];
    let valued = ["--ask", "--snapshot"];
    let value_at: Vec<usize> = args.iter().enumerate().filter(|(_, a)| valued.contains(&a.as_str())).map(|(i, _)| i + 1).collect();
    if value_at.iter().any(|i| *i >= args.len()) {
        eprintln!("--ask and --snapshot need a value\n{USAGE}");
        std::process::exit(2);
    }
    let unknown = args
        .iter()
        .enumerate()
        .find(|(i, a)| !known.contains(&a.as_str()) && !valued.contains(&a.as_str()) && !value_at.contains(i));
    if let Some((_, bad)) = unknown {
        eprintln!("{}", if bad == "--help" || bad == "-h" { USAGE.to_string() } else { format!("unknown argument {bad}\n{USAGE}") });
        std::process::exit(2);
    }
    #[cfg(target_os = "linux")]
    std::process::exit(app::run(&args));
    #[cfg(not(target_os = "linux"))]
    {
        eprintln!("freefall-tray runs on Linux only; on macOS use the Freefall app in app/.");
        std::process::exit(1);
    }
}
