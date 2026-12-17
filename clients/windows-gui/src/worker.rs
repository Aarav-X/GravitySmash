//! The session worker: owns the WebSocket to the brain, the Windows
//! backends, the bundled brain process and push-to-talk audio on the wire.
//!
//! The UI thread never blocks on the network or on the brain: it sends
//! [`ToWorker`] messages and receives [`UiEvent`]s, each of which wakes the
//! window through `egui::Context::request_repaint` (also while hidden in the
//! tray).

use std::path::PathBuf;
use std::sync::mpsc::{Receiver, Sender, TryRecvError};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use freefall_client_core::protocol::{
    BrainEvent, CommandResult, ConfirmRequest, InkDraw, Mode, SafetyEvent,
};
use freefall_client_core::privacy::{CaptureScope, TargetBinding, private_display};
use freefall_client_core::runner::FAKE_TARGET;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig};
use freefall_client_core::transport::{WsTransport, loopback_addr};
use freefall_client_core::fakes;
use freefall_windows::brain::{self, StartedBrain};
use freefall_windows::win;
use freefall_windows::win::monitor::Monitor;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConnState {
    Off,
    Connecting,
    Connected,
    Unreachable,
    Stopped,
}

/// What makes a session: changing any of these reconnects (the brain takes
/// the provider, decider and speech model at launch, the rest at
/// `session.create`).
#[derive(Clone, Debug, PartialEq)]
pub struct SessionParams {
    pub brain_url: String,
    pub mode: Mode,
    pub provider: String,
    pub decider: String,
    pub stt: String,
    pub private_app: Option<String>,
    pub confirmations: bool,
    pub drive_consent: bool,
    pub start_brain: bool,
    pub fake: bool,
    pub env_keys: Vec<(String, String)>,
}

#[derive(Debug)]
pub enum ToWorker {
    Configure(Box<SessionParams>),
    Ask(String),
    Replay(String),
    Audio(Vec<u8>),
    AudioEnd,
    InsertAnswer(String),
    Confirm(bool),
    Stop,
    Retry,
    Shutdown,
}

#[derive(Debug)]
pub enum UiEvent {
    Status { state: ConnState, note: Option<String> },
    Connected { provider: Option<String>, decider: Option<String> },
    Label { label: String },
    Commands { at: f64, cmds: Vec<(String, String)> },
    Results(Vec<CommandResult>),
    Safety(SafetyEvent),
    Say(String),
    Error { code: String, message: String },
    Task { task_id: serde_json::Value, state: String, title: String },
    Confirm(Option<ConfirmRequest>),
    Ink(InkDraw),
    Stopped,
    Log(String),
}

#[derive(Clone)]
struct Reporter {
    tx: Sender<UiEvent>,
    ctx: egui::Context,
}

impl Reporter {
    fn emit(&self, event: UiEvent) {
        let _ = self.tx.send(event);
        self.ctx.request_repaint();
    }
}

struct Active {
    client: Client<WsTransport>,
    provider: Option<String>,
    decider: Option<String>,
    task_active: bool,
    last_frame: Instant,
    results_seen: usize,
    log_seen: usize,
    confirm_deadline: Option<Instant>,
}

struct Worker {
    params: Option<SessionParams>,
    rep: Reporter,
    rx: Receiver<ToWorker>,
    session: Option<Active>,
    monitor: Option<Arc<Mutex<Monitor>>>,
    /// The brain this app started, and the token it was started with.
    brain: Option<StartedBrain>,
    owned_key: Option<String>,
    owned_token: Option<String>,
    want_connect: bool,
    win_ready: bool,
    pending_asks: Vec<String>,
    quit: bool,
}

/// Spawn the session worker thread. It ends on [`ToWorker::Shutdown`] or when
/// the UI hangs up.
pub fn spawn(
    rx: Receiver<ToWorker>,
    tx: Sender<UiEvent>,
    ctx: egui::Context,
) -> std::thread::JoinHandle<()> {
    std::thread::Builder::new()
        .name("freefall-session".into())
        .spawn(move || {
            let mut w = Worker {
                params: None,
                rep: Reporter { tx, ctx },
                rx,
                session: None,
                monitor: None,
                brain: None,
                owned_key: None,
                owned_token: None,
                want_connect: false,
                win_ready: false,
                pending_asks: Vec::new(),
                quit: false,
            };
            w.run();
        })
        .expect("spawn session worker")
}

