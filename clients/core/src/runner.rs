//! The command line both client binaries share.
//!
//! ```text
//! freefall-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // TODO(drive): drive stays refused until (1) a consent flow exists and
    // (2) the drive fixes from the #55 review have run on a real Windows
    // desktop: held keys left out of the modifier guard and released on Esc
    // twice, takeover, a cut-short SendInput and exit (plan::Held,
    // Input::release_all, Client's Drop); takeover firing while a batch runs
    // (Client::poll_user before every command); drive points and keys
    // refused outside the target in Private mode (keys::require_on_target).
    // All are built and tested with fakes; none has run on Windows yet.
    if a.mode == Mode::Drive {
        return Err("drive mode needs the app's consent flow, which this headless client does not have".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    Ok(a)
}

pub const USAGE: &str =
    "usage: --fake [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME] [--seconds N]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

const TASK_TIMEOUT: &str = "timed out before the task ended";

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    match run_cli(client_name, &a, backends, RunHooks::fake()) {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
}

impl RunHooks {
    /// The fake client binds to its fixture and reads no OS user input.
    pub fn fake() -> Self {
        Self {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
        }
    }
}

/// Connect and optionally submit one request. A stopped or unfinished task is
/// an error. Explicitly stopping the client with Esc twice remains a clean exit.
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut out = Vec::new();
    run_into(client_name, a, backends, hooks, &mut out)?;
    Ok(out)
}

