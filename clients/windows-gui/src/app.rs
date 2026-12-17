//! The Windows desktop app: one eframe window that can be the small command
//! popover, Settings, History or the first-run onboarding, plus a transparent
//! click-through overlay that draws the brain's ink shapes over other apps.
//!
//! The UI thread never blocks on the network, the brain or the microphone
//! stream setup beyond the moment of the click; the session worker thread
//! owns those and reports back through a channel.

use std::sync::mpsc::{Receiver, Sender, TryRecvError};
use std::time::{Duration, Instant};

use freefall_client_core::protocol::{ConfirmRequest, InkDraw, Mode, SafetyEvent};

use crate::config::{Config, Secrets};
use crate::history::{self, History};
use crate::platform::{Platform, PlatformEvent};
use crate::speech::GoogleSpeech;
use crate::theme::{Pal, StepStatus};
use crate::voice::Recording;
use crate::worker::{self, ConnState, SessionParams, ToWorker, UiEvent};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum View {
    Popover,
    Settings,
    History,
    Onboarding,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Pane {
    General,
    Voice,
    Models,
    Safety,
    Shortcuts,
    Privacy,
    About,
}

impl Pane {
    pub const ALL: [Pane; 7] = [
        Pane::General,
        Pane::Voice,
        Pane::Models,
        Pane::Safety,
        Pane::Shortcuts,
        Pane::Privacy,
        Pane::About,
    ];

    pub fn title(self) -> &'static str {
        match self {
            Pane::General => "General",
            Pane::Voice => "Voice",
            Pane::Models => "Models",
            Pane::Safety => "Safety",
            Pane::Shortcuts => "Shortcuts",
            Pane::Privacy => "Privacy",
            Pane::About => "About",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Step {
    pub cmd_id: String,
    pub line: String,
    pub status: StepStatus,
    /// When the brain sent the command (session seconds).
    pub at: f64,
    pub total_s: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct CurrentTask {
    pub title: String,
    pub started: Instant,
    pub steps: Vec<Step>,
    pub state: String,
    pub task_id: Option<serde_json::Value>,
}

#[derive(Clone, Debug)]
pub struct PendingConfirm {
    pub request: ConfirmRequest,
    pub deadline: Instant,
}

impl PendingConfirm {
    pub fn remaining(&self) -> f64 {
        self.deadline
            .saturating_duration_since(Instant::now())
            .as_secs_f64()
    }
}

#[derive(Clone, Debug)]
pub struct InkShape {
    pub shape: String,
    pub params: serde_json::Value,
    pub color: egui::Color32,
    pub expires: Instant,
}

/// The effective mode actually sent to the brain. Guide never acts and stays
/// Guide; the Demo model only ever plans, so it is forced to DryRun; Drive
/// needs the explicit consent switch; Background needs a bound app (Private
/// mode) to act in without touching the user's pointer.
pub fn effective_mode(cfg: &Config) -> Mode {
    use Mode::*;
    if cfg.mode == Guide {
        return Guide;
    }
    if cfg.is_demo() {
        return DryRun;
    }
    match cfg.mode {
        Drive if !cfg.drive_consent => DryRun,
        Background if cfg.private().is_none() => DryRun,
        m => m,
    }
}

pub fn mode_note(cfg: &Config) -> String {
    if cfg.is_demo() && cfg.mode != Mode::Guide {
        return "The Demo model always runs as a dry run (or Guide): it plans and clicks nothing.".into();
    }
    match effective_mode(cfg) {
        Mode::DryRun => "Plans every step and shows the drawing; clicks and types nothing.".into(),
        Mode::Background => match cfg.private() {
            Some(name) => format!("Acts inside {name} only, without moving your mouse."),
            None => "Background needs Private mode: pick the one app it may act in.".into(),
        },
        Mode::Drive => "Uses your real mouse and keyboard. Press Esc twice to stop.".into(),
        Mode::Guide => "Points and draws; never acts.".into(),
    }
}

pub struct App {
    pub cfg: Config,
    pub secrets: Secrets,
    pub history: History,
    pub view: View,
    pub pane: Pane,
    pub fake: bool,
    pub brain_override: Option<String>,

    pub state: ConnState,
    pub note: Option<String>,
    pub status_label: String,
    pub provider: Option<String>,
    pub decider: Option<String>,

    pub draft: String,
    pub ask_focus: bool,
    pub answer: Option<String>,
    pub answer_problem: bool,
    pub answer_note: Option<String>,
    pub current: Option<CurrentTask>,
    pub confirm: Option<PendingConfirm>,
    pub ink: Vec<InkShape>,
    pub log: Vec<String>,

    pub history_query: String,
    pub history_selected: Option<usize>,

    pub recording: Option<Recording>,
    pub talk_held: bool,
    /// The Google-speech browser page, when open; transcripts arrive on
    /// `speech_rx` and each becomes a task.
    pub speech: Option<GoogleSpeech>,
    pub speech_rx: Option<Receiver<String>>,

    pub onboarding_step: usize,
    pub onboarding_consent: bool,
    pub onboarding_key: String,
    pub onboarding_key_vendor: String,
    pub onboarding_note: Option<String>,

    pub key_vendor: String,
    pub key_draft: String,
    pub save_note: Option<String>,
    pub hotkey_draft: String,
    pub hotkey_note: Option<String>,

    pub last_esc: Option<Instant>,
    pub hidden: bool,
    pub quitting: bool,
    /// The overlay viewport is up (drawn in the last `ui` pass).
    pub overlay_alive: bool,
    /// A replay is running as a one-off dry run; the saved mode is untouched.
    pub replay_dry_run: bool,

    to_worker: Sender<ToWorker>,
    from_worker: Receiver<UiEvent>,
    worker: Option<std::thread::JoinHandle<()>>,
    platform_rx: Option<Receiver<PlatformEvent>>,
    platform: Option<Platform>,
    sent_params: Option<SessionParams>,
}

impl App {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        ctx: egui::Context,
        fake: bool,
        brain_override: Option<String>,
        cfg: Config,
        secrets: Secrets,
        history: History,
    ) -> App {
        style(&ctx);
        let (to_tx, to_rx) = std::sync::mpsc::channel();
        let (ui_tx, ui_rx) = std::sync::mpsc::channel();
        let worker = worker::spawn(to_rx, ui_tx, ctx.clone());

        let (platform, platform_rx) = match Platform::start(ctx.clone(), &cfg.talk_hotkey) {
            Ok((p, rx)) => (Some(p), Some(rx)),
            Err(e) => {
                eprintln!("freefall: {e}");
                (None, None)
            }
        };
        let hotkey_draft = cfg.talk_hotkey.clone();
        let view = if cfg.onboarded { View::Popover } else { View::Onboarding };
        let mut app = App {
            cfg,
            secrets,
            history,
            view,
            pane: Pane::General,
            fake,
            brain_override,
            state: ConnState::Off,
            note: None,
            status_label: String::new(),
            provider: None,
            decider: None,
            draft: String::new(),
            ask_focus: true,
            answer: None,
            answer_problem: false,
            answer_note: None,
            current: None,
            confirm: None,
            ink: Vec::new(),
            log: Vec::new(),
            history_query: String::new(),
            history_selected: None,
            recording: None,
            talk_held: false,
            speech: None,
            speech_rx: None,
            onboarding_step: 0,
            onboarding_consent: false,
            onboarding_key: String::new(),
            onboarding_key_vendor: "openai".into(),
            onboarding_note: None,
            key_vendor: "openai".into(),
            key_draft: String::new(),
            save_note: None,
            hotkey_draft,
            hotkey_note: None,
            last_esc: None,
            hidden: false,
            quitting: false,
            overlay_alive: false,
            replay_dry_run: false,
            to_worker: to_tx,
            from_worker: ui_rx,
            worker: Some(worker),
            platform_rx,
            platform,
            sent_params: None,
        };
        if app.cfg.onboarded {
            app.apply_config();
        }
        app
    }

    pub fn worker_tx(&self) -> Sender<ToWorker> {
        self.to_worker.clone()
    }

    /// Build the session parameters from the current settings.
    pub fn session_params(&self) -> SessionParams {
        let brain_url = self
            .brain_override
            .clone()
            .unwrap_or_else(|| self.cfg.brain_url.clone());
        SessionParams {
            brain_url,
            mode: effective_mode(&self.cfg),
            provider: self.cfg.provider.clone(),
            decider: self.cfg.decider.clone(),
            stt: self.cfg.stt.clone(),
            private_app: self.cfg.private().filter(|_| {
                // Private scope is opt-in: only when the setting names an app.
                true
            }),
            confirmations: self.cfg.confirmations,
            drive_consent: self.cfg.drive_consent,
            start_brain: self.cfg.start_brain && self.brain_override.is_none(),
            fake: self.fake,
            env_keys: self.secrets.env_for_brain(),
        }
    }

    /// Save settings, tell the platform about a changed talk key and (when
    /// forced or when something that shapes the session changed) reconnect.
    pub fn apply_config(&mut self) {
        if let Err(e) = self.cfg.save() {
            self.note = Some(e);
        }
        if let Some(p) = &self.platform {
            p.set_talk(&self.cfg.talk_hotkey);
        }
        self.send_session_params(None);
    }

    /// Send the session parameters to the worker, unless they already match.
    /// `override_mode` is a one-off mode (Replay runs as a dry run without
    /// changing the saved setting); the next send without it restores the
    /// user's mode.
    fn send_session_params(&mut self, override_mode: Option<Mode>) {
        let mut params = self.session_params();
        if let Some(mode) = override_mode {
            params.mode = mode;
        }
        if self.sent_params.as_ref() != Some(&params) {
            self.sent_params = Some(params.clone());
            let _ = self.to_worker.send(ToWorker::Configure(Box::new(params)));
        }
    }

    /// End a one-off mode override: the next session uses the user's mode.
    fn clear_mode_override(&mut self) {
        if self.replay_dry_run {
            self.replay_dry_run = false;
            self.send_session_params(None);
        }
    }

    pub fn save_secrets(&mut self) -> Result<(), String> {
        self.secrets.save()
    }

    fn show_window(&mut self, ctx: &egui::Context) {
        self.hidden = false;
        ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
        ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
        ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
        ctx.request_repaint();
    }

    pub fn open_view(&mut self, view: View, ctx: &egui::Context) {
        self.view = view;
        let size = match view {
            View::Popover => egui::vec2(380.0, 680.0),
            View::Settings => egui::vec2(760.0, 560.0),
            View::History => egui::vec2(820.0, 560.0),
            View::Onboarding => egui::vec2(620.0, 620.0),
        };
        ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(size));
    }

    pub fn quit(&mut self, ctx: &egui::Context) {
        if self.quitting {
            return;
        }
        self.quitting = true;
        self.recording = None;
        self.speech = None;
        self.speech_rx = None;
        let _ = self.to_worker.send(ToWorker::Shutdown);
        self.platform = None;
        ctx.send_viewport_cmd(egui::ViewportCommand::Close);
    }

    // -------------------------------------------------------------- asking

    pub fn ask(&mut self, text: &str, replay: bool) {
        let text = text.trim().to_string();
        if text.is_empty() {
            return;
        }
        if !self.cfg.onboarded {
            return;
        }
        if self.state != ConnState::Connected {
            // Still hand it to the worker: it connects and queued it.
            self.send_session_params(None);
        }
        self.answer = None;
        self.answer_note = None;
        self.answer_problem = false;
        self.confirm = None;
        self.current = Some(CurrentTask {
            title: text.clone(),
            started: Instant::now(),
            steps: Vec::new(),
            state: "active".into(),
            task_id: None,
        });
        if replay {
            // Replay runs as a dry run for this task only.
            self.replay_dry_run = true;
            self.send_session_params(Some(Mode::DryRun));
            let _ = self.to_worker.send(ToWorker::Replay(text));
        } else {
            self.clear_mode_override();
            let _ = self.to_worker.send(ToWorker::Ask(text));
        }
        self.draft.clear();
    }

    pub fn stop(&mut self) {
        self.recording = None;
        self.talk_held = false;
        self.clear_mode_override();
        let _ = self.to_worker.send(ToWorker::Stop);
    }

    pub fn retry(&mut self) {
        let _ = self.to_worker.send(ToWorker::Retry);
    }

    pub fn answer_confirm(&mut self, approved: bool) {
        self.confirm = None;
        for s in self.current.as_mut().map(|t| &mut t.steps).into_iter().flatten() {
            if s.status == StepStatus::Waiting {
                s.status = StepStatus::Active;
            }
        }
        let _ = self.to_worker.send(ToWorker::Confirm(approved));
    }

    pub fn set_mode(&mut self, mode: Mode) {
        if self.cfg.mode != mode {
            self.cfg.mode = mode;
            self.apply_config();
        }
    }

    // ----------------------------------------------------------- recording

    /// Open (or close) the Google-speech browser page.
    pub fn toggle_google_speech(&mut self) {
        if self.speech.is_some() {
            self.speech = None;
            self.speech_rx = None;
            return;
        }
        match GoogleSpeech::start() {
            Ok((speech, rx)) => {
                let url = speech.url.clone();
                if let Err(e) = crate::speech::open_in_browser(&url) {
                    self.answer = Some(e);
                    self.answer_problem = true;
                } else {
                    self.answer = Some(
                        "The speech window opened in your browser. Press Start listening there, allow the microphone, and speak — every sentence becomes a task here. The audio goes to the browser's speech service (Google in Chrome).".into(),
                    );
                    self.answer_problem = false;
                }
                self.speech = Some(speech);
                self.speech_rx = Some(rx);
            }
            Err(e) => {
                self.answer = Some(e);
                self.answer_problem = true;
            }
        }
    }

    pub fn toggle_recording(&mut self) {
        if self.recording.is_some() {
            self.finish_recording();
        } else {
            self.start_recording();
        }
    }

    fn start_recording(&mut self) {
        if self.recording.is_some() {
            return;
        }
        if self.state != ConnState::Connected {
            self.answer = Some("Not connected to the brain yet. Try again in a moment.".into());
            self.answer_problem = true;
            return;
        }
        match Recording::start() {
            Ok(r) => {
                self.recording = Some(r);
            }
            Err(e) => {
                self.answer = Some(e);
                self.answer_problem = true;
            }
        }
    }

    fn finish_recording(&mut self) {
        let Some(r) = self.recording.take() else {
            return;
        };
        let overflowed = r.overflowed();
        let pcm = r.finish();
        if overflowed {
            self.answer = Some("That push to talk ran past 60 s. Say it in parts.".into());
            self.answer_problem = true;
            let _ = self.to_worker.send(ToWorker::Stop);
            return;
        }
        if pcm.is_empty() {
            return;
        }
        let _ = self.to_worker.send(ToWorker::Audio(pcm));
        let _ = self.to_worker.send(ToWorker::AudioEnd);
        if self.current.is_none() {
            self.current = Some(CurrentTask {
                title: "Listening...".into(),
                started: Instant::now(),
                steps: Vec::new(),
                state: "active".into(),
                task_id: None,
            });
        }
    }

    fn on_talk_pressed(&mut self) {
        if self.talk_held || self.recording.is_some() {
            return;
        }
        self.talk_held = true;
        self.start_recording();
    }

    fn on_talk_released(&mut self) {
        self.talk_held = false;
        if self.recording.is_some() {
            self.finish_recording();
        }
    }

    // -------------------------------------------------------- worker events

    fn on_ui_event(&mut self, ev: UiEvent) {
        match ev {
            UiEvent::Status { state, note } => {
                self.state = state;
                self.note = note;
                if state == ConnState::Stopped {
                    self.confirm = None;
                    self.ink.clear();
                }
            }
            UiEvent::Connected { provider, decider } => {
                self.provider = provider;
                self.decider = decider;
            }
            UiEvent::Label { label } => {
                self.status_label = label;
            }
            UiEvent::Commands { at, cmds } => {
                if self.current.is_none() {
                    self.current = Some(CurrentTask {
                        title: "Working...".into(),
                        started: Instant::now(),
                        steps: Vec::new(),
                        state: "active".into(),
                        task_id: None,
                    });
                }
                if let Some(t) = self.current.as_mut() {
                    for (cmd_id, line) in cmds {
                        t.steps.push(Step {
                            cmd_id,
                            line,
                            status: StepStatus::Active,
                            at,
                            total_s: None,
                        });
                    }
                }
            }
            UiEvent::Results(results) => {
                if let Some(t) = self.current.as_mut() {
                    for r in results {
                        if let Some(s) = t.steps.iter_mut().find(|s| s.cmd_id == r.cmd_id) {
                            s.status = if r.ok { StepStatus::Done } else { StepStatus::Failed };
                            s.total_s = Some((r.at - s.at).max(0.0));
                        }
                    }
                }
            }
            UiEvent::Safety(ev) => self.on_safety(ev),
            UiEvent::Say(text) => {
                self.answer = Some(text);
                self.answer_problem = false;
                self.answer_note = None;
            }
            UiEvent::Error { code, message } => {
                self.push_log(format!("error {code}: {message}"));
                if code != "audio_busy" && code != "audio_empty" {
                    self.answer = Some(message);
                    self.answer_problem = true;
                    self.answer_note = None;
                } else {
                    self.answer = Some(message);
                    self.answer_problem = true;
                    self.answer_note = None;
                }
            }
            UiEvent::Task { task_id, state, title } => {
                if matches!(state.as_str(), "done" | "stopped" | "failed") {
                    if let Some(t) = self.current.as_mut() {
                        if !title.trim().is_empty() {
                            t.title = title;
                        }
                    }
                    let hist_state = match state.as_str() {
                        "done" => "done",
                        "stopped" => "stopped",
                        _ => "failed",
                    };
                    self.finalize_current(hist_state);
                    self.clear_mode_override();
                } else {
                    if self.current.is_none() {
                        self.current = Some(CurrentTask {
                            title: if title.trim().is_empty() {
                                "Working...".into()
                            } else {
                                title.clone()
                            },
                            started: Instant::now(),
                            steps: Vec::new(),
                            state: state.clone(),
                            task_id: Some(task_id.clone()),
                        });
                    }
                    if let Some(t) = self.current.as_mut() {
                        t.state = state;
                        t.task_id = Some(task_id);
                        if !title.trim().is_empty() && t.title != title {
                            t.title = title;
                        }
                    }
                }
            }
            UiEvent::Confirm(req) => match req {
                Some(r) => {
                    let wait = r.countdown_s.max(0.1);
                    // Mark the newest open step as waiting on the user.
                    if let Some(t) = self.current.as_mut()
                        && let Some(s) = t.steps.iter_mut().rev().find(|s| s.total_s.is_none())
                    {
                        s.status = StepStatus::Waiting;
                    }
                    self.confirm = Some(PendingConfirm {
                        request: r,
                        deadline: Instant::now() + Duration::from_secs_f64(wait),
                    });
                }
                None => {
                    self.confirm = None;
                    if let Some(t) = self.current.as_mut() {
                        for s in &mut t.steps {
                            if s.status == StepStatus::Waiting {
                                s.status = StepStatus::Active;
                            }
                        }
                    }
                }
            },
            UiEvent::Ink(ink) => self.on_ink(ink),
            UiEvent::Stopped => {
                self.confirm = None;
                self.answer_note = None;
                self.finalize_current("stopped");
                self.ink.clear();
                self.clear_mode_override();
            }
            UiEvent::Log(line) => self.push_log(line),
        }
    }

    fn on_safety(&mut self, ev: SafetyEvent) {
        let Some(t) = self.current.as_mut() else {
            return;
        };
        let Some(s) = t.steps.iter_mut().rev().find(|s| s.cmd_id == ev.cmd_id) else {
            return;
        };
        if ev.started {
            if s.total_s.is_none() {
                s.status = StepStatus::Waiting;
            }
            return;
        }
        match ev.outcome.as_deref() {
            Some("allow") | Some("started") => {
                if s.total_s.is_none() {
                    s.status = StepStatus::Active;
                }
            }
            Some("confirm") => {
                if s.total_s.is_none() {
                    s.status = StepStatus::Waiting;
                }
            }
            Some(_) => {
                if s.total_s.is_none() {
                    s.status = StepStatus::Failed;
                }
            }
            None => {}
        }
    }

    fn on_ink(&mut self, ink: InkDraw) {
        if self.cfg.overlay == false {
            return;
        }
        let now = Instant::now();
        if ink.shape == "clear" {
            self.ink.clear();
            return;
        }
        let ttl = Duration::from_millis(ink.ttl_ms.unwrap_or(1200));
        let color = ink
            .color
            .as_deref()
            .map(|c| parse_color(c, egui::Color32::from_rgb(0x42, 0x85, 0xFF)))
            .unwrap_or(egui::Color32::from_rgb(0x42, 0x85, 0xFF));
        self.ink.push(InkShape {
            shape: ink.shape,
            params: ink.params,
            color,
            expires: now + ttl,
        });
        if self.ink.len() > 64 {
            let drop = self.ink.len() - 64;
            self.ink.drain(..drop);
        }
    }

    fn finalize_current(&mut self, state: &str) {
        let Some(t) = self.current.take() else {
            return;
        };
        let duration_s = t.started.elapsed().as_secs_f64();
        let entry = history::Entry {
            title: t.title.clone(),
            state: state.to_string(),
            started: history::unix_now() - duration_s,
            duration_s,
            answer: self.answer.clone(),
            provider: self.provider.clone(),
        };
        self.history.push(entry);
        if let Err(e) = self.history.save() {
            self.push_log(format!("history: {e}"));
        }
    }

    fn push_log(&mut self, line: String) {
        self.log.push(line);
        if self.log.len() > 500 {
            let drop = self.log.len() - 500;
            self.log.drain(..drop);
        }
    }

    // -------------------------------------------------------------- frame

    fn handle_events(&mut self, ctx: &egui::Context) {
        // Platform thread: tray, open shortcut, push to talk.
        let mut platform_events = Vec::new();
        if let Some(rx) = &self.platform_rx {
            while let Ok(ev) = rx.try_recv() {
                platform_events.push(ev);
            }
        }
        for ev in platform_events {
            match ev {
                PlatformEvent::Show => self.show_window(ctx),
                PlatformEvent::Settings => {
                    self.view = View::Settings;
                    self.show_window(ctx);
                    ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(egui::vec2(760.0, 560.0)));
                }
                PlatformEvent::Quit => {
                    self.quit(ctx);
                    break;
                }
                PlatformEvent::TalkPressed => self.on_talk_pressed(),
                PlatformEvent::TalkReleased => self.on_talk_released(),
                PlatformEvent::Note(text) => {
                    self.push_log(format!("tray: {text}"));
                    self.note.get_or_insert(text);
                }
            }
        }
        // Google-speech transcripts become tasks.
        let mut transcripts = Vec::new();
        if let Some(rx) = &self.speech_rx {
            while let Ok(text) = rx.try_recv() {
                transcripts.push(text);
            }
        }
        for text in transcripts {
            let text = text.trim().to_string();
            if !text.is_empty() {
                self.ask(&text, false);
            }
        }
        // Session worker.
        loop {
            match self.from_worker.try_recv() {
                Ok(ev) => self.on_ui_event(ev),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => break,
            }
        }
        // Ink shapes fade out on their ttl.
        let now = Instant::now();
        self.ink.retain(|s| s.expires > now);
        // A confirmation whose countdown ran out is not done.
        if self.confirm.as_ref().is_some_and(|c| now >= c.deadline) {
            self.answer_confirm(false);
        }
        // Esc twice stops everything (the input hooks catch it globally; this
        // catches it while this window has focus too). One Esc cancels a
        // pending confirmation instead.
        if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
            if self.confirm.is_some() {
                self.answer_confirm(false);
                self.last_esc = None;
            } else if self
                .last_esc
                .is_some_and(|t| now.duration_since(t) <= Duration::from_millis(1200))
            {
                self.last_esc = None;
                self.stop();
            } else {
                self.last_esc = Some(now);
            }
        }
        if self.recording.is_some() {
            ctx.request_repaint_after(Duration::from_millis(50));
        }
        if self.confirm.is_some() {
            ctx.request_repaint_after(Duration::from_millis(100));
        }
        if self.current.is_some() {
            ctx.request_repaint_after(Duration::from_millis(250));
        }
        // Repaint when the next ink shape expires, so it disappears on time.
        if self.cfg.overlay
            && let Some(next) = self.ink.iter().map(|s| s.expires).min()
        {
            let left = next.saturating_duration_since(now);
            ctx.request_repaint_after(left.max(Duration::from_millis(16)));
        }
        // Closing the main window tucks the app into the tray.
        if ctx.input(|i| i.viewport().close_requested()) && !self.quitting {
            ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
            self.hidden = true;
        }
        // While tucked away, paint only when the overlay has something to
        // show (or one more frame to take the empty overlay down).
        if self.hidden && self.cfg.overlay && (!self.ink.is_empty() || self.overlay_alive) {
            ctx.send_viewport_cmd(egui::ViewportCommand::RequestPaintWhileHidden);
            ctx.request_repaint();
        }
    }
}