impl Worker {
    fn run(&mut self) {
        loop {
            loop {
                match self.rx.try_recv() {
                    Ok(msg) => self.handle(msg),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        self.quit = true;
                        break;
                    }
                }
                if self.quit {
                    break;
                }
            }
            if self.quit {
                break;
            }
            if self.want_connect && self.params.is_some() {
                self.want_connect = false;
                self.attempt_connect();
            }
            if self.quit {
                break;
            }
            if self.session.is_some() {
                self.step_session();
            } else {
                // No session: sleep until the next message instead of spinning.
                match self.rx.recv_timeout(Duration::from_millis(50)) {
                    Ok(msg) => self.handle(msg),
                    Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
                    Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }
        }
        self.shutdown();
    }

    fn shutdown(&mut self) {
        if let Some(active) = self.session.take() {
            let mut client = active.client;
            let _ = client.stop_all("Freefall is quitting");
        }
        // Dropping the brain closes its stdin and ends it.
        self.brain = None;
    }

    fn handle(&mut self, msg: ToWorker) {
        match msg {
            ToWorker::Configure(p) => self.on_configure(*p),
            ToWorker::Ask(text) => {
                if let Some(active) = self.session.as_mut() {
                    match active.client.send_text(&text) {
                        Ok(()) => {
                            active.task_active = true;
                            active.last_frame = Instant::now() - Duration::from_secs(2);
                        }
                        Err(e) => self.rep.emit(UiEvent::Error {
                            code: "send".into(),
                            message: e,
                        }),
                    }
                } else {
                    self.pending_asks.push(text);
                    self.want_connect = true;
                }
            }
            ToWorker::Replay(text) => {
                if let Some(active) = self.session.as_mut() {
                    match active.client.send_replay(&text) {
                        Ok(()) => active.task_active = true,
                        Err(e) => self.rep.emit(UiEvent::Error {
                            code: "send".into(),
                            message: e,
                        }),
                    }
                } else {
                    self.pending_asks.push(text);
                    self.want_connect = true;
                }
            }
            ToWorker::Audio(pcm) => {
                let Some(active) = self.session.as_mut() else {
                    return;
                };
                // 200 ms frames (PCM16, 24 kHz, mono: 4800 samples = 9600 bytes).
                for chunk in pcm.chunks(9600) {
                    if let Err(e) = active.client.send_audio(chunk) {
                        self.rep.emit(UiEvent::Error {
                            code: "audio".into(),
                            message: e,
                        });
                        break;
                    }
                }
            }
            ToWorker::AudioEnd => {
                if let Some(active) = self.session.as_mut() {
                    match active.client.send_audio_end() {
                        Ok(()) => active.task_active = true,
                        Err(e) => self.rep.emit(UiEvent::Error {
                            code: "audio".into(),
                            message: e,
                        }),
                    }
                }
            }
            ToWorker::InsertAnswer(text) => {
                if let Some(active) = self.session.as_mut()
                    && let Err(e) = active.client.send_answer_insert(&text)
                {
                    self.rep.emit(UiEvent::Error {
                        code: "insert".into(),
                        message: e,
                    });
                }
            }
            ToWorker::Confirm(approved) => {
                if let Some(active) = self.session.as_mut() {
                    active.confirm_deadline = None;
                    if let Err(e) = active.client.reply_confirm(approved) {
                        self.rep.emit(UiEvent::Error {
                            code: "confirm".into(),
                            message: e,
                        });
                    }
                    self.rep.emit(UiEvent::Confirm(None));
                }
            }
            ToWorker::Stop => {
                if let Some(active) = self.session.take() {
                    let mut client = active.client;
                    let _ = client.stop_all("Stop pressed");
                }
                self.pending_asks.clear();
                self.rep.emit(UiEvent::Confirm(None));
                self.rep.emit(UiEvent::Stopped);
                // A fresh session is ready for the next request.
                self.want_connect = self.params.is_some();
            }
            ToWorker::Retry => {
                if let Some(active) = self.session.take() {
                    let mut client = active.client;
                    let _ = client.stop_all("Reconnecting");
                }
                self.want_connect = self.params.is_some();
            }
            ToWorker::Shutdown => self.quit = true,
        }
    }

