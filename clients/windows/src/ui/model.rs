//! What the Windows app shows, as one model: the brain's status, the mode,
//! the task running now with its steps, the latest answer, recent tasks.
//! The session worker ([`super::worker`]) sends [`SessionEvent`]s; the
//! window code calls [`Model::apply`] and redraws. Same states and words as
//! the macOS app's `AppState`.

use freefall_client_core::lines::{self, Line};
use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};

use super::theme::BuddyState;

/// What the session worker reports, in order.
#[derive(Debug, Clone, PartialEq)]
pub enum SessionEvent {
    Connecting,
    Connected {
        brain: String,
    },
    Unreachable {
        note: String,
    },
    /// The user asked; the session is starting.
    Submitted {
        text: String,
    },
    TaskUpdated {
        title: String,
        state: String,
    },
    Label {
        label: String,
        detail: Option<String>,
    },
    /// The brain sent a command; it is about to run.
    Planned {
        cmd_id: String,
        line: String,
    },
    Result {
        cmd_id: String,
        ok: bool,
        error: Option<String>,
    },
    Said {
        text: String,
    },
    Confirm {
        summary: String,
        approved: bool,
    },
    /// The task is over: done (`error` None), stopped by the user, or failed.
    Ended {
        error: Option<String>,
        stopped: bool,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Status {
    #[default]
    Off,
    Connecting,
    Unreachable,
    Connected,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum StepStatus {
    Todo,
    Active,
    Waiting,
    Done,
    Failed,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Step {
    pub id: String,
    pub line: String,
    pub text: String,
    pub status: StepStatus,
    /// How long it took, once finished.
    pub seconds: f64,
    started: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Task {
    pub title: String,
    /// App clock (seconds) when it was asked.
    pub started: f64,
    pub steps: Vec<Step>,
}

/// A finished task, kept in `%APPDATA%\Freefall\history.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Record {
    pub title: String,
    /// Unix seconds.
    pub started: i64,
    pub duration: f64,
    pub landed: bool,
    #[serde(default)]
    pub steps: Vec<String>,
    /// Each step's seconds, as `steps`.
    #[serde(default)]
    pub step_seconds: Vec<f64>,
    /// The command lines as the brain sent them (for Copy log).
    #[serde(default)]
    pub lines: Vec<String>,
    #[serde(default)]
    pub mode: String,
}

/// How many finished tasks the history file keeps.
pub const HISTORY_LIMIT: usize = 200;
/// How many the popover lists under Recent.
pub const RECENT_SHOWN: usize = 4;

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Model {
    pub status: Status,
    pub brain: Option<String>,
    pub brain_note: Option<String>,
    pub mode: Mode,
    /// The app Background mode acts in: the one in front when the popover opened.
    pub target_app: Option<String>,
    pub buddy: BuddyState,
    pub buddy_text: String,
    /// App clock when the Drop's state last changed.
    pub buddy_since: f64,
    pub current: Option<Task>,
    pub history: Vec<Record>,
    pub answer: Option<String>,
    pub answer_is_problem: bool,
    pub answer_note: Option<String>,
    pub notice: Option<String>,
    /// The shortcut that opens the ask box, in words ("Ctrl+Space").
    pub hotkey: String,
    /// The accepted disclosure covers everyone who would receive data now.
    pub consent: bool,
    /// Who receives data with the selected model (`disclosure::recipients`).
    pub recipients: Vec<String>,
    /// The disclosure text for them, and who is new since the last "I understand".
    pub disclosure: String,
    pub disclosure_new: Option<String>,
    /// The selected model cannot do real work: what to offer instead.
    pub offer: Option<super::choice::Offer>,
    pub field_focused: bool,
    pub hover: Option<super::draw::Hit>,
}

impl Model {
    pub fn new(hotkey: &str, consent: bool, history: Vec<Record>) -> Model {
        Model {
            hotkey: hotkey.to_string(),
            consent,
            history,
            ..Model::default()
        }
    }

    pub fn busy(&self) -> bool {
        self.current.is_some()
    }

    /// The header's status words and their dot.
    pub fn status_word(&self) -> (String, StatusDot) {
        match self.status {
            Status::Off => ("Not connected".into(), StatusDot::Ink3),
            Status::Connecting => ("Connecting".into(), StatusDot::Hold),
            Status::Unreachable => ("Not reachable".into(), StatusDot::Cutaway),
            Status::Connected => match self.buddy {
                BuddyState::Idle | BuddyState::Done => ("Ready".into(), StatusDot::Landed),
                s => (s.word().into(), StatusDot::State(s)),
            },
        }
    }

    /// What is shared, and with whom, in the words of the macOS app.
    pub fn sending_text(&self) -> String {
        let to = super::disclosure::list(&self.recipients);
        let local = self.recipients.is_empty();
        match (self.mode, &self.target_app) {
            (Mode::Background, Some(app)) if local => format!("Private: only {app}, and it stays on this PC"),
            (Mode::Background, Some(app)) => {
                if self.busy() {
                    format!("Private: sending only {app} to {to}")
                } else {
                    format!("Private: {app} only, shared with {to} when you ask")
                }
            }
            (Mode::Background, None) => "Background: click into an app, then open Freefall".into(),
            _ if local => "Your screen and app text stay on this PC".into(),
            _ if self.busy() => format!("Sending your screen and app text to {to}"),
            _ => format!("Shared with {to} when you ask: your screen and app text"),
        }
    }

    pub fn set_buddy(&mut self, s: BuddyState, text: &str, now: f64) {
        if self.buddy != s || self.buddy_text != text {
            self.buddy = s;
            self.buddy_text = text.to_string();
            self.buddy_since = now;
        }
    }

    /// Done and Error fall back to idle after a moment, as on macOS.
    pub fn tick(&mut self, now: f64) {
        if matches!(self.buddy, BuddyState::Done | BuddyState::Error) && now - self.buddy_since > 2.5 {
            self.set_buddy(BuddyState::Idle, "", now);
        }
    }

    /// `now` is the app clock in seconds, `unix` the wall clock.
    pub fn apply(&mut self, e: SessionEvent, now: f64, unix: i64) {
        match e {
            SessionEvent::Connecting => {
                self.status = Status::Connecting;
            }
            SessionEvent::Connected { brain } => {
                self.status = Status::Connected;
                self.brain = Some(brain);
                self.brain_note = None;
            }
            SessionEvent::Unreachable { note } => {
                self.status = Status::Unreachable;
                self.brain_note = Some(note);
            }
            SessionEvent::Submitted { text } => {
                self.answer = None;
                self.answer_note = None;
                self.current = Some(Task {
                    title: short_title(&text),
                    started: now,
                    steps: Vec::new(),
                });
                self.set_buddy(BuddyState::Thinking, "Thinking", now);
            }
            SessionEvent::TaskUpdated { title, state } => {
                if let Some(t) = self.current.as_mut()
                    && !title.trim().is_empty()
                    && state != "done"
                {
                    t.title = short_title(&title);
                }
            }
            SessionEvent::Label { label, detail } => {
                let s = BuddyState::from_label(&label);
                if self.current.is_some() || s != BuddyState::Idle {
                    let text = detail
                        .filter(|d| !d.trim().is_empty())
                        .unwrap_or_else(|| s.word().to_string());
                    self.set_buddy(s, &pill_words(&text), now);
                }
            }
            SessionEvent::Planned { cmd_id, line } => {
                if let (Some(t), Some(text)) = (self.current.as_mut(), step_words(&line)) {
                    t.steps.push(Step {
                        id: cmd_id,
                        line,
                        text,
                        status: StepStatus::Todo,
                        seconds: 0.0,
                        started: now,
                    });
                    mark_active(t);
                }
            }
            SessionEvent::Result { cmd_id, ok, .. } => {
                if let Some(t) = self.current.as_mut() {
                    let prev_end = t
                        .steps
                        .iter()
                        .filter(|s| matches!(s.status, StepStatus::Done | StepStatus::Failed))
                        .map(|s| s.started + s.seconds)
                        .fold(t.started, f64::max);
                    if let Some(s) = t.steps.iter_mut().find(|s| s.id == cmd_id) {
                        let from = s.started.max(prev_end);
                        s.started = from;
                        s.seconds = (now - from).max(0.0);
                        s.status = if ok { StepStatus::Done } else { StepStatus::Failed };
                    }
                    mark_active(t);
                }
            }
            SessionEvent::Said { text } => {
                if !text.trim().is_empty() {
                    self.answer = Some(text);
                    self.answer_is_problem = false;
                }
            }
            SessionEvent::Confirm { summary, approved } => {
                if !approved {
                    self.notice = Some(format!(
                        "Freefall asked to confirm \u{201C}{summary}\u{201D}. Confirmations aren't on Windows yet, so it was declined."
                    ));
                }
            }
            SessionEvent::Ended { error, stopped } => {
                let Some(mut t) = self.current.take() else { return };
                for s in t.steps.iter_mut() {
                    if matches!(s.status, StepStatus::Active | StepStatus::Waiting) {
                        s.status = StepStatus::Todo;
                    }
                }
                let landed = error.is_none() && !stopped;
                self.history.insert(
                    0,
                    Record {
                        title: t.title.clone(),
                        started: unix - (now - t.started).round() as i64,
                        duration: (now - t.started).max(0.0),
                        landed,
                        steps: t.steps.iter().map(|s| s.text.clone()).collect(),
                        step_seconds: t.steps.iter().map(|s| s.seconds).collect(),
                        lines: t.steps.iter().map(|s| s.line.clone()).collect(),
                        mode: mode_title(self.mode).to_string(),
                    },
                );
                self.history.truncate(HISTORY_LIMIT);
                if stopped {
                    self.set_buddy(BuddyState::Idle, "", now);
                } else if let Some(err) = error {
                    self.answer = Some(problem_words(&err));
                    self.answer_is_problem = true;
                    self.set_buddy(BuddyState::Error, &pill_words(&problem_words(&err)), now);
                } else {
                    self.set_buddy(BuddyState::Done, "Done", now);
                }
            }
        }
    }

    pub fn recent(&self) -> &[Record] {
        &self.history[..self.history.len().min(RECENT_SHOWN)]
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatusDot {
    Ink3,
    Hold,
    Cutaway,
    Landed,
    State(BuddyState),
}

/// The first unfinished step runs now.
fn mark_active(t: &mut Task) {
    let mut first = true;
    for s in t.steps.iter_mut() {
        if matches!(s.status, StepStatus::Todo | StepStatus::Active) {
            s.status = if first { StepStatus::Active } else { StepStatus::Todo };
            first = false;
        }
    }
}

/// A task title: the request on one line, 60 characters at most.
pub fn short_title(text: &str) -> String {
    let one: String = text.split_whitespace().collect::<Vec<_>>().join(" ");
    cut_words(&one, 60)
}

/// A few plain words on the pill: 40 characters at most, never cut mid-word.
pub fn pill_words(text: &str) -> String {
    cut_words(text.trim(), 40)
}

fn cut_words(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }
    let cut: String = text.chars().take(max).collect();
    let at = cut.rfind(' ').filter(|&i| i > max / 2).unwrap_or(cut.len());
    format!("{}\u{2026}", cut[..at].trim_end())
}

/// Plain words for a failure the user sees.
pub fn problem_words(err: &str) -> String {
    let e = err.trim();
    if e.contains("timed out") {
        return "It took too long, so Freefall stopped. Try a smaller step.".into();
    }
    if e.starts_with("cannot reach the brain") {
        return "Freefall can't reach its brain on this PC. Start it, then try again.".into();
    }
    if e == "task stopped" {
        return "The brain stopped this task.".into();
    }
    e.to_string()
}

/// A step in words, as the Mac app says it ("Clicked", "Typed \"Jev\"").
/// None for bookkeeping lines the user doesn't need to see.
pub fn step_words(line: &str) -> Option<String> {
    let verb = line.split_whitespace().next().unwrap_or("");
    let quoted = || {
        let rest = line.trim_start()[verb.len()..].trim();
        rest.trim_matches('"').to_string()
    };
    match verb {
        "task" | "note" => return None,
        "say" => return Some(format!("Said \u{201C}{}\u{201D}", quoted())),
        "done" => {
            let t = quoted();
            return Some(if t.is_empty() { "Done".into() } else { t });
        }
        "inspect" => return Some("Looked closer".into()),
        "point" => {
            let t = quoted();
            let label = t.rsplit('"').next().unwrap_or("").trim();
            return Some(
                if label.is_empty() || label.chars().all(|c| c.is_ascii_digit() || c == ' ' || c == '#') {
                    "Pointed".into()
                } else {
                    format!("Pointed at \u{201C}{label}\u{201D}")
                },
            );
        }
        _ => {}
    }
    Some(match lines::parse(line) {
        Ok(Line::Type { text }) | Ok(Line::TypeElement { text, .. }) => format!("Typed \u{201C}{text}\u{201D}"),
        Ok(Line::Click { count: 2, .. }) | Ok(Line::Double { .. }) => "Double-clicked".into(),
        Ok(Line::Click { .. }) => "Clicked".into(),
        Ok(Line::Press { keys }) => format!("Pressed {}", keys.join("+")),
        Ok(Line::Scroll { .. }) => "Scrolled".into(),
        Ok(Line::Drag { .. }) => "Dragged".into(),
        Ok(Line::Move { .. }) => "Moved".into(),
        Ok(Line::Wait { ms }) => format!("Waited {ms} ms"),
        Ok(Line::PressElement { .. }) => "Pressed".into(),
        Ok(Line::FocusElement { .. }) => "Focused".into(),
        Ok(Line::Open { target }) => format!("Opened {target}"),
        Ok(Line::Hold { key }) => format!("Held {key}"),
        Ok(Line::Release { key }) => format!("Let go of {key}"),
        _ => line.to_string(),
    })
}

/// "0:07"
pub fn elapsed(s: f64) -> String {
    let s = s.max(0.0) as u64;
    format!("{}:{:02}", s / 60, s % 60)
}

/// "0.9 s", "12 s", "3 min", "2 h"
pub fn format_duration(s: f64) -> String {
    if s < 10.0 {
        format!("{s:.1} s")
    } else if s < 60.0 {
        format!("{s:.0} s")
    } else if s < 3600.0 {
        format!("{:.0} min", s / 60.0)
    } else {
        format!("{:.0} h", s / 3600.0)
    }
}

/// "5 m", "3 h", "2 d"
pub fn ago(started: i64, unix_now: i64) -> String {
    let s = (unix_now - started).max(0);
    if s < 3600 {
        format!("{} m", (s / 60).max(1))
    } else if s < 86400 {
        format!("{} h", s / 3600)
    } else {
        format!("{} d", s / 86400)
    }
}

pub fn mode_title(m: Mode) -> &'static str {
    match m {
        Mode::DryRun => "Dry-run",
        Mode::Background => "Background",
        Mode::Drive => "Drive",
        Mode::Guide => "Guide",
    }
}

pub fn mode_note(m: Mode) -> &'static str {
    match m {
        Mode::DryRun => "Shows what it would do. Nothing is clicked.",
        Mode::Background => "Acts in your apps while you keep working. Your pointer stays put.",
        Mode::Drive => "Uses your real mouse and keyboard. Move to take over.",
        Mode::Guide => "Explains, points and draws. You do the clicking; it never acts.",
    }
}

pub const MODES: [Mode; 4] = [Mode::DryRun, Mode::Background, Mode::Drive, Mode::Guide];

#[cfg(test)]
mod tests {
    use super::*;

    fn run(m: &mut Model, events: Vec<SessionEvent>) {
        for (i, e) in events.into_iter().enumerate() {
            m.apply(e, i as f64, 1_000_000 + i as i64);
        }
    }

    #[test]
    fn a_task_moves_from_now_to_recent() {
        let mut m = Model::new("Ctrl+Space", true, Vec::new());
        run(
            &mut m,
            vec![
                SessionEvent::Connected { brain: "demo".into() },
                SessionEvent::Submitted {
                    text: "search   for Jev".into(),
                },
                SessionEvent::Label {
                    label: "Working".into(),
                    detail: None,
                },
                SessionEvent::Planned {
                    cmd_id: "c1".into(),
                    line: "click 10 20".into(),
                },
                SessionEvent::Planned {
                    cmd_id: "c2".into(),
                    line: "type \"Jev\"".into(),
                },
                SessionEvent::Planned {
                    cmd_id: "c3".into(),
                    line: "task done 1".into(),
                },
            ],
        );
        let t = m.current.as_ref().unwrap();
        assert_eq!(t.title, "search for Jev");
        assert_eq!(
            t.steps.iter().map(|s| (s.text.as_str(), s.status)).collect::<Vec<_>>(),
            vec![
                ("Clicked", StepStatus::Active),
                ("Typed \u{201C}Jev\u{201D}", StepStatus::Todo)
            ]
        );
        assert_eq!(m.buddy, BuddyState::Working);
        assert_eq!(m.status_word().0, "Working");
        m.apply(
            SessionEvent::Result {
                cmd_id: "c1".into(),
                ok: true,
                error: None,
            },
            7.0,
            1_000_007,
        );
        assert_eq!(m.current.as_ref().unwrap().steps[1].status, StepStatus::Active);
        m.apply(
            SessionEvent::Said {
                text: "Found it".into(),
            },
            8.0,
            1_000_008,
        );
        m.apply(
            SessionEvent::Ended {
                error: None,
                stopped: false,
            },
            9.0,
            1_000_009,
        );
        assert!(m.current.is_none());
        assert_eq!(m.recent()[0].title, "search for Jev");
        assert!(m.recent()[0].landed);
        assert_eq!(m.answer.as_deref(), Some("Found it"));
        assert_eq!(m.buddy, BuddyState::Done);
        m.tick(20.0);
        assert_eq!(m.buddy, BuddyState::Idle);
        assert_eq!(m.status_word().0, "Ready");
    }

    #[test]
    fn a_failure_is_said_plainly() {
        let mut m = Model::new("Ctrl+Space", true, Vec::new());
        run(
            &mut m,
            vec![
                SessionEvent::Submitted { text: "x".into() },
                SessionEvent::Ended {
                    error: Some("cannot reach the brain: refused".into()),
                    stopped: false,
                },
            ],
        );
        assert!(m.answer_is_problem);
        assert!(m.answer.unwrap().contains("can't reach its brain"));
        assert!(!m.history[0].landed);
        assert_eq!(m.buddy, BuddyState::Error);
    }

    #[test]
    fn words_for_lines() {
        assert_eq!(step_words("press ctrl+s").unwrap(), "Pressed ctrl+s");
        assert_eq!(step_words("wait 300").unwrap(), "Waited 300 ms");
        assert_eq!(step_words("say \"hi there\"").unwrap(), "Said \u{201C}hi there\u{201D}");
        assert_eq!(step_words("note \"x\""), None);
        assert_eq!(elapsed(67.0), "1:07");
        assert_eq!(format_duration(0.94), "0.9 s");
        assert_eq!(ago(0, 7200), "2 h");
        assert_eq!(
            pill_words("one two three four five six seven eight nine ten eleven"),
            "one two three four five six seven eight\u{2026}"
        );
    }

    #[test]
    fn sharing_is_named() {
        let mut m = Model::new("Ctrl+Space", true, Vec::new());
        assert_eq!(m.sending_text(), "Your screen and app text stay on this PC");
        m.recipients = vec!["Anthropic".into(), "OpenAI".into()];
        assert_eq!(
            m.sending_text(),
            "Shared with Anthropic and OpenAI when you ask: your screen and app text"
        );
        m.mode = Mode::Background;
        m.target_app = Some("Notepad".into());
        assert_eq!(
            m.sending_text(),
            "Private: Notepad only, shared with Anthropic and OpenAI when you ask"
        );
    }
}
