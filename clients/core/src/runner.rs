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
    exit_code(run_with_output(client_name, &a, backends, RunHooks::fake(), |line| {
        println!("{line}")
    }))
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
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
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
    output(format!("session {} with {}", created.session, created.brain));
    let sent = c.capture_once()?;
    for line in log_lines("capture", c.log.drain(..)) {
        output(line);
    }
    if !sent {
        // A refused first capture (Private-mode plan or guard) used to leave
        // no trace: the run exited 0 with nothing on screen (#793).
        output("first capture sent no frame".into());
    }
    let outcome = match &a.text {
        None => {
            output("no --text: connection check only".into());
            Ok(())
        }
        Some(text) => {
            c.send_text(text)?;
            let start = Instant::now();
            wait_for_task(&mut c, text, Duration::from_secs(a.seconds), || start.elapsed())
        }
    };
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    // Windows Background input refusals, one hint per command (public #900).
    for hint in c.refusal_hints() {
        output(hint);
    }
    // The rest of the session log: capture refusals, brain errors,
    // confirmations and release failures (public #907, #806).
    for line in log_lines("log", c.log.drain(..)) {
        output(line);
    }
    outcome
}

/// Session log lines for the terminal, each with `prefix`. A run whose
/// target stays hidden logs the same refusal on every capture, so repeats
/// in a row print once with a count.
pub fn log_lines(prefix: &str, log: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut runs: Vec<(String, usize)> = Vec::new();
    for line in log {
        match runs.last_mut() {
            Some((last, n)) if *last == line => *n += 1,
            _ => runs.push((line, 1)),
        }
    }
    runs.into_iter()
        .map(|(line, n)| match n {
            1 => format!("{prefix}: {line}"),
            n => format!("{prefix}: {line} (x{n})"),
        })
        .collect()
}

/// Where a submitted request ends. A `task.updated` describes the task list,
/// not the request: the planner's own `task done` lines mark tasks done (its
/// own task among them) long before its last line ran. So a run that showed a
/// busy label (Thinking) ends at the next idle label (Listening or Paused),
/// with the state of the request's task. Instant commands show Working while
/// their lines run and end the same way. Peers that send no busy label, and an
/// instant command refused before it acts, end on that task's done or stopped
/// as before. The idle
/// label the brain sends on connect, before any busy one, ends nothing.
struct RunEnd<'a> {
    /// The submitted text: the request's task is the first active one with this title.
    text: &'a str,
    /// That task's id, once seen.
    ours: Option<serde_json::Value>,
    /// Its latest state; before it is known, the latest done or stopped of a
    /// task with the request's title.
    state: Option<String>,
    /// A busy label came after the last idle one.
    busy: bool,
    /// A busy label or the request's task came: the request started.
    started: bool,
}

impl<'a> RunEnd<'a> {
    fn new(text: &'a str) -> Self {
        RunEnd {
            text,
            ours: None,
            state: None,
            busy: false,
            started: false,
        }
    }

    /// The run's result when `event` ends it.
    fn see(&mut self, event: &BrainEvent) -> Option<Result<(), String>> {
        match event {
            BrainEvent::Label(l) if matches!(l.label.as_str(), "Listening" | "Paused") => {
                // A stop or a cancelled job says idle first and stopped next:
                // then the task's own update ends the run.
                if std::mem::take(&mut self.busy) {
                    return self.outcome();
                }
            }
            BrainEvent::Label(_) => {
                self.busy = true;
                self.started = true;
            }
            BrainEvent::TaskUpdated(t) => {
                if self.ours.is_none() && t.state == "active" && t.title == self.text {
                    self.ours = Some(t.task_id.clone());
                    self.started = true;
                }
                // Another job on this session (an MCP run the brain started
                // in its place) is never this request's result.
                let mine = match &self.ours {
                    Some(id) => *id == t.task_id,
                    None => t.title == self.text,
                };
                if mine && (self.ours.is_some() || matches!(t.state.as_str(), "done" | "stopped")) {
                    self.state = Some(t.state.clone());
                }
                if mine && !self.busy {
                    return self.outcome();
                }
            }
            // The brain refused the request before any task started; nothing
            // else will come. Other errors (a bad event, a busy session) are
            // not definitive and leave the wait alone.
            BrainEvent::Error(e) if !self.started && matches!(e.code.as_str(), "missing_key" | "dry_run_only") => {
                return Some(Err(e.message.clone()));
            }
            _ => {}
        }
        None
    }

    fn outcome(&self) -> Option<Result<(), String>> {
        match self.state.as_deref() {
            Some("done") => Some(Ok(())),
            Some("stopped") => Some(Err("task stopped".into())),
            _ => None,
        }
    }
}