    fn on_configure(&mut self, p: SessionParams) {
        let old = self.params.replace(p);
        let same = old.as_ref() == self.params.as_ref();
        if same && self.session.is_some() {
            return;
        }
        let brain_changed = match &old {
            None => true,
            Some(old) => {
                old.provider != self.params.as_ref().unwrap().provider
                    || old.decider != self.params.as_ref().unwrap().decider
                    || old.stt != self.params.as_ref().unwrap().stt
                    || old.brain_url != self.params.as_ref().unwrap().brain_url
                    || old.start_brain != self.params.as_ref().unwrap().start_brain
                    || old.fake != self.params.as_ref().unwrap().fake
                    || old.env_keys != self.params.as_ref().unwrap().env_keys
            }
        };
        if brain_changed {
            // Our brain took provider/decider/stt at launch; drop it so the
            // next connect starts it with the new settings.
            self.brain = None;
            self.owned_key = None;
            self.owned_token = None;
        }
        if let Some(active) = self.session.take() {
            let mut client = active.client;
            let _ = client.stop_all("Settings changed");
        }
        self.want_connect = true;
    }

    fn ensure_brain(&mut self) -> Result<Option<String>, String> {
        let p = self.params.clone().ok_or("not configured")?;
        let addr = loopback_addr(&p.brain_url)?;
        let key = format!(
            "{}\n{}\n{}\n{}\n{:?}",
            p.provider, p.decider, p.stt, p.brain_url, p.env_keys
        );
        if self.owned_key.as_deref().is_some_and(|k| k != key) {
            self.brain = None;
            self.owned_key = None;
            self.owned_token = None;
        }
        // The fake backends never need a brain process of their own; a dev
        // test may still point them at a running brain.
        if brain::listening(addr) {
            return Ok(self.owned_token.clone());
        }
        self.brain = None;
        self.owned_key = None;
        self.owned_token = None;
        if p.fake || !p.start_brain {
            return Ok(None);
        }
        let exe = std::env::current_exe().unwrap_or_default();
        let python = dev_python().or_else(|| brain::bundled_python(&exe));
        let Some(python) = python else {
            return Err(format!(
                "No brain is answering at {} and none could be started: there is no bundled brain next to the app and no .venv in the checkout. Install Freefall from the MSI, or in a checkout run `make venv`, or set FREEFALL_PYTHON to a python.exe that has the freefall brain installed.",
                p.brain_url
            ));
        };
        let token = freefall_client_core::owner::random_token_hex();
        let mut cmd = brain::command(&python, addr);
        if !p.provider.is_empty() {
            cmd.arg("--provider").arg(&p.provider);
        }
        if !p.decider.is_empty() {
            cmd.arg("--decider").arg(&p.decider);
        }
        if !p.stt.is_empty() {
            cmd.arg("--stt").arg(&p.stt);
        }
        for (k, v) in &p.env_keys {
            cmd.env(k, v);
        }
        cmd.env("FREEFALL_OWNER_TOKEN", &token);
        let started = StartedBrain::start(cmd, addr, brain::START_WAIT)?;
        for note in started.notes() {
            self.rep.emit(UiEvent::Log(note));
        }
        self.brain = Some(started);
        self.owned_key = Some(key);
        self.owned_token = Some(token.clone());
        Ok(Some(token))
    }

    fn attempt_connect(&mut self) {
        self.rep.emit(UiEvent::Status {
            state: ConnState::Connecting,
            note: None,
        });
        match self.connect() {
            Ok(mut active) => {
                self.rep.emit(UiEvent::Connected {
                    provider: active.provider.clone(),
                    decider: active.decider.clone(),
                });
                self.rep.emit(UiEvent::Status {
                    state: ConnState::Connected,
                    note: None,
                });
                let asks = std::mem::take(&mut self.pending_asks);
                for text in asks {
                    match active.client.send_text(&text) {
                        Ok(()) => {
                            active.task_active = true;
                            active.last_frame = Instant::now() - Duration::from_secs(2);
                        }
                        Err(e) => self.rep.emit(UiEvent::Error {
                            code: "send".into(),
                            message: e,
                        }),
                    }
                }
                self.session = Some(active);
            }
            Err(note) => {
                eprintln!("freefall: no session: {note}");
                self.rep.emit(UiEvent::Status {
                    state: ConnState::Unreachable,
                    note: Some(note),
                });
            }
        }
    }

