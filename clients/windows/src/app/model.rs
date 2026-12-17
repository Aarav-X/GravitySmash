//! What the window shows, OS-neutral: the connection, Live, the
//! conversation, the running task and the confirmations waiting for the
//! user, updated from the session worker ([`Update`]). The UI thread owns it.

use freefall_client_core::protocol::{BrainEvent, ConfirmRequest, Mode};

use super::field::Field;
use super::settings::Settings;

/// UI -> session worker.
#[derive(Debug, Clone, PartialEq)]
pub enum Command {
    /// New settings: a new session when the mode or the shared app changed.
    Configure(Settings),
    /// A typed request.
    Ask(String),
    /// Live on or off.
    Live(bool),
    /// 40 ms of microphone audio, PCM16 24 kHz mono (from the mic thread).
    Audio(Vec<u8>),
    /// The open microphone stopped delivering (unplugged, for one), with the
    /// reason. The mic thread sends it once, never for a normal close.
    MicLost(String),
    /// The user's answer to a confirmation.
    Confirm(String, bool),
    /// The Stop button: what Esc twice does.
    Stop,
    /// Try the brain again now.
    Retry,
    Quit,
}

/// Session worker -> UI.
#[derive(Debug, Clone, PartialEq)]
pub enum Update {
    /// A new session is opening; what the old one showed is over.
    /// `live`: Live carries over (a restart the user asked for), so it shows
    /// as starting until the brain says it is on.
    Connecting {
        live: bool,
    },
    Connected {
        brain: String,
    },
    Unreachable(String),
    /// The app chosen for Private mode has no window on screen.
    NoApp(String),
    Event(BrainEvent),
    Confirm(ConfirmRequest),
    ConfirmGone(String),
    /// Esc twice or Stop ended the session; the worker opens a new one.
    Stopped,
    /// The worker turned Live off itself: the microphone failed, or the
    /// brain started Live after the user had turned it off.
    LiveOff,
    /// A local note for the user (a microphone error, for one).
    Note {
        text: String,
        error: bool,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub enum Conn {
    Connecting,
    Ready,
    Unreachable(String),
    /// The shared app is not open on screen (minimized, closed, another desktop).
    NoApp(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    User,
    Agent,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Turn {
    pub role: Role,
    pub text: String,
    /// Still being heard or said.
    pub partial: bool,
    /// The agent was talked over: the rest was never said.
    pub cut: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Task {
    pub id: String,
    pub title: String,
    pub started: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Confirm {
    pub id: String,
    pub summary: String,
    pub deadline: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Notice {
    pub text: String,
    pub error: bool,
    pub until: f64,
}

/// Live: asked for, on (the brain said so) or off.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Live {
    Off,
    Starting,
    On,
}

/// What the orb shows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mood {
    Idle,
    Listening,
    /// The user is talking.
    Hearing,
    Thinking,
    Working,
    /// The agent is talking.
    Speaking,
    /// A confirmation waits for the user.
    Waiting,
    Error,
}

impl Mood {
    pub fn word(self) -> &'static str {
        match self {
            Mood::Idle => "Off",
            Mood::Listening => "Listening",
            Mood::Hearing => "Hearing you",
            Mood::Thinking => "Thinking",
            Mood::Working => "Working",
            Mood::Speaking => "Speaking",
            Mood::Waiting => "Waiting for you",
            Mood::Error => "Not connected",
        }
    }
}

const KEEP_TURNS: usize = 60;
const KEEP_ENDED: usize = 32;
const NOTICE_S: f64 = 8.0;

#[derive(Debug, Clone)]
pub struct Model {
    pub conn: Conn,
    pub brain: String,
    pub settings: Settings,
    pub live: Live,
    /// The user is talking (Live's voice activity).
    pub hearing: bool,
    /// The speaker is playing the agent's voice (set by the UI from the speaker).
    pub speaking: bool,
    /// Live takes a confirmation's answer by voice. Only the local backend
    /// does (`live.state` provider `local` or `local:...`).
    pub voice_answers: bool,
    /// 0..1, for the orb (set by the UI from the mic and the speaker).
    pub mic_level: f32,
    pub out_level: f32,
    /// The brain's activity label: Listening, Thinking, Working, Paused...
    pub label: String,
    pub turns: Vec<Turn>,
    pub task: Option<Task>,
    /// Tasks of this session already reported as ended, newest last.
    ended: Vec<String>,
    pub confirms: Vec<Confirm>,
    pub notice: Option<Notice>,
    pub draft: Field,
    /// The Drive consent card is showing (Drive was picked, not yet allowed).
    pub drive_prompt: bool,
    /// Seconds since the app started; the UI's clock.
    pub now: f64,
}

impl Model {
    pub fn new(settings: Settings) -> Model {
        Model {
            conn: Conn::Connecting,
            brain: String::new(),
            settings,
            live: Live::Off,
            hearing: false,
            speaking: false,
            voice_answers: false,
            mic_level: 0.0,
            out_level: 0.0,
            label: String::new(),
            turns: Vec::new(),
            task: None,
            ended: Vec::new(),
            confirms: Vec::new(),
            notice: None,
            draft: Field::default(),
            drive_prompt: false,
            now: 0.0,
        }
    }

    pub fn ready(&self) -> bool {
        self.conn == Conn::Ready
    }

    /// Set the clock; expired notices and confirmations go away.
    pub fn tick(&mut self, now: f64) {
        self.now = now;
        if self.notice.as_ref().is_some_and(|n| n.until <= now) {
            self.notice = None;
        }
        // The brain denies a confirmation nobody answered in time.
        self.confirms.retain(|c| c.deadline > now);
    }

    pub fn note(&mut self, text: impl Into<String>, error: bool) {
        self.notice = Some(Notice {
            text: text.into(),
            error,
            until: self.now + NOTICE_S,
        });
    }

    pub fn apply(&mut self, u: Update) {
        match u {
            Update::Connecting { live } => {
                self.conn = Conn::Connecting;
                // The conversation stays; the old session's task, cards and Live do not.
                self.session_ended();
                if live {
                    self.live = Live::Starting;
                }
            }
            Update::Connected { brain } => {
                self.conn = Conn::Ready;
                self.brain = brain;
                if matches!(self.notice, Some(Notice { error: true, .. })) {
                    self.notice = None;
                }
            }
            Update::Unreachable(why) => {
                self.conn = Conn::Unreachable(why);
                self.session_ended();
            }
            Update::NoApp(why) => {
                self.conn = Conn::NoApp(why);
                self.session_ended();
            }
            Update::Stopped => {
                self.session_ended();
                self.note("Stopped. Nothing else runs until you ask again.", false);
            }
            Update::Confirm(r) => {
                if !self.confirms.iter().any(|c| c.id == r.confirm_id) {
                    self.confirms.push(Confirm {
                        id: r.confirm_id,
                        summary: r.summary,
                        deadline: self.now + r.countdown_s.max(1.0),
                    });
                }
            }
            Update::ConfirmGone(id) => self.confirms.retain(|c| c.id != id),
            Update::LiveOff => self.live_off(),
            Update::Note { text, error } => self.note(text, error),
            Update::Event(e) => self.event(e),
        }
    }

    fn session_ended(&mut self) {
        self.live_off();
        self.task = None;
        // Task ids start over in the next session.
        self.ended.clear();
        self.confirms.clear();
        self.label.clear();
    }

    fn live_off(&mut self) {
        self.live = Live::Off;
        self.hearing = false;
        self.voice_answers = false;
        self.end_partials();
    }

    fn event(&mut self, e: BrainEvent) {
        match e {
            BrainEvent::Label(l) => self.label = l.label,
            BrainEvent::Say(s) => {
                // A reply can come as a transcript and as `say`; the same
                // words after a new request are a new reply.
                if !self
                    .turns
                    .iter()
                    .rev()
                    .take(3)
                    .take_while(|t| t.role == Role::Agent)
                    .any(|t| t.text == s.text)
                {
                    self.turn(Role::Agent, &s.text, false);
                }
            }
            BrainEvent::TaskUpdated(t) => {
                let id = t.task_id.to_string();
                match t.state.as_str() {
                    "active" => {
                        // Running again: its end is news again.
                        self.ended.retain(|k| *k != id);
                        if self.task.as_ref().is_none_or(|k| k.id != id) {
                            self.task = Some(Task {
                                id,
                                title: t.title.clone(),
                                started: self.now,
                            });
                        }
                    }
                    // Waiting behind another task: not running, and not over.
                    "queued" => {
                        if self.task.as_ref().is_some_and(|k| k.id == id) {
                            self.task = None;
                        }
                    }
                    state => {
                        if self.task.as_ref().is_some_and(|k| k.id == id) {
                            self.task = None;
                        }
                        // Told once: the brain sends `done` again to add a routine.
                        if self.ended.contains(&id) {
                            return;
                        }
                        self.ended.push(id);
                        let excess = self.ended.len().saturating_sub(KEEP_ENDED);
                        self.ended.drain(..excess);
                        let notes = t.note_lines().join(" ");
                        if !notes.trim().is_empty() {
                            self.turn(Role::Agent, notes.trim(), false);
                        } else if state == "stopped" {
                            self.note(format!("Stopped: {}", t.title), false);
                        }
                    }
                }
            }
            BrainEvent::Error(e) => self.note(e.message, true),
            BrainEvent::LiveState(l) => {
                if l.on {
                    self.live = Live::On;
                    self.voice_answers = l
                        .provider
                        .as_deref()
                        .is_some_and(|p| p == "local" || p.starts_with("local:"));
                } else {
                    self.live_off();
                }
                if let Some(err) = l.error {
                    self.note(format!("Live could not start: {err}"), true);
                }
            }
            BrainEvent::LiveTranscript(t) => {
                let role = if t.role == "user" { Role::User } else { Role::Agent };
                if !t.text.trim().is_empty() {
                    self.turn(role, t.text.trim(), !t.r#final);
                }
            }
            BrainEvent::LiveActivity(a) => {
                if a.who == "user" {
                    self.hearing = a.active;
                }
                if a.interrupted
                    && let Some(t) = self.turns.last_mut().filter(|t| t.role == Role::Agent && t.partial)
                {
                    t.partial = false;
                    t.cut = true;
                }
            }
            _ => {}
        }
    }

    /// The newest turn of `role` grows while it is partial; otherwise a new
    /// turn starts.
    fn turn(&mut self, role: Role, text: &str, partial: bool) {
        // A partial turn of the other side ends where this one starts.
        if let Some(i) = self.turns.iter().rposition(|t| t.partial && t.role == role) {
            let t = &mut self.turns[i];
            t.text = text.to_string();
            t.partial = partial;
        } else {
            self.turns.push(Turn {
                role,
                text: text.to_string(),
                partial,
                cut: false,
            });
        }
        let excess = self.turns.len().saturating_sub(KEEP_TURNS);
        self.turns.drain(..excess);
    }

    fn end_partials(&mut self) {
        for t in &mut self.turns {
            t.partial = false;
        }
    }

    pub fn mood(&self) -> Mood {
        match &self.conn {
            Conn::Unreachable(_) => return Mood::Error,
            Conn::NoApp(_) => return Mood::Waiting,
            Conn::Connecting => return Mood::Idle,
            Conn::Ready => {}
        }
        if !self.confirms.is_empty() {
            return Mood::Waiting;
        }
        let busy = match self.label.as_str() {
            "Working" => Some(Mood::Working),
            "Thinking" => Some(Mood::Thinking),
            "Waiting for you" => Some(Mood::Waiting),
            _ => self.task.as_ref().map(|_| Mood::Thinking),
        };
        match self.live {
            Live::On if self.hearing => Mood::Hearing,
            Live::On if self.speaking => Mood::Speaking,
            Live::On => busy.unwrap_or(Mood::Listening),
            Live::Starting => Mood::Thinking,
            Live::Off => busy.unwrap_or(Mood::Idle),
        }
    }

    /// The Live card's second line.
    pub fn live_hint(&self) -> String {
        match (&self.conn, self.live) {
            (Conn::Unreachable(_), _) => "The brain is not reachable".into(),
            (Conn::NoApp(_), _) => "Open the shared app to start".into(),
            (Conn::Connecting, _) => "Connecting to the brain".into(),
            (_, Live::Off) => "Turn on to talk hands-free".into(),
            (_, Live::Starting) => "Starting".into(),
            (_, Live::On) => match self.mood() {
                Mood::Hearing => "Hearing you".into(),
                Mood::Speaking => "Speaking. Talk to interrupt".into(),
                Mood::Thinking => "Thinking".into(),
                Mood::Working => "Working".into(),
                Mood::Waiting => "Waiting for you".into(),
                _ => "Listening. Just talk".into(),
            },
        }
    }

    /// The header's status, and whether it is good news.
    pub fn status(&self) -> (&'static str, StatusKind) {
        match &self.conn {
            Conn::Connecting => ("Connecting", StatusKind::Busy),
            Conn::Unreachable(_) => ("Not reachable", StatusKind::Bad),
            Conn::NoApp(_) => ("App not open", StatusKind::Hold),
            Conn::Ready => match self.mood() {
                Mood::Idle => ("Ready", StatusKind::Good),
                Mood::Waiting => ("Waiting for you", StatusKind::Hold),
                m => (m.word(), StatusKind::Busy),
            },
        }
    }

    /// Modes the app offers, in the macOS app's order. Drive asks for
    /// consent the first time (the card in the window).
    pub fn modes() -> [Mode; 4] {
        [Mode::DryRun, Mode::Background, Mode::Drive, Mode::Guide]
    }

    /// Something moves on its own: the orb while Live is on, the arc while a
    /// task runs. Only then does the window draw frame after frame; a
    /// countdown or a notice only wakes it when it changes
    /// (`ui::next_change`), and the caret blinks on a timer of its own.
    pub fn animating(&self) -> bool {
        self.live != Live::Off || self.task.is_some()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatusKind {
    Good,
    Busy,
    Hold,
    Bad,
}

/// One line for the app's local log: what happened, never what was said.
/// Transcripts, replies and task titles appear only as their length.
pub fn describe(u: &Update) -> String {
    match u {
        Update::Connecting { live } => format!("connecting live={live}"),
        Update::Connected { brain } => format!("connected to {brain}"),
        Update::Unreachable(why) => format!("unreachable: {}", why.lines().next().unwrap_or_default()),
        Update::NoApp(why) => format!("shared app not on screen: {}", why.lines().next().unwrap_or_default()),
        Update::Stopped => "stopped (Esc twice or Stop)".into(),
        Update::LiveOff => "live off here".into(),
        Update::Confirm(_) => "confirmation asked".into(),
        Update::ConfirmGone(_) => "confirmation answered".into(),
        Update::Note { text, error } => format!("note error={error}: {text}"),
        Update::Event(e) => match e {
            BrainEvent::LiveState(l) => format!(
                "live.state on={} provider={} fps={:?} error={}",
                l.on,
                l.provider.as_deref().unwrap_or("-"),
                l.fps,
                l.error.as_deref().unwrap_or("-")
            ),
            BrainEvent::LiveActivity(a) => {
                format!(
                    "live.activity {} active={} interrupted={}",
                    a.who, a.active, a.interrupted
                )
            }
            BrainEvent::LiveTranscript(t) => {
                format!(
                    "live.transcript {} final={} chars={}",
                    t.role,
                    t.r#final,
                    t.text.chars().count()
                )
            }
            BrainEvent::Label(l) => format!("label {}", l.label),
            BrainEvent::TaskUpdated(t) => format!("task {} chars={}", t.state, t.title.chars().count()),
            BrainEvent::Say(s) => format!("say chars={}", s.text.chars().count()),
            BrainEvent::Error(e) => format!("brain error {}", e.code),
            other => format!("{other:?}").chars().take(40).collect(),
        },
    }
}

/// Loudness of PCM16 samples for the orb and the bars, 0..1 on a speech
/// curve: -60 dBFS (a quiet room) is 0, -10 dBFS (close, loud speech) is 1.
pub fn loudness(samples: impl Iterator<Item = i16>) -> f32 {
    let (mut sum, mut n) = (0f64, 0usize);
    for s in samples {
        let x = s as f64 / 32768.0;
        sum += x * x;
        n += 1;
    }
    if n == 0 {
        return 0.0;
    }
    let db = 10.0 * (sum / n as f64).max(1e-12).log10();
    (((db + 60.0) / 50.0) as f32).clamp(0.0, 1.0)
}

pub fn mode_title(m: Mode) -> &'static str {
    match m {
        Mode::DryRun => "Dry-run",
        Mode::Background => "Background",
        Mode::Drive => "Drive",
        Mode::Guide => "Guide",
    }
}

/// The note under the mode switch, as in the macOS app.
pub fn mode_note(m: Mode) -> &'static str {
    match m {
        Mode::DryRun => "Shows what it would do. Nothing is clicked.",
        Mode::Background => "Acts in the shared app while you keep working.",
        Mode::Drive => "Uses your mouse and keyboard. Move it to take over.",
        Mode::Guide => "Explains and points. You do the clicking.",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn ev(kind: &str, data: serde_json::Value) -> Update {
        let env = json!({"type": kind, "data": data});
        Update::Event(BrainEvent::parse(&env.to_string()).unwrap())
    }

    fn ready() -> Model {
        let mut m = Model::new(Settings::default());
        m.apply(Update::Connected {
            brain: "freefall/0.2".into(),
        });
        m
    }

    #[test]
    fn a_live_conversation_with_barge_in() {
        let mut m = ready();
        assert_eq!((m.mood(), m.status().0), (Mood::Idle, "Ready"));
        m.live = Live::Starting;
        m.apply(ev(
            "live.state",
            json!({"on": true, "provider": "local", "fps": 1, "audio_rate": 24000}),
        ));
        assert_eq!((m.live, m.mood()), (Live::On, Mood::Listening));
        m.apply(ev("live.activity", json!({"who": "user", "active": true})));
        assert_eq!(m.mood(), Mood::Hearing);
        m.apply(ev(
            "live.transcript",
            json!({"role": "user", "text": "open", "final": false}),
        ));
        m.apply(ev(
            "live.transcript",
            json!({"role": "user", "text": "open the menu", "final": true}),
        ));
        m.apply(ev("live.activity", json!({"who": "user", "active": false})));
        m.apply(ev(
            "live.transcript",
            json!({"role": "agent", "text": "Opening", "final": false}),
        ));
        m.speaking = true;
        assert_eq!(m.mood(), Mood::Speaking);
        m.apply(ev(
            "live.transcript",
            json!({"role": "agent", "text": "Opening the menu now", "final": false}),
        ));
        m.apply(ev(
            "live.activity",
            json!({"who": "agent", "active": false, "interrupted": true}),
        ));
        let texts: Vec<(&str, bool, bool)> = m.turns.iter().map(|t| (t.text.as_str(), t.partial, t.cut)).collect();
        assert_eq!(
            texts,
            [("open the menu", false, false), ("Opening the menu now", false, true)],
            "one turn each, the agent's cut off"
        );
        m.apply(ev(
            "live.transcript",
            json!({"role": "agent", "text": "Sure", "final": true}),
        ));
        assert_eq!(m.turns.len(), 3, "a new agent turn after the cut one");
        m.apply(ev("live.state", json!({"on": false})));
        assert_eq!((m.live, m.mood()), (Live::Off, Mood::Idle));
    }

    #[test]
    fn tasks_confirmations_and_errors() {
        let mut m = ready();
        m.tick(10.0);
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "active", "title": "type Ada"}),
        ));
        assert_eq!(
            m.task.as_ref().map(|t| (t.title.as_str(), t.started)),
            Some(("type Ada", 10.0))
        );
        assert_eq!(m.mood(), Mood::Thinking);
        m.apply(ev("computer.label.updated", json!({"label": "Working"})));
        assert_eq!(m.mood(), Mood::Working);
        m.apply(Update::Confirm(ConfirmRequest {
            confirm_id: "c1".into(),
            cmd_id: None,
            summary: "press return (send)".into(),
            countdown_s: 30.0,
        }));
        assert_eq!((m.mood(), m.status().0), (Mood::Waiting, "Waiting for you"));
        m.tick(41.0);
        assert!(m.confirms.is_empty(), "the brain has denied it by now");
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "done", "title": "type Ada", "notes": ["Typed Ada."]}),
        ));
        assert!(m.task.is_none());
        assert_eq!(m.turns.last().map(|t| t.text.as_str()), Some("Typed Ada."));
        m.apply(ev("error", json!({"code": "audio", "message": "No speech heard"})));
        assert!(
            m.notice
                .as_ref()
                .is_some_and(|n| n.error && n.text == "No speech heard")
        );
        m.tick(60.0);
        assert!(m.notice.is_none(), "notices go away");
        m.apply(Update::Unreachable("connection refused".into()));
        assert_eq!((m.mood(), m.status().0), (Mood::Error, "Not reachable"));
    }

    #[test]
    fn the_log_line_never_holds_what_was_said() {
        let secret = "my account number is 1234";
        for u in [
            ev(
                "live.transcript",
                json!({"role": "user", "text": secret, "final": true}),
            ),
            ev("say", json!({"text": secret})),
            ev(
                "task.updated",
                json!({"task_id": 1, "state": "active", "title": secret}),
            ),
            ev("error", json!({"code": "audio", "message": secret})),
        ] {
            let line = describe(&u);
            assert!(!line.contains("1234"), "{line}");
        }
        assert_eq!(
            describe(&ev("live.state", json!({"on": false, "error": "no key"}))),
            "live.state on=false provider=- fps=None error=no key"
        );
    }

    #[test]
    fn loudness_is_zero_for_silence_and_full_for_loud_speech() {
        assert_eq!(loudness(std::iter::empty()), 0.0);
        assert_eq!(loudness([0i16; 960].into_iter()), 0.0);
        assert_eq!(loudness([i16::MAX, i16::MIN].repeat(480).into_iter()), 1.0);
        let quiet = loudness([300i16, -300].repeat(480).into_iter());
        assert!(quiet > 0.0 && quiet < 0.5, "{quiet}");
    }

    #[test]
    fn a_say_already_shown_is_not_repeated_and_old_turns_go() {
        let mut m = ready();
        m.apply(ev("say", json!({"text": "This is a dry run."})));
        m.apply(ev("say", json!({"text": "This is a dry run."})));
        assert_eq!(m.turns.len(), 1);
        for i in 0..100 {
            m.apply(ev("say", json!({"text": format!("line {i}")})));
        }
        assert_eq!(m.turns.len(), KEEP_TURNS);
        assert_eq!(m.turns.last().unwrap().text, "line 99");
    }

    #[test]
    fn the_same_reply_after_a_new_request_is_shown() {
        let mut m = ready();
        m.apply(ev("say", json!({"text": "Done."})));
        m.apply(ev(
            "live.transcript",
            json!({"role": "user", "text": "and the next one", "final": true}),
        ));
        m.apply(ev("say", json!({"text": "Done."})));
        let texts: Vec<&str> = m.turns.iter().map(|t| t.text.as_str()).collect();
        assert_eq!(texts, ["Done.", "and the next one", "Done."]);
    }

    #[test]
    fn a_new_session_starts_clean_and_keeps_the_conversation() {
        let mut m = ready();
        m.apply(ev("live.state", json!({"on": true, "fps": 1})));
        m.apply(ev("live.activity", json!({"who": "user", "active": true})));
        m.apply(ev(
            "live.transcript",
            json!({"role": "user", "text": "open the", "final": false}),
        ));
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "active", "title": "open settings"}),
        ));
        m.apply(ev("computer.label.updated", json!({"label": "Working"})));
        m.apply(Update::Confirm(ConfirmRequest {
            confirm_id: "c1".into(),
            cmd_id: None,
            summary: "press return".into(),
            countdown_s: 30.0,
        }));

        // A new mode with Live on: the restart keeps Live, the window says it starts.
        m.apply(Update::Connecting { live: true });
        assert!(m.task.is_none() && m.confirms.is_empty() && !m.hearing && m.label.is_empty());
        assert_eq!(
            (m.turns.len(), m.turns[0].partial),
            (1, false),
            "the conversation stays"
        );
        assert_eq!(m.live, Live::Starting);
        m.apply(Update::Connected { brain: "b".into() });
        assert_eq!((m.live, m.live_hint().as_str()), (Live::Starting, "Starting"));
        m.apply(ev("live.state", json!({"on": true, "fps": 1})));
        assert_eq!(m.live, Live::On);

        // The worker gave up on the microphone.
        m.apply(Update::LiveOff);
        assert_eq!(m.live, Live::Off);
        m.apply(ev("live.state", json!({"on": true, "fps": 1})));
        m.apply(Update::Connecting { live: false });
        assert_eq!(m.live, Live::Off, "only a restart the user asked for keeps Live");
    }

    #[test]
    fn only_an_active_task_shows_and_each_goes_by_its_id() {
        let mut m = ready();
        m.apply(ev(
            "task.updated",
            json!({"task_id": 2, "state": "queued", "title": "later"}),
        ));
        assert!(m.task.is_none(), "a queued task waits");
        m.tick(5.0);
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "active", "title": "now"}),
        ));
        m.apply(ev(
            "task.updated",
            json!({"task_id": 3, "state": "done", "title": "other", "notes": ["Other done."]}),
        ));
        assert_eq!(m.task.as_ref().map(|t| t.title.as_str()), Some("now"));
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "queued", "title": "now", "notes": ["Halfway."]}),
        ));
        assert!(m.task.is_none(), "put back in the queue: not running");
        let texts: Vec<&str> = m.turns.iter().map(|t| t.text.as_str()).collect();
        assert_eq!(texts, ["Other done."], "a queued task is not over");
        m.apply(ev(
            "task.updated",
            json!({"task_id": 2, "state": "active", "title": "later"}),
        ));
        assert_eq!(m.task.as_ref().map(|t| t.title.as_str()), Some("later"));
    }

    #[test]
    fn a_task_that_ended_is_reported_once() {
        let mut m = ready();
        let done = json!({"task_id": 1, "state": "done", "title": "type Ada", "notes": ["Typed Ada."]});
        m.apply(ev("task.updated", done.clone()));
        m.apply(ev(
            "task.updated",
            json!({"task_id": 1, "state": "done", "title": "type Ada",
            "notes": ["Typed Ada."], "routine": {"name": "x"}}),
        ));
        assert_eq!(m.turns.len(), 1, "done again, for the routine: said once");

        let stopped = json!({"task_id": 2, "state": "stopped", "title": "open mail"});
        m.apply(ev("task.updated", stopped.clone()));
        assert!(m.notice.take().is_some_and(|n| n.text == "Stopped: open mail"));
        m.apply(ev("task.updated", stopped.clone()));
        assert!(m.notice.is_none());

        // Running again, it can end again; a new session starts its ids over.
        m.apply(ev(
            "task.updated",
            json!({"task_id": 2, "state": "active", "title": "open mail"}),
        ));
        m.apply(ev("task.updated", stopped));
        assert!(m.notice.take().is_some());
        m.apply(Update::Connecting { live: false });
        m.apply(ev("task.updated", done));
        assert_eq!(m.turns.len(), 2);
    }

    #[test]
    fn only_the_local_backend_takes_a_spoken_answer() {
        let mut m = ready();
        for (provider, voice) in [
            (json!("local"), true),
            (json!("local:whisper"), true),
            (json!("gemini"), false),
            (json!("localhost"), false),
            (json!(null), false),
        ] {
            m.apply(ev("live.state", json!({"on": true, "provider": provider})));
            assert_eq!(m.voice_answers, voice, "{provider}");
        }
        m.apply(ev("live.state", json!({"on": true, "provider": "local"})));
        m.apply(ev("live.state", json!({"on": false})));
        assert!(!m.voice_answers, "Live off answers nothing");
    }
}