impl eframe::App for App {
    fn logic(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.handle_events(ctx);
    }

    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        let pal = Pal::of(ui);
        ui.painter()
            .rect_filled(ui.max_rect(), egui::CornerRadius::ZERO, pal.window_bg);

        match self.view {
            View::Popover => crate::views::popover(ui, self, &pal),
            View::Settings => crate::views::settings(ui, self, &pal),
            View::History => crate::views::history(ui, self, &pal),
            View::Onboarding => crate::views::onboarding(ui, self, &pal),
        }

        if self.cfg.overlay && !self.ink.is_empty() {
            self.overlay_alive = true;
            crate::views::overlay(&ctx, &self.ink);
        } else {
            self.overlay_alive = false;
        }
    }

    fn clear_color(&self, _visuals: &egui::Visuals) -> [f32; 4] {
        [0.0, 0.0, 0.0, 0.0]
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        let _ = self.to_worker.send(ToWorker::Shutdown);
        self.platform = None;
        if let Some(w) = self.worker.take() {
            let _ = w.join();
        }
    }
}

// ------------------------------------------------------------ helpers

fn style(ctx: &egui::Context) {
    let mut style = (*ctx.global_style()).clone();
    style.spacing.item_spacing = egui::vec2(8.0, 6.0);
    style.spacing.button_padding = egui::vec2(10.0, 4.0);
    style.visuals.widgets.inactive.corner_radius = egui::CornerRadius::same(7);
    style.visuals.widgets.hovered.corner_radius = egui::CornerRadius::same(7);
    style.visuals.widgets.active.corner_radius = egui::CornerRadius::same(7);
    style.visuals.window_corner_radius = egui::CornerRadius::same(10);
    ctx.set_global_style(style);
}