    fn connect(&mut self) -> Result<Active, String> {
        let p = self.params.clone().ok_or("not configured")?;
        let owner_token = self.ensure_brain()?;
        if !self.win_ready {
            win::init()?;
            self.win_ready = true;
        }
        let private = p.private_app.clone();
        let target: Option<TargetBinding> = match private.as_deref() {
            Some(_name) if p.fake => Some(FAKE_TARGET),
            Some(name) => Some(win::find_target(name)?),
            None => None,
        };
        let backends = if p.fake {
            fakes::backends(target).0
        } else {
            win::backends(target, p.mode == Mode::Background)?
        };
        let scope = match &private {
            Some(name) => {
                let binding = target.ok_or("no target app")?;
                let display = if p.fake {
                    1
                } else {
                    let displays = backends.capture.displays();
                    match displays.as_slice() {
                        [] => return Err("no display".into()),
                        [only] => only.id,
                        _ => private_display(binding, &displays, &backends.capture.windows())
                            .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
                    }
                };
                CaptureScope::Private {
                    display,
                    binding,
                    name: name.clone(),
                }
            }
            None => CaptureScope::FullScreen { display: 1 },
        };

        if self.monitor.is_none() && !p.fake {
            match Monitor::start() {
                Ok(m) => self.monitor = Some(Arc::new(Mutex::new(m))),
                Err(e) => self.rep.emit(UiEvent::Log(format!("input monitor: {e}"))),
            }
        }

        let mut cfg = ClientConfig::new(freefall_windows::CLIENT_NAME);
        cfg.mode = p.mode;
        cfg.scope = scope;
        cfg.drive_consent = p.drive_consent;
        cfg.confirm = if p.confirmations {
            ConfirmPolicy::Ask
        } else {
            ConfirmPolicy::Deny
        };
        cfg.confirmations = Some(p.confirmations);
        cfg.owner_token = owner_token;
        cfg.platform = Some("windows".into());

        let transport = WsTransport::connect(&p.brain_url, Duration::from_secs(5))
            .map_err(freefall_windows::explain)?;
        let mut client = Client::new(cfg, transport, backends);
        if let Some(m) = &self.monitor {
            let m = m.clone();
            client.set_user_monitor(Box::new(move || {
                m.lock().map(|g| g.drain()).unwrap_or_default()
            }));
        }
        let created = client.start(Duration::from_secs(5))?;
        // First frame right away, as the CLI does; a refused capture is logged
        // and the session still connects (the reason shows in Log).
        match client.capture_once() {
            Ok(true) => {}
            Ok(false) => self.rep.emit(UiEvent::Log(
                client.log.last().cloned().unwrap_or_else(|| "first capture sent no frame".into()),
            )),
            Err(e) => self.rep.emit(UiEvent::Log(format!("capture: {e}"))),
        }
        Ok(Active {
            provider: created.provider.or_else(|| (!p.provider.is_empty()).then_some(p.provider)),
            decider: created.decider,
            client,
            task_active: false,
            last_frame: Instant::now(),
            results_seen: 0,
            log_seen: 0,
            confirm_deadline: None,
        })
    }

