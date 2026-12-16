//! Freefall client for Windows.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Windows backends:
//!
//! - capture: Windows.Graphics.Capture. Full screen (the default): one
//!   monitor item. Private mode (opt-in): one item per top-level window of
//!   the bound process (pid plus creation time), composited on black; no
//!   window, no frame ([`frame`], [`winlist`], `win::capture`).
//! - accessibility: UI Automation, one cache request on the target's own
//!   windows; password fields are never read ([`uia`], `win::ax`).
//! - input: UIA patterns (Invoke, Toggle, Select, Value, SetFocus) for
//!   element lines and posted window messages for raw lines in background
//!   mode, never moving the pointer ([`background`]); SendInput tagged with
//!   EVENT_TAG only in drive mode, refused while a modifier is held ([`keys`]).
//! - user monitor: low-level keyboard and mouse hooks; Esc twice stops
//!   everything, user input takes over ([`hooks`], `win::monitor`).
//!
//! Everything that decides something is OS-neutral and tested on any OS.
//! The `win` module only calls the Windows APIs and is compiled on Windows
//! (checked from a Mac with `make check-windows`).

pub mod background;
pub mod frame;
pub mod hooks;
pub mod keys;
pub mod uia;
pub mod winlist;

#[cfg(windows)]
pub mod win;

use freefall_client_core::fakes;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};

pub const CLIENT_NAME: &str = "freefall-windows/0.1";

/// Shown before the first frame: what is shared, with whom, and how to stop.
pub fn disclosure(a: &Args) -> String {
    let what = match &a.private {
        Some(name) => format!("only the windows of {name} (Private mode)"),
        None => "your full screen (display 1)".into(),
    };
    format!(
        "Freefall is sharing {what} with the brain at {} until this run ends. \
         Windows draws a yellow border around what is shared. Press Esc twice to stop everything. \
         Esc twice may not reach Freefall while a window running as administrator has focus; \
         click another window first, or close this terminal to stop.",
        a.brain
    )
}

/// Asked before a drive run: what drive does, how to stop it, and what the
/// person must type to allow it.
pub fn drive_prompt(a: &Args) -> String {
    let on = match &a.private {
        Some(name) => format!("the windows of {name}"),
        None => "your whole screen".into(),
    };
    format!(
        "Drive mode: Freefall will move the mouse, click and type on {on}, as the model plans, \
         for this one task. Keep your hands off the mouse and keyboard while it runs: any key, \
         click or quick mouse move takes over and stops the batch; Esc twice stops everything. \
         Risky steps are asked here first.\nType yes to allow this run: "
    )
}

/// Only a typed "yes" (any case, surrounding spaces ignored) allows drive.
pub fn consents(answer: &str) -> bool {
    answer.trim().eq_ignore_ascii_case("yes")
}

/// A risky step the brain flagged: y or yes allows it, anything else denies.
pub fn approves(answer: &str) -> bool {
    matches!(answer.trim().to_ascii_lowercase().as_str(), "y" | "yes")
}

fn ask(prompt: &str) -> Option<String> {
    use std::io::Write;
    eprint!("{prompt}");
    let _ = std::io::stderr().flush();
    let mut line = String::new();
    match std::io::stdin().read_line(&mut line) {
        Ok(n) if n > 0 => Some(line),
        _ => None,
    }
}

/// The binary: `--fake` runs the fake backends on any OS; otherwise the real
/// Windows backends (Windows only).
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut a = match runner::parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let print = |line: String| println!("{line}");
    let result = if a.fake {
        let backends = fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0;
        runner::run_with_output(CLIENT_NAME, &a, backends, RunHooks::fake(), print)
    } else {
        if a.mode == Mode::Drive && a.text.is_some() {
            if !ask(&drive_prompt(&a)).is_some_and(|answer| consents(&answer)) {
                eprintln!("drive not allowed: nothing was run");
                return 2;
            }
            a.drive_consent = true;
        }
        eprintln!("{}", disclosure(&a));
        real(&a, print)
    };
    runner::exit_code(result)
}

#[cfg(windows)]
fn real(a: &Args, output: impl FnMut(String)) -> Result<(), String> {
    win::init()?;
    let target = a.private.as_deref().map(win::find_target).transpose()?;
    let backends = win::backends(target, a.mode == Mode::Background)?;
    let monitor = win::monitor::Monitor::start()?;
    let acting = matches!(a.mode, Mode::Drive | Mode::Background);
    let hooks = RunHooks {
        // Unused without --private (full screen binds nothing).
        target: target.unwrap_or(FAKE_TARGET),
        // The session owns the monitor; the hooks come off when it ends.
        user_events: Box::new(move || monitor.drain()),
        // Dry-run and guide never act, so their confirmations stay denied.
        confirm: acting.then(|| {
            Box::new(|summary: &str| {
                ask(&format!("Freefall asks: {summary}\nAllow? [y/N] ")).is_some_and(|answer| approves(&answer))
            }) as freefall_client_core::session::Confirmer
        }),
    };
    runner::run_with_output(CLIENT_NAME, a, backends, hooks, output)
}

#[cfg(not(windows))]
fn real(_: &Args, _: impl FnMut(String)) -> Result<(), String> {
    let _ = RunHooks {
        target: FAKE_TARGET,
        user_events: Box::new(Vec::new),
        confirm: None,
    };
    Err("the real Windows backends run on Windows only; use --fake here".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_disclosure_names_what_is_shared() {
        let full = runner::parse_args(&["--fake".to_string()]).unwrap();
        assert!(disclosure(&full).contains("full screen"));
        assert!(disclosure(&full).contains("Esc twice"));
        assert!(
            disclosure(&full).contains("running as administrator has focus"),
            "the hooks' known gap is said"
        );
        let private = runner::parse_args(&["--private".to_string(), "notepad".to_string()]).unwrap();
        assert!(disclosure(&private).contains("only the windows of notepad"));
    }

    #[test]
    fn only_a_typed_yes_allows_drive_and_risky_steps_need_y() {
        assert!(consents("yes\r\n") && consents(" YES "));
        assert!(!consents("y\r\n") && !consents("") && !consents("yes please"));
        assert!(approves("y\n") && approves("Yes"));
        assert!(!approves("\n") && !approves("n") && !approves("ok"));
        let drive =
            runner::parse_args(&["--mode".into(), "drive".into(), "--private".into(), "notepad".into()]).unwrap();
        let prompt = drive_prompt(&drive);
        assert!(
            prompt.contains("the windows of notepad")
                && prompt.contains("Esc twice")
                && prompt.ends_with("Type yes to allow this run: ")
        );
    }

    #[test]
    fn real_backends_say_where_they_run() {
        #[cfg(not(windows))]
        assert!(
            real(&runner::parse_args(&[]).unwrap(), |_| {})
                .unwrap_err()
                .contains("Windows only")
        );
    }
}