/// Parse `#RRGGBB`, `#RRGGBBAA` or a bare colour name from a drawing.
pub fn parse_color(s: &str, fallback: egui::Color32) -> egui::Color32 {
    let s = s.trim();
    if let Some(hex) = s.strip_prefix('#') {
        let parse = |a: usize, b: usize| u8::from_str_radix(&hex[a..b], 16).ok();
        match hex.len() {
            6 => {
                if let (Some(r), Some(g), Some(b)) = (parse(0, 2), parse(2, 4), parse(4, 6)) {
                    return egui::Color32::from_rgb(r, g, b);
                }
            }
            8 => {
                if let (Some(r), Some(g), Some(b), Some(a)) =
                    (parse(0, 2), parse(2, 4), parse(4, 6), parse(6, 8))
                {
                    return egui::Color32::from_rgba_unmultiplied(r, g, b, a);
                }
            }
            _ => {}
        }
    }
    match s.to_ascii_lowercase().as_str() {
        "red" => egui::Color32::from_rgb(0xE3, 0x36, 0x5A),
        "orange" => egui::Color32::from_rgb(0xFF, 0x62, 0x33),
        "yellow" => egui::Color32::from_rgb(0xFF, 0xBB, 0x2E),
        "green" => egui::Color32::from_rgb(0x1F, 0xA9, 0x71),
        "mint" => egui::Color32::from_rgb(0x38, 0xC9, 0x8B),
        "teal" => egui::Color32::from_rgb(0x14, 0xB8, 0xA6),
        "cyan" => egui::Color32::from_rgb(0x22, 0xB8, 0xD6),
        "blue" => egui::Color32::from_rgb(0x42, 0x85, 0xFF),
        "indigo" => egui::Color32::from_rgb(0x5B, 0x5B, 0xD6),
        "purple" => egui::Color32::from_rgb(0x9B, 0x59, 0xF5),
        "pink" => egui::Color32::from_rgb(0xEC, 0x48, 0x99),
        "brown" => egui::Color32::from_rgb(0x8B, 0x5E, 0x3C),
        "gray" | "grey" => egui::Color32::from_rgb(0x8C, 0x91, 0x9C),
        "white" => egui::Color32::WHITE,
        "black" => egui::Color32::BLACK,
        _ => fallback,
    }
}

