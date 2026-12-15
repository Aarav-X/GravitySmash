//! The `freefall-linux` command line.
//!
//! ```text
//! freefall-linux [--fake] [--brain URL] [--text "..."] [--mode dry-run|background|drive]
//!                [--private APP] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` runs the shared fake backends (see
//! `freefall_client_core::runner`). Without it the Linux backends for the
//! running session are used. `--private APP` binds the session to one running
//! application (pid plus start time), found by its AT-SPI or process name.
//! Drive mode asks for consent on the terminal first and needs the Esc-twice
//! monitor; confirmations from the brain are always denied (no UI here).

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
}

pub const USAGE: &str = "usage: freefall-linux [--fake] [--brain URL] [--text TEXT] \
[--mode dry-run|background|drive] [--private APP] [--seconds N]";

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args { brain: DEFAULT_BRAIN_URL.into(), text: None, mode: Mode::DryRun, private: None, fake: false, seconds: 60 };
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
    Ok(a)
}

/// Drive mode moves the real pointer and keyboard. Ask on the terminal.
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
    let (backends, watch) = crate::wiring::backends(a.mode, target.as_ref().map(|t| t.0))?;
    if a.mode == Mode::Drive && watch.is_none() {
        return Err("drive mode needs the Esc-twice monitor, which could not start".into());
    }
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
    }
}