    fn step_session(&mut self) {
        let rep = self.rep.clone();
        let mut results_to_emit: Vec<CommandResult> = Vec::new();
        let mut logs_to_emit: Vec<String> = Vec::new();
        let mut brain_exit: Option<String> = None;
        let mut lost: Option<String> = None;
        let mut stopped = false;

        {
            let Some(active) = self.session.as_mut() else {
                return;
            };
            if let Err(e) = active.client.poll_user() {
                lost = Some(e);
            }
            if active.client.stopped() {
                stopped = true;
            }

            if lost.is_none() && !stopped {
                if let Some(deadline) = active.confirm_deadline
                    && Instant::now() >= deadline
                {
                    active.confirm_deadline = None;
                    let _ = active.client.reply_confirm(false);
                    rep.emit(UiEvent::Confirm(None));
                }

                match active.client.pump(Duration::from_millis(50)) {
                    Err(e) => lost = Some(e),
                    Ok(Some(event)) => match event {
                        BrainEvent::Label(l) => {
                            if matches!(l.label.as_str(), "Paused" | "Listening") {
                                active.task_active = false;
                            }
                            rep.emit(UiEvent::Label { label: l.label });
                        }
                        BrainEvent::Say(s) => rep.emit(UiEvent::Say(s.text)),
                        BrainEvent::Error(e) => rep.emit(UiEvent::Error {
                            code: e.code,
                            message: e.message,
                        }),
                        BrainEvent::TaskUpdated(t) => {
                            active.task_active = !matches!(t.state.as_str(), "done" | "stopped");
                            rep.emit(UiEvent::Task {
                                task_id: t.task_id,
                                state: t.state,
                                title: t.title,
                            });
                        }
                        BrainEvent::Commands(c) => {
                            let at = active.client.now();
                            let cmds = c
                                .cmds
                                .iter()
                                .map(|w| (w.cmd_id.clone(), w.line.clone()))
                                .collect();
                            rep.emit(UiEvent::Commands { at, cmds });
                        }
                        BrainEvent::Safety(s) => rep.emit(UiEvent::Safety(s)),
                        BrainEvent::Ink(ink) => rep.emit(UiEvent::Ink(ink)),
                        BrainEvent::ConfirmRequest(_) => {
                            if let Some(pending) = active.client.pending_confirm().cloned() {
                                let wait = pending.countdown_s.max(0.1);
                                active.confirm_deadline =
                                    Some(Instant::now() + Duration::from_secs_f64(wait));
                                rep.emit(UiEvent::Confirm(Some(pending)));
                            }
                        }
                        BrainEvent::SessionCreated(_) | BrainEvent::AxQuery(_) | BrainEvent::Other(_) => {}
                    },
                    Ok(None) => {}
                }
            }

            if active.client.results.len() > active.results_seen {
                results_to_emit.extend(active.client.results[active.results_seen..].iter().cloned());
                active.results_seen = active.client.results.len();
            }
            if active.client.log.len() > active.log_seen {
                logs_to_emit.extend(active.client.log[active.log_seen..].iter().cloned());
                active.log_seen = active.client.log.len();
            }
            if active.client.pending_confirm().is_none() && active.confirm_deadline.is_some() {
                active.confirm_deadline = None;
                rep.emit(UiEvent::Confirm(None));
            }

            if lost.is_none() && !stopped && active.task_active && active.last_frame.elapsed() >= Duration::from_secs(1) {
                active.last_frame = Instant::now();
                match active.client.capture_once() {
                    Ok(_) => {}
                    Err(e) => logs_to_emit.push(format!("capture: {e}")),
                }
            }

            if active.client.stopped() {
                stopped = true;
            }
        }

        for r in results_to_emit {
            rep.emit(UiEvent::Results(vec![r]));
        }
        for line in logs_to_emit {
            rep.emit(UiEvent::Log(line));
        }

        if stopped {
            self.session = None;
            rep.emit(UiEvent::Confirm(None));
            rep.emit(UiEvent::Status {
                state: ConnState::Stopped,
                note: Some("Stopped (Esc pressed twice)".into()),
            });
            rep.emit(UiEvent::Stopped);
            return;
        }
        if let Some(err) = lost {
            self.session = None;
            if let Some(b) = self.brain.as_mut()
                && let Some(why) = b.exited()
            {
                brain_exit = Some(why);
            }
            let note = match brain_exit {
                Some(why) => format!("{err}\n{why}"),
                None => err,
            };
            rep.emit(UiEvent::Confirm(None));
            rep.emit(UiEvent::Status {
                state: ConnState::Unreachable,
                note: Some(note),
            });
        }
    }
}

/// A repository checkout can point the app at its `.venv` brain for
/// development: `FREEFALL_PYTHON=...\.venv\Scripts\python.exe`. A checkout is
/// also found on its own: every folder above the exe is checked for
/// `.venv\Scripts\python.exe` (a release build in `clients\target\release`
/// finds the checkout's venv without any environment variable).
fn dev_python() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("FREEFALL_PYTHON") {
        let p = PathBuf::from(p);
        if p.is_file() {
            return Some(p);
        }
    }
    let mut dir = std::env::current_exe().ok()?.parent()?.to_path_buf();
    for _ in 0..6 {
        let python = dir.join(".venv").join("Scripts").join("python.exe");
        if python.is_file() {
            return Some(python);
        }
        if !dir.pop() {
            break;
        }
    }
    None
}