pub fn format_elapsed(s: f64) -> String {
    let s = s.max(0.0) as u64;
    format!("{}:{:02}", s / 60, s % 60)
}

/// "3 m", "2 h" or "Mon" for older entries.
pub fn format_ago(unix: f64) -> String {
    let now = history::unix_now();
    let age = (now - unix).max(0.0);
    if age < 3600.0 {
        format!("{} m", ((age / 60.0) as u64).max(1))
    } else if age < 86400.0 {
        format!("{} h", (age / 3600.0) as u64)
    } else if age < 7.0 * 86400.0 {
        format!("{} d", (age / 86400.0) as u64)
    } else {
        format!("{} w", (age / (7.0 * 86400.0)) as u64)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn demo_model_always_dry_runs_except_guide() {
        let mut c = Config::default();
        c.mode = Mode::Drive;
        c.drive_consent = true;
        assert_eq!(effective_mode(&c), Mode::DryRun);
        c.mode = Mode::Guide;
        assert_eq!(effective_mode(&c), Mode::Guide);
        c.provider = "openai:gpt-6-luna".into();
        assert_eq!(effective_mode(&c), Mode::Guide);
        c.mode = Mode::Drive;
        assert_eq!(effective_mode(&c), Mode::Drive);
        c.mode = Mode::Background;
        assert_eq!(effective_mode(&c), Mode::DryRun, "background needs a private app");
        c.private_app = "notepad".into();
        assert_eq!(effective_mode(&c), Mode::Background);
        c.drive_consent = false;
        c.mode = Mode::Drive;
        assert_eq!(effective_mode(&c), Mode::DryRun, "drive needs consent");
    }

    #[test]
    fn colours_parse_hex_and_names() {
        let fb = egui::Color32::BLACK;
        assert_eq!(parse_color("#4285ff", fb), egui::Color32::from_rgb(0x42, 0x85, 0xFF));
        assert_eq!(
            parse_color("#4285ff80", fb),
            egui::Color32::from_rgba_unmultiplied(0x42, 0x85, 0xFF, 0x80)
        );
        assert_eq!(parse_color("red", fb), egui::Color32::from_rgb(0xE3, 0x36, 0x5A));
        assert_eq!(parse_color("nope", fb), fb);
        assert_eq!(parse_color("#12", fb), fb);
    }

    #[test]
    fn elapsed_and_ago_read_naturally() {
        assert_eq!(format_elapsed(0.0), "0:00");
        assert_eq!(format_elapsed(65.9), "1:05");
        let now = history::unix_now();
        assert_eq!(format_ago(now - 30.0), "1 m");
        assert_eq!(format_ago(now - 7200.0), "2 h");
        assert_eq!(format_ago(now - 3.0 * 86400.0), "3 d");
    }
}
