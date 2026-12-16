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
use crate::i18n::{self, Locale};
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
    pub lang: Locale,
}

/// Peek `--lang VALUE` or `--lang=VALUE` before parsing so `--help` and flag
/// errors render in the requested language too.
fn peek_lang(args: &[String], default_locale: Locale) -> Locale {
    let mut i = 0;
    let mut found = None;
    while i < args.len() {
        let arg = args[i].as_str();
        if arg == "--lang"
            && let Some(v) = args.get(i + 1)
        {
            found = Some(v.as_str());
            i += 2;
            continue;
        }
        if let Some(v) = arg.strip_prefix("--lang=") {
            found = Some(v);
        }
        i += 1;
    }
    found
        .and_then(|v| Locale::parse_flag(v, |k| std::env::var(k).ok()).ok())
        .unwrap_or(default_locale)
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    parse_args_with_locale(args, Locale::En)
}

pub fn parse_args_for_cli(args: &[String]) -> Result<Args, String> {
    parse_args_with_locale(args, i18n::detect_from_env())
}

pub fn parse_args_with_locale(args: &[String], default_locale: Locale) -> Result<Args, String> {
    let ui_lang = peek_lang(args, default_locale);
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        lang: ui_lang,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || {
            it.next()
                .cloned()
                .ok_or_else(|| i18n::format(ui_lang, "runner.flag_needs_value", &[("flag", flag.as_str())]))
        };
        if let Some(v) = flag.strip_prefix("--lang=") {
            a.lang = Locale::parse_flag(v, |k| std::env::var(k).ok())?;
            continue;
        }
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => {
                a.mode = Mode::parse(&value()?).ok_or_else(|| i18n::t(ui_lang, "runner.invalid_mode").to_string())?
            }
            "--private" => a.private = Some(value()?),
            "--seconds" => {
                a.seconds = value()?
                    .parse()
                    .map_err(|_| i18n::t(ui_lang, "runner.invalid_seconds").to_string())?
            }
            "--lang" => a.lang = Locale::parse_flag(&value()?, |k| std::env::var(k).ok())?,
            "--fake" => a.fake = true,
            "--help" | "-h" => return Err(i18n::t(ui_lang, "runner.usage").to_string()),
            other => {
                let usage = i18n::t(ui_lang, "runner.usage");
                return Err(i18n::format(
                    ui_lang,
                    "runner.unknown_arg",
                    &[("arg", other), ("usage", usage)],
                ));
            }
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
        return Err(i18n::t(a.lang, "runner.drive_refused").to_string());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err(i18n::t(a.lang, "runner.text_empty").to_string());
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT] [--mode dry-run|background|guide] [--private NAME] [--seconds N] [--lang en|zh-CN|auto]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    exit_code_in(Locale::En, result)
}

pub fn exit_code_in(lang: Locale, result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("{}", i18n::format(lang, "runner.error_prefix", &[("error", &e)]));
            1
        }
    }
}

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args_for_cli(&args) {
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
    exit_code_in(
        a.lang,
        run_with_output(client_name, &a, backends, RunHooks::fake(), |line| println!("{line}")),
    )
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
        return Err(i18n::t(a.lang, "runner.task_timeout").to_string());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    if let Some(name) = &a.private {
        // Select once. Capture still checks the bound instance on every frame.
        let display = if cfg.platform.as_deref() == Some("windows") {
            match backends.capture.displays().as_slice() {
                [] => return Err(i18n::t(a.lang, "runner.no_display").to_string()),
                [only] => only.id,
                displays => private_display(hooks.target, displays, &backends.capture.windows()).ok_or_else(|| {
                    i18n::format(a.lang, "runner.no_visible_window", &[("name", &format!("{name:?}"))])
                })?,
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
    output(i18n::format(
        a.lang,
        "runner.session",
        &[("session", &created.session), ("brain", &created.brain)],
    ));
    c.capture_once()?;
    let outcome = match &a.text {
        None => Ok(()), // a connection check
        Some(text) => {
            c.send_text(text)?;
            let start = Instant::now();
            wait_for_task(&mut c, a.lang, Duration::from_secs(a.seconds), || start.elapsed())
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
        output(i18n::format(a.lang, "runner.say", &[("text", s)]));
    }
    if c.stopped() {
        output(i18n::t(a.lang, "runner.stopped_esc").to_string());
    }
    if !released.is_empty() {
        let joined = released.join(", ");
        output(i18n::format(a.lang, "runner.released", &[("items", &joined)]));
    }
    outcome
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    lang: Locale,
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
                "stopped" => return Err(i18n::t(lang, "runner.task_stopped").to_string()),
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
    Err(i18n::t(lang, "runner.task_timeout").to_string())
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
            let outcome = wait_for_task(&mut c, Locale::En, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err("timed out before the task ended".into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str(), a.lang),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL, Locale::En)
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
    fn lang_flag_localizes_usage_and_errors() {
        let a = parse_args(&s(&["--lang", "zh-CN", "--fake"])).unwrap();
        assert_eq!(a.lang, Locale::ZhCn);
        let eq = parse_args(&s(&["--lang=zh_CN.UTF-8", "--fake"])).unwrap();
        assert_eq!(eq.lang, Locale::ZhCn);
        assert!(
            parse_args(&s(&["--lang", "zh-CN", "--help"]))
                .unwrap_err()
                .contains("用法")
        );
        assert!(
            parse_args(&s(&["--lang", "zh-CN", "--mode", "drive"]))
                .unwrap_err()
                .contains("drive 模式")
        );
    }
}
