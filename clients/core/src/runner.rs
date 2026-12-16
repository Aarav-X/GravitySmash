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
use crate::privacy::{CaptureScope, TargetBinding, private_display};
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

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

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
    exit_code(run_with_stdout(client_name, &a, backends, RunHooks::fake()))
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
    /// The hooks of a `--fake` run: the fake target and no user input.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_stdout`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] with a caller-thread callback. Command results and replies
/// are reported after releasing input, even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    run_session(
        client_name,
        a,
        backends,
        hooks,
        |line| {
            output(line);
            Ok(())
        },
        false,
    )
}

/// Print replies during a task, before the final command results. A blocked
/// reply can delay exit, but cannot delay Esc or keep the session open.
pub fn run_with_stdout(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<(), String> {
    run_session(client_name, a, backends, hooks, stdout_line, true)
}

fn stdout_line(line: String) -> Result<(), String> {
    use std::io::Write;
    let mut out = std::io::stdout().lock();
    writeln!(out, "{line}")
        .and_then(|_| out.flush())
        .map_err(|e| format!("stdout: {e}"))
}

type ReplyWriter = std::thread::JoinHandle<Result<(), String>>;

fn start_replies<T: Transport>(
    c: &mut Client<T>,
    mut write: impl FnMut(String) -> Result<(), String> + Send + 'static,
) -> Option<ReplyWriter> {
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    let writer = std::thread::Builder::new()
        .spawn(move || {
            for text in rx {
                write(format!("say: {text}"))?;
            }
            Ok(())
        })
        .ok()?; // If no thread is available, collect replies as usual.
    c.reply_tx = Some(tx);
    Some(writer)
}

fn run_session(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String) -> Result<(), String>,
    stream_replies: bool,
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    if a.text.is_some() && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    if let Some(name) = &a.private {
        // Select once. Capture still checks the bound instance on every frame.
        let display = if cfg.platform.as_deref() == Some("windows") {
            match backends.capture.displays().as_slice() {
                [] => return Err("no display".into()),
                [only] => only.id,
                displays => private_display(hooks.target, displays, &backends.capture.windows())
                    .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
            }
        } else {
            1
        };
        cfg.scope = CaptureScope::Private {
            display,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(hooks.user_events);
    let created = c.start(Duration::from_secs(5))?;
    output(format!("session {} with {}", created.session, created.brain))?;
    let writer = if stream_replies && a.text.is_some() {
        start_replies(&mut c, stdout_line)
    } else {
        None
    };
    c.capture_once()?;
    let outcome = match &a.text {
        None => Ok(()), // a connection check
        Some(text) => {
            c.send_text(text)?;
            let start = Instant::now();
            wait_for_task(&mut c, Duration::from_secs(a.seconds), || start.elapsed())
        }
    };
    // Always report what happened, preserving a task failure if stdout failed too.
    outcome.and(report(c, writer, output))
}

fn report<T: Transport>(
    mut c: Client<T>,
    writer: Option<ReplyWriter>,
    mut output: impl FnMut(String) -> Result<(), String>,
) -> Result<(), String> {
    // Close the connection and its input monitor before waiting for a slow reader.
    let released = c.release_input();
    let stopped = c.stopped();
    let results = std::mem::take(&mut c.results);
    let mut said = std::mem::take(&mut c.said);
    drop(c);
    if let Some(writer) = writer {
        writer.join().map_err(|_| "reply writer panicked")??;
        for s in said.drain(..) {
            output(format!("say: {s}"))?;
        }
    }
    for r in &results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ))?;
    }
    for s in &said {
        output(format!("say: {s}"))?;
    }
    if stopped {
        output("stopped: Esc pressed twice".into())?;
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")))?;
    }
    Ok(())
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        if let Some(BrainEvent::TaskUpdated(t)) = event {
            match t.state.as_str() {
                "done" => return Ok(()),
                "stopped" => return Err("task stopped".into()),
                _ => {}
            }
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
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
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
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

    #[test]
    fn a_blocked_reply_does_not_block_stop_or_let_later_replies_overtake_it() {
        use crate::protocol::{Envelope, encode, ev};
        use crate::safety::{UserEvent, UserEventKind};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;
        use std::sync::mpsc::sync_channel;

        // A timeout is only a deadlock guard. The writer starts before the
        // second reply and stays blocked until the user takes over.
        let guard = Duration::from_secs(5);
        let (transport, mut brain) = mem_pair();
        let (backends, h) = fakes::backends(None);
        let mut cfg = ClientConfig::new("test");
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        let mut c = Client::new(cfg, transport, backends);
        c.capture_once().unwrap();
        let hold = json!({"cmds":[{"cmd_id":"c1","line":"hold shift","frame_seq":1,"mode":"drive"}]});
        brain.send_text(encode(ev::COMMANDS, None, 0.0, 1, &hold)).unwrap();
        c.pump(guard).unwrap();
        assert_eq!(h.held.borrow().names(), ["shift"]);
        for (i, text) in ["first", "second", "third", "last"].iter().enumerate() {
            brain
                .send_text(encode(ev::SAY, None, 0.0, i as u64 + 2, &json!({"text":text})))
                .unwrap();
        }

        let (ready, started) = sync_channel(1);
        let mut polls = 0;
        c.set_user_monitor(Box::new(move || {
            polls += 1;
            if polls == 2 {
                started.recv_timeout(guard).expect("first reply before the next read");
            }
            if polls == 5 {
                let esc = |t| UserEvent {
                    kind: UserEventKind::KeyDown { escape: true },
                    tag: 0,
                    t,
                };
                return vec![esc(1.0), esc(1.3)];
            }
            vec![]
        }));
        let (record, lines) = std::sync::mpsc::channel();
        let early = record.clone();
        let writer = start_replies(&mut c, move |line| {
            if line == "say: first" {
                ready.send(()).unwrap();
                let mut stops = Vec::new();
                loop {
                    match brain
                        .recv(guard)
                        .unwrap()
                        .expect("release and disconnect while stdout blocks")
                    {
                        Incoming::Text(text) => {
                            let event: Envelope = serde_json::from_str(&text).unwrap();
                            if event.kind == ev::INPUT_NACK {
                                stops.push(json!([event.data["scope"], event.data["released"]]));
                            }
                        }
                        Incoming::Binary(_) => {}
                        Incoming::Closed => break,
                    }
                }
                assert_eq!(stops, [json!(["user-input", ["shift"]]), json!(["escape", []])]);
            }
            early.send(line).unwrap();
            Ok(())
        })
        .unwrap();
        assert_eq!(wait_for_task(&mut c, guard, || Duration::ZERO), Ok(()));
        assert!(c.stopped());
        assert!(h.held.borrow().is_empty());
        report(c, Some(writer), move |line| {
            record.send(line).unwrap();
            Ok(())
        })
        .unwrap();
        assert_eq!(
            lines.into_iter().collect::<Vec<_>>(),
            [
                "say: first",
                "say: second",
                "say: third",
                "say: last",
                "c1 ok=true ",
                "stopped: Esc pressed twice"
            ]
        );
    }

    #[test]
    fn replies_are_printed_once_even_if_the_task_fails() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        for (state, expected) in [
            ("done", Ok(())),
            ("stopped", Err("task stopped".to_owned())),
            ("closed", Err("brain closed the session".to_owned())),
            ("timeout", Err(TASK_TIMEOUT.to_owned())),
        ] {
            let (transport, mut brain) = mem_pair();
            let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
            brain
                .send_text(encode(ev::SAY, None, 0.0, 1, &json!({"text":"答え"})))
                .unwrap();
            if state != "closed" {
                let task = json!({"task_id":1, "title":"test", "state":state});
                brain.send_text(encode(ev::TASK_UPDATED, None, 0.0, 2, &task)).unwrap();
            }
            drop(brain);
            let (record, lines) = std::sync::mpsc::channel();
            let writer = start_replies(&mut c, move |line| {
                record.send(line).unwrap();
                Ok(())
            })
            .unwrap();
            let budget = Duration::from_secs(1);
            let mut ticks = 0;
            let outcome = wait_for_task(&mut c, budget, || {
                ticks += 1;
                if state == "timeout" && ticks > 1 {
                    budget
                } else {
                    Duration::ZERO
                }
            });
            assert_eq!(outcome, expected);
            report(c, Some(writer), |line| panic!("unexpected extra output: {line}")).unwrap();
            assert_eq!(lines.into_iter().collect::<Vec<_>>(), ["say: 答え"]);
        }
    }

    #[test]
    fn a_caller_without_a_writer_still_collects_results_before_replies() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        c.capture_once().unwrap();
        let say = json!({"text":"hello"});
        let cmd = json!({"cmds":[{"cmd_id":"c1","line":r#"say "hello""#,"frame_seq":1}]});
        brain.send_text(encode(ev::SAY, None, 0.0, 1, &say)).unwrap();
        brain.send_text(encode(ev::COMMANDS, None, 0.0, 2, &cmd)).unwrap();
        c.pump(Duration::ZERO).unwrap();
        c.pump(Duration::ZERO).unwrap();
        assert_eq!(c.said, ["hello"]);
        let mut lines = Vec::new();
        report(c, None, |line| {
            lines.push(line);
            Ok(())
        })
        .unwrap();
        assert_eq!(lines, ["c1 ok=true ", "say: hello"]);
    }

    #[test]
    fn a_broken_output_pipe_cannot_interrupt_the_session() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        for i in 1..=4 {
            brain
                .send_text(encode(ev::SAY, None, 0.0, i, &json!({"text":"test"})))
                .unwrap();
        }
        let task = json!({"task_id":1, "title":"test", "state":"stopped"});
        brain.send_text(encode(ev::TASK_UPDATED, None, 0.0, 5, &task)).unwrap();
        drop(brain);
        let writer = start_replies(&mut c, |_| Err("broken pipe".into())).unwrap();
        let outcome = wait_for_task(&mut c, Duration::from_secs(1), || Duration::ZERO);
        assert_eq!(report(c, Some(writer), |_| Ok(())), Err("broken pipe".to_owned()));
        assert_eq!(outcome, Err("task stopped".to_owned()));
    }
}
