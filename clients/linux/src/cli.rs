//! The `freefall-linux` command line.
//!
//! ```text
//! freefall-linux [--fake] [--brain URL] [--text "..."] [--mode dry-run|background|drive]
//!                [--private APP] [--seconds N] [--without-esc-monitor]
//! ```
//!
//! Dry-run is the default. `--fake` runs the shared fake backends (see
//! `freefall_client_core::runner`). Without it the Linux backends for the
//! running session are used. `--private APP` binds the session to one running
//! application (pid plus start time), found by its AT-SPI or process name.
//! Background and Drive modes need the Esc-twice monitor and refuse to start
//! without it. `--without-esc-monitor` lets Background mode run anyway (it
//! acts only inside the bound app, through accessibility); Drive mode never
//! runs without it and asks for consent on the terminal first. Confirmations
//! from the brain are always denied (no UI here).
//!
//! On Wayland the monitor reads /dev/input, which needs the `input` group.
//! Every program the user runs can then read the keyboard, not only Freefall.
//! Prefer an X11 session, or grant this knowingly.

#[cfg(target_os = "linux")]
use std::io::{BufRead, IsTerminal, Write};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::{CaptureScope, TargetBinding};
use freefall_client_core::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use freefall_client_core::safety::Decision;
use freefall_client_core::session::{Client, ClientConfig};
use freefall_client_core::transport::WsTransport;

use crate::Watch;

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// Background mode without the Esc-twice monitor, chosen explicitly.
    pub without_esc_monitor: bool,
}

pub const USAGE: &str = "usage: freefall-linux [--fake] [--brain URL] [--text TEXT] \
[--mode dry-run|background|drive] [--private APP] [--seconds N] [--without-esc-monitor]";

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args { brain: DEFAULT_BRAIN_URL.into(), text: None, mode: Mode::DryRun, private: None, fake: false, seconds: 60, without_esc_monitor: false };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--without-esc-monitor" => a.without_esc_monitor = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    if a.mode == Mode::Background && a.private.is_none() {
        return Err("background mode acts inside one app: name it with --private APP".into());
    }
    if a.fake && a.mode == Mode::Drive {
        return Err("drive mode does not run with --fake".into());
    }
    if a.without_esc_monitor && a.mode == Mode::Drive {
        return Err("drive mode always needs the Esc-twice monitor".into());
    }
    Ok(a)
}

/// Background and Drive act on the desktop: they stop on Esc twice, so they
/// need the monitor. Background may run without it only when asked for.
pub fn check_monitor(mode: Mode, have_monitor: bool, without_esc_monitor: bool) -> Result<(), String> {
    match mode {
        Mode::DryRun => Ok(()),
        _ if have_monitor => Ok(()),
        Mode::Background if without_esc_monitor => {
            eprintln!("warning: running without the Esc-twice monitor (--without-esc-monitor)");
            Ok(())
        }
        Mode::Background => Err("background mode needs the Esc-twice monitor, which could not start. \
On Wayland it reads /dev/input (the input group, which lets every program of this user read the keyboard). \
Pass --without-esc-monitor to run without it."
            .into()),
        Mode::Drive => Err("drive mode needs the Esc-twice monitor, which could not start".into()),
    }
}

/// Drive mode moves the real pointer and keyboard. Ask on the terminal.
#[cfg(target_os = "linux")]
fn drive_consent() -> Result<(), String> {
    let stdin = std::io::stdin();
    if !stdin.is_terminal() {
        return Err("drive mode needs consent on a terminal; none is attached".into());
    }
    eprint!(
        "Drive mode moves your pointer and types on your keyboard.\n\
         Press Esc twice to stop everything; touching the mouse or keyboard pauses it.\n\
         Type yes to allow: "
    );
    std::io::stderr().flush().ok();
    let mut line = String::new();
    stdin.lock().read_line(&mut line).map_err(|e| e.to_string())?;
    if line.trim().eq_ignore_ascii_case("yes") { Ok(()) } else { Err("drive mode not allowed".into()) }
}

pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    if a.fake {
        return freefall_client_core::runner::main(crate::CLIENT_NAME, crate::real_backends);
    }
    match real(&a) {
        Ok(lines) => {
            for l in lines {
                println!("{l}");
            }
            0
        }
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

#[cfg(target_os = "linux")]
fn real(a: &Args) -> Result<Vec<String>, String> {
    let target = match &a.private {
        Some(name) => Some((crate::wiring::find_app(name)?, name.clone())),
        None => None,
    };
    if a.mode == Mode::Drive {
        drive_consent()?;
    }
    let (backends, watch) = crate::wiring::backends(a.mode, target.as_ref().map(|t| (t.0, t.1.as_str())))?;
    check_monitor(a.mode, watch.is_some(), a.without_esc_monitor)?;
    run(a, target, backends, watch)
}

#[cfg(not(target_os = "linux"))]
fn real(_: &Args) -> Result<Vec<String>, String> {
    Err("the Linux backends run on Linux only; use --fake here".into())
}

/// Connect, send one request, answer the brain until the task ends, the user
/// presses Esc twice, or time is up.
pub fn run(a: &Args, target: Option<(TargetBinding, String)>, backends: Backends, mut watch: Option<Box<dyn Watch>>) -> Result<Vec<String>, String> {
    let mut cfg = ClientConfig::new(crate::CLIENT_NAME);
    cfg.mode = a.mode;
    cfg.drive_consent = a.mode == Mode::Drive;
    if let Some((binding, name)) = target {
        cfg.scope = CaptureScope::Private { display: 1, binding, name };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    let created = c.start(Duration::from_secs(5))?;
    let mut out = vec![format!("session {} with {}", created.session, created.brain)];
    c.capture_once()?;
    if let Some(text) = &a.text {
        c.send_text(text)?;
    }
    let deadline = Instant::now() + Duration::from_secs(a.seconds);
    let mut last_frame = Instant::now();
    let mut ended = a.text.is_none();
    while Instant::now() < deadline && !ended && !c.stopped() {
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100))?
            && matches!(t.state.as_str(), "done" | "stopped")
        {
            ended = true;
        }
        if let Some(w) = watch.as_mut() {
            for e in w.poll() {
                if c.on_user_event(e)? == Decision::KillAll {
                    out.push("stopped: Esc twice".into());
                }
            }
        }
        if last_frame.elapsed() >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = Instant::now();
        }
    }
    for r in &c.results {
        out.push(format!("{} ok={} {}", r.cmd_id, r.ok, r.error.clone().unwrap_or_default()));
    }
    out.extend(c.said.iter().map(|s| format!("say: {s}")));
    if !ended && !c.stopped() {
        out.push("timed out before the task ended".into());
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn parses_modes_and_refuses_unsafe_combinations() {
        let a = parse_args(&s(&["--text", "hi"])).unwrap();
        assert_eq!((a.mode, a.fake, a.brain.as_str()), (Mode::DryRun, false, DEFAULT_BRAIN_URL));
        assert!(parse_args(&s(&["--mode", "background"])).is_err());
        assert_eq!(parse_args(&s(&["--mode", "background", "--private", "gedit"])).unwrap().private.as_deref(), Some("gedit"));
        assert_eq!(parse_args(&s(&["--mode", "drive"])).unwrap().mode, Mode::Drive);
        assert!(parse_args(&s(&["--mode", "drive", "--fake"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert!(parse_args(&s(&["--mode", "drive", "--without-esc-monitor"])).is_err());
        assert!(parse_args(&s(&["--mode", "background", "--private", "x", "--without-esc-monitor"])).unwrap().without_esc_monitor);
    }

    #[test]
    fn acting_modes_need_the_monitor() {
        assert!(check_monitor(Mode::DryRun, false, false).is_ok());
        assert!(check_monitor(Mode::Background, false, false).is_err());
        assert!(check_monitor(Mode::Background, false, true).is_ok());
        assert!(check_monitor(Mode::Background, true, false).is_ok());
        assert!(check_monitor(Mode::Drive, false, true).is_err());
        assert!(check_monitor(Mode::Drive, true, false).is_ok());
    }
}