/// Answer the brain until the request `text` ends ([`RunEnd`]). `Ok` when its
/// task is done or the user pressed Esc twice (their own stop, reported as a
/// line); an error when the brain stopped or refused it or `budget` ran out.
/// Polls take the remaining budget, so a huge `--seconds` never overflows an
/// `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    text: &str,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    let mut end = RunEnd::new(text);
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
        if let Some(outcome) = event.as_ref().and_then(|e| end.see(e)) {
            return outcome;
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

    #[test]
    fn log_lines_prefix_each_line_and_count_repeats() {
        // public #907: a hidden Private-mode target logs one refusal per
        // capture; the exit print says it once with a count.
        let log = [
            "no frame: NoTargetWindow",
            "no frame: NoTargetWindow",
            "brain error x: y",
            "no frame: NoTargetWindow",
        ];
        assert_eq!(
            log_lines("log", log.map(String::from)),
            [
                "log: no frame: NoTargetWindow (x2)",
                "log: brain error x: y",
                "log: no frame: NoTargetWindow",
            ]
        );
        assert!(log_lines("capture", Vec::new()).is_empty());
    }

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
            let outcome = wait_for_task(&mut c, "test", budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    const ASK: &str = "What colour is the picture?";

    /// One brain event for [`run_events`]: a label, a task update (id, state,
    /// title), a say line or an error (code, message).
    enum B {
        L(&'static str),
        T(u64, &'static str, &'static str),
        Say,
        E(&'static str, &'static str),
    }
    use B::{E, L, Say, T};

    /// Submit [`ASK`], send `events` as the brain would, and wait. Returns the
    /// outcome, the say lines received and the frames sent while waiting.
    fn run_events(events: &[B], budget: Duration) -> (Result<(), String>, Vec<String>, u32) {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let (backends, h) = fakes::backends(Some(FAKE_TARGET));
        let mut c = Client::new(ClientConfig::new("test"), transport, backends);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        c.send_text(ASK).unwrap();
        for (i, e) in events.iter().enumerate() {
            let (kind, data) = match e {
                L(label) => (ev::LABEL_UPDATED, json!({"label": label})),
                T(id, state, title) => (
                    ev::TASK_UPDATED,
                    json!({"task_id": id, "state": state, "title": title, "notes": [], "origin": "user"}),
                ),
                Say => (ev::SAY, json!({"text": "Your answer is blue"})),
                E(code, message) => (ev::ERROR, json!({"code": code, "message": message})),
            };
            brain
                .send_text(encode(kind, Some("s_1"), 1.0, i as u64 + 2, &data))
                .unwrap();
        }
        let grabs = *h.grabs.borrow();
        // A fake clock: every read moves a quarter second, so frames refresh
        // and the budget runs out without sleeping.
        let mut now = Duration::ZERO;
        let outcome = wait_for_task(&mut c, ASK, budget, || {
            now += Duration::from_millis(250);
            now
        });
        let frames = *h.grabs.borrow() - grabs;
        (outcome, c.said.clone(), frames)
    }

    fn answered(events: &[B]) {
        let (outcome, said, _) = run_events(events, Duration::from_secs(60));
        assert_eq!((outcome, said.len()), (Ok(()), 1));
    }

    fn stopped(events: &[B]) {
        let (outcome, said, _) = run_events(events, Duration::from_secs(60));
        assert_eq!((outcome, said.len()), (Err("task stopped".into()), 0));
    }

    #[test]
    fn a_planned_request_ends_at_idle_not_at_a_task_done() {
        // The brain's order: Listening on connect, the request's task, then
        // Thinking; the planner's lines; the final task update, then Listening.
        // Plain request.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // A second task added and left queued.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(2, "queued", "second job"),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // Another task marked done before the answer.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(2, "queued", "second job"),
            T(2, "done", "second job"),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // The planner marks its own task done first, then answers.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "done", ASK),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // Another task becomes the active one and is done.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(2, "queued", "second job"),
            T(1, "queued", ASK),
            T(2, "active", "second job"),
            T(2, "done", "second job"),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // A note first (the task is sent again), then its own done.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "active", ASK),
            T(1, "done", ASK),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // A second task with the same title.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(2, "queued", ASK),
            T(2, "done", ASK),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // The connect-time Listening arrives after the task, before Thinking.
        answered(&[
            T(1, "active", ASK),
            L("Listening"),
            L("Thinking"),
            T(1, "done", ASK),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        // Task ids count across the brain's sessions.
        answered(&[
            L("Listening"),
            T(7, "active", ASK),
            L("Thinking"),
            T(3, "done", ASK),
            Say,
            T(7, "done", ASK),
            L("Listening"),
        ]);
    }

    #[test]
    fn a_planned_request_that_runs_out_of_turns_fails() {
        // max_turns after the planner's own done: stopped, then Listening.
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "done", ASK),
            T(1, "stopped", ASK),
            L("Listening"),
        ]);
        // ... after another task's done.
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(2, "queued", "second job"),
            T(2, "done", "second job"),
            T(1, "stopped", ASK),
            L("Listening"),
        ]);
        // ... after a note only (this one already failed before).
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "active", ASK),
            T(1, "stopped", ASK),
            L("Listening"),
        ]);
        // Stopped by the app or cancelled: idle first, then the stopped task.
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            L("Paused"),
            T(1, "stopped", ASK),
        ]);
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            L("Listening"),
            T(1, "stopped", ASK),
        ]);
    }

    #[test]
    fn a_stop_after_an_early_done_fails_when_stopped_comes_first() {
        // After the planner's own early done, a stop or a cancel that
        // publishes the stopped task before its idle label fails the run.
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "done", ASK),
            T(1, "stopped", ASK),
            L("Paused"),
        ]);
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "done", ASK),
            T(1, "stopped", ASK),
            L("Listening"),
        ]);
        // An early done, the answer, the final done, then Listening: success.
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Thinking"),
            T(1, "done", ASK),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
    }

    #[test]
    fn an_instant_command_that_shows_working_ends_at_listening() {
        answered(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Working"),
            Say,
            T(1, "done", ASK),
            L("Listening"),
        ]);
        stopped(&[
            L("Listening"),
            T(1, "active", ASK),
            L("Working"),
            T(1, "stopped", ASK),
            L("Listening"),
        ]);
    }

    #[test]
    fn a_done_task_without_the_final_idle_is_still_pending() {
        // The run is not over until Listening: frames keep going, then the budget ends it.
        let (outcome, said, frames) = run_events(
            &[
                L("Listening"),
                T(1, "active", ASK),
                L("Thinking"),
                T(2, "done", "second job"),
                T(1, "done", ASK),
            ],
            Duration::from_secs(3),
        );
        assert_eq!((outcome, said.len()), (Err(TASK_TIMEOUT.into()), 0));
        assert!(frames >= 1);
    }

    #[test]
    fn an_instant_command_ends_on_its_task() {
        // Without a busy label (an instant command refused before it acts, or
        // a peer that sends no labels) the task's update ends the run.
        answered(&[L("Listening"), T(1, "active", ASK), Say, T(1, "done", ASK)]);
        stopped(&[L("Listening"), T(1, "active", ASK), T(1, "stopped", ASK)]);
        // Another task's update does not end it.
        answered(&[T(1, "active", ASK), T(2, "done", "second job"), Say, T(1, "done", ASK)]);
    }

    #[test]
    fn a_request_the_brain_refuses_before_it_starts_fails_at_once() {
        for code in ["missing_key", "dry_run_only"] {
            let message = "No key for the model. Add it in Settings.";
            let (outcome, said, frames) = run_events(&[L("Listening"), E(code, message)], Duration::from_secs(3));
            // The brain's own words, and no frame after the refusal.
            assert_eq!((outcome, said.len(), frames), (Err(message.into()), 0, 0));
        }
        // Other errors, and refusals once the task runs, do not end the wait.
        for events in [
            &[L("Listening"), E("bad_event", "Invalid event or busy session")][..],
            &[
                T(1, "active", ASK),
                L("Thinking"),
                E("missing_key", "No key"),
                L("Listening"),
            ][..],
        ] {
            let (outcome, _, _) = run_events(events, Duration::from_secs(3));
            assert_eq!(outcome, Err(TASK_TIMEOUT.into()));
        }
    }

    #[test]
    fn another_tasks_run_is_not_this_requests_result() {
        // An MCP run_task reached the session first: the brain refuses the
        // request as busy and runs the other job to its end. Its done and the
        // final Listening are not this request's; the budget ends the wait.
        // (Five seconds, so the fake clock reaches the final Listening.)
        let (outcome, said, _) = run_events(
            &[
                L("Listening"),
                T(1, "active", "other job"),
                L("Thinking"),
                E("bad_event", "Invalid event or busy session"),
                Say,
                T(1, "done", "other job"),
                L("Listening"),
            ],
            Duration::from_secs(5),
        );
        assert_eq!((outcome, said.len()), (Err(TASK_TIMEOUT.into()), 1));
        // The request's own task still counts before its id is known, as when
        // its first update is already its done.
        answered(&[L("Listening"), L("Working"), Say, T(1, "done", ASK), L("Listening")]);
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