/// Print the session's results and replies even when the request fails.
/// The binaries report the error separately on stderr.
pub fn run_cli(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<(), String> {
    let mut out = Vec::new();
    let outcome = run_into(client_name, a, backends, hooks, &mut out);
    for line in out {
        println!("{line}");
    }
    outcome
}

fn run_into(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    out: &mut Vec<String>,
) -> Result<(), String> {
    // Never send a request the client will immediately abandon.
    if a.text.is_some() && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    if let Some(name) = &a.private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    let created = c.start(Duration::from_secs(5))?;
    out.push(format!("session {} with {}", created.session, created.brain));
    let outcome = run_request(&mut c, a);
    finish(&mut c, out);
    outcome
}

fn run_request<T: Transport>(c: &mut Client<T>, a: &Args) -> Result<(), String> {
    // A stop may have arrived during the handshake or the first capture.
    c.poll_user()?;
    if c.stopped() {
        return Ok(());
    }
    let captured = c.capture_once()?;
    c.poll_user()?;
    if c.stopped() {
        return Ok(());
    }
    // A Windows private target may have left the selected display. Do not
    // submit a request or report success without a frame. X11 may still be
    // waiting for the first repaint.
    if !captured
        && c.cfg.platform.as_deref() == Some("windows")
        && let CaptureScope::Private { display, .. } = &c.cfg.scope
    {
        return Err(format!(
            "no first frame from the private app on display {display}. Check that its window is open and visible there."
        ));
    }
    if let Some(text) = &a.text {
        c.send_text(text)?;
        let start = Instant::now();
        wait_for_task(c, Duration::from_secs(a.seconds), || start.elapsed())
    } else {
        Ok(())
    }
}

fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    let mut active_task = None;
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            return Err(TASK_TIMEOUT.into());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        match event {
            // The demo planner refused the request before creating a task.
            Some(BrainEvent::Error(e)) if e.code == "dry_run_only" => return Err(e.message),
            // The brain republishes all tasks, including ones the model added.
            // An instant command can also stop without ever publishing "active".
            Some(BrainEvent::TaskUpdated(t)) if active_task.as_ref().is_none_or(|id| id == &t.task_id) => {
                match t.state.as_str() {
                    "active" => active_task = Some(t.task_id),
                    "done" => return Ok(()),
                    "stopped" => return Err("task stopped".into()),
                    _ => {}
                }
            }
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            return Err(TASK_TIMEOUT.into());
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
}

fn finish<T: Transport>(c: &mut Client<T>, out: &mut Vec<String>) {
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        out.push(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    out.extend(c.said.iter().map(|s| format!("say: {s}")));
    if c.stopped() {
        out.push("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        out.push(format!("released: {}", released.join(", ")));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn windows_private_mode_needs_a_first_frame_even_for_a_connection_check() {
        use crate::privacy::WindowInfo;
        use crate::transport::mem_pair;

        for text in [None, Some("open the menu".into())] {
            let (transport, mut brain) = mem_pair();
            let (mut backends, h) = fakes::backends(Some(FAKE_TARGET));
            // The app was found, but its window is entirely on a different monitor.
            let mut capture = fakes::FakeCapture::new();
            capture.owner = Some(FAKE_TARGET);
            capture.windows.push(WindowInfo {
                owner: FAKE_TARGET,
                rect: [-800.0, 50.0, 640.0, 480.0],
                on_screen: true,
            });
            backends.capture = Box::new(capture);
            let mut cfg = ClientConfig::new("freefall-windows/0.1");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let mut args = parse_args(&s(&["--private", "Fixture", "--seconds", "1"])).unwrap();
            args.text = text;
            assert!(run_request(&mut c, &args).unwrap_err().contains("no first frame"));
            assert_eq!(brain.recv(Duration::ZERO).unwrap(), None, "no frame or request");
            assert!(h.ax_reads.borrow().is_empty() && h.posted.borrow().is_empty());
        }
    }

    #[test]
    fn escape_during_startup_never_submits_the_text() {
        use crate::safety::{UserEvent, UserEventKind};
        use crate::transport::{Incoming, mem_pair};

        for stop_at in [1, 2] {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(None);
            let mut c = Client::new(ClientConfig::new("test"), transport, backends);
            let mut polls = 0;
            c.set_user_monitor(Box::new(move || {
                polls += 1;
                if polls != stop_at {
                    return vec![];
                }
                [1.0, 1.3]
                    .map(|t| UserEvent {
                        kind: UserEventKind::KeyDown { escape: true },
                        tag: 0,
                        t,
                    })
                    .to_vec()
            }));
            let args = parse_args(&s(&["--text", "hi", "--seconds", "1"])).unwrap();
            run_request(&mut c, &args).unwrap();
            assert!(c.stopped());
            assert_eq!(*h.grabs.borrow(), stop_at - 1);
            while let Some(msg) = brain.recv(Duration::ZERO).unwrap() {
                if let Incoming::Text(text) = msg {
                    assert!(!text.contains("input.text.append"));
                }
            }
        }
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[(u64, &str)], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, (id, state)) in states.iter().enumerate() {
                let task = json!({"task_id": id, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&[(1, "done")], u64::MAX, Ok(()), 1);
        check(&[(1, "stopped")], 2, Err("task stopped".into()), 1);
        check(&[(1, "active")], 1, Err("timed out before the task ended".into()), 1);
        check(&[(1, "active"), (1, "done")], 2, Ok(()), 2);
        check(&[(1, "queued"), (1, "stopped")], 2, Err("task stopped".into()), 2);
        check(
            &[(1, "active"), (2, "done"), (1, "stopped")],
            2,
            Err("task stopped".into()),
            2,
        );
        check(&[(1, "active"), (2, "stopped"), (1, "done")], 2, Ok(()), 2);
    }

    #[test]
    fn a_timeout_keeps_the_reply_and_reports_what_was_released() {
        use crate::plan::PlannedEvent;
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let (backends, h) = fakes::backends(None);
        let mut cfg = ClientConfig::new("test");
        cfg.mode = Mode::Drive;
        let mut c = Client::new(cfg, transport, backends);
        h.held
            .borrow_mut()
            .apply(&PlannedEvent::KeyDown { key: "shift".into() });
        let say = json!({"text": "working"});
        brain.send_text(encode(ev::SAY, Some("s_1"), 0.0, 1, &say)).unwrap();
        let budget = Duration::from_secs(1);
        let mut clock = [Duration::ZERO, budget].into_iter();
        let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
        let mut out = Vec::new();
        finish(&mut c, &mut out);
        assert_eq!(outcome, Err(TASK_TIMEOUT.into()));
        assert_eq!(out, ["say: working", "released: shift"]);
        assert!(h.held.borrow().is_empty());
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
