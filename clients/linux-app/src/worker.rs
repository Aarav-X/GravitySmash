//! The session thread: one core `Client` over the tapped WebSocket, with the
//! Linux backends from `freefall_linux::wiring` (built in this thread, since
//! they are not `Send`). GTK never blocks on the brain.

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::CaptureScope;
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::Decision;
use freefall_client_core::session::{Client, ClientConfig};
use freefall_client_core::transport::WsTransport;
use freefall_linux::Watch;

use crate::msg::AppMsg;
use crate::tap::{Shared, Tap};

pub const CLIENT_NAME: &str = "freefall-tray/0.1";

#[derive(Debug, Clone, PartialEq)]
pub struct Spec {
    pub url: String,
    pub mode: Mode,
    /// Background mode binds the session to this app (Private capture).
    pub target_app: Option<String>,
    pub drive_consent: bool,
    /// The core fake backends instead of the Linux ones (development only:
    /// `FREEFALL_TRAY_FAKE_BACKENDS=1`).
    pub fake: bool,
}

#[derive(Debug)]
pub enum Cmd {
    Connect(Spec),
    Ask(String),
    Stop,
    Confirm { id: String, approved: bool },
    Audio(Vec<u8>),
    AudioEnd,
    Shutdown,
}

struct Live {
    c: Client<Tap<WsTransport>>,
    shared: Rc<RefCell<Shared>>,
    watch: Option<Box<dyn Watch>>,
    last_frame: Instant,
    capture_note: bool,
}

pub fn spawn(app: Sender<AppMsg>) -> Sender<Cmd> {
    let (tx, rx) = mpsc::channel();
    std::thread::Builder::new()
        .name("freefall-session".into())
        .spawn(move || run(rx, app))
        .expect("session thread starts");
    tx
}

fn backends(spec: &Spec, target: Option<(freefall_client_core::privacy::TargetBinding, &str)>) -> Result<(Backends, Option<Box<dyn Watch>>), String> {
    if spec.fake {
        return Ok((freefall_client_core::fakes::backends(target.map(|t| t.0)).0, None));
    }
    freefall_linux::wiring::backends(spec.mode, target).map_err(|e| format!("Linux backends: {e}"))
}

fn connect(spec: &Spec, app: &Sender<AppMsg>) -> Result<Live, String> {
    let target = match (&spec.target_app, spec.mode) {
        (Some(name), Mode::Background | Mode::Drive) if !name.trim().is_empty() => {
            let binding = if spec.fake {
                freefall_client_core::runner::FAKE_TARGET
            } else {
                freefall_linux::wiring::find_app(name.trim()).map_err(|e| format!("Cannot find the app \"{}\": {e}", name.trim()))?
            };
            Some((binding, name.trim().to_string()))
        }
        _ => None,
    };
    if !spec.fake && std::env::var_os("WAYLAND_DISPLAY").is_some() {
        let _ = app.send(AppMsg::Note("Starting screen capture: allow it in your desktop's screen sharing dialog.".into()));
    }
    let (b, watch) = backends(spec, target.as_ref().map(|t| (t.0, t.1.as_str())))?;
    let _ = app.send(AppMsg::Note(String::new()));
    // Background and Drive stop on Esc twice, so they need the monitor
    // (same rule as the freefall-linux command line, without its opt-out).
    if !spec.fake {
        freefall_linux::cli::check_monitor(spec.mode, watch.is_some(), false)?;
    }
    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = spec.mode;
    cfg.drive_consent = spec.mode == Mode::Drive && spec.drive_consent;
    if let Some((binding, name)) = target {
        cfg.scope = CaptureScope::Private { display: 1, binding, name };
    }
    let ws = WsTransport::connect(&spec.url, Duration::from_secs(5))?;
    let shared = Rc::new(RefCell::new(Shared::default()));
    let sink = app.clone();
    let tap = Tap::new(ws, shared.clone(), Box::new(move |e| {
        let _ = sink.send(AppMsg::Brain(e));
    }));
    let mut c = Client::new(cfg, tap, b);
    c.start(Duration::from_secs(5))?;
    Ok(Live { c, shared, watch, last_frame: Instant::now() - Duration::from_secs(10), capture_note: false })
}

impl Live {
    fn capture(&mut self, app: &Sender<AppMsg>) {
        self.last_frame = Instant::now();
        match self.c.capture_once() {
            Ok(true) => {}
            Ok(false) => {
                if let Some(why) = self.c.log.last()
                    && !self.capture_note
                {
                    self.capture_note = true;
                    let _ = app.send(AppMsg::Note(format!("No screen frame: {why}")));
                }
            }
            Err(e) if !self.capture_note => {
                self.capture_note = true;
                let _ = app.send(AppMsg::Note(format!("Screen capture failed: {e}")));
            }
            Err(_) => {}
        }
    }
}

fn run(rx: Receiver<Cmd>, app: Sender<AppMsg>) {
    let mut live: Option<Live> = None;
    let mut spec: Option<Spec> = None;
    let open = |s: &Spec, live: &mut Option<Live>| {
        *live = None;
        let _ = app.send(AppMsg::Connecting);
        eprintln!("freefall-tray: connecting to {} in {} mode", s.url, s.mode.as_str());
        match connect(s, &app) {
            Ok(l) => {
                eprintln!("freefall-tray: session started");
                let _ = app.send(AppMsg::Connected { brain: s.url.clone() });
                *live = Some(l);
            }
            Err(e) => {
                eprintln!("freefall-tray: session failed: {e}");
                let _ = app.send(AppMsg::Disconnected(e));
            }
        }
    };
    loop {
        let wait = if live.is_some() { Duration::from_millis(5) } else { Duration::from_millis(250) };
        let first = match rx.recv_timeout(wait) {
            Ok(c) => Some(c),
            Err(RecvTimeoutError::Timeout) => None,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        for cmd in first.into_iter().chain(std::iter::from_fn(|| rx.try_recv().ok())) {
            match cmd {
                Cmd::Shutdown => {
                    if let Some(l) = &live {
                        l.shared.borrow_mut().stop_task();
                    }
                    if let Some(l) = live.as_mut() {
                        let _ = l.c.pump(Duration::from_millis(1));
                    }
                    return;
                }
                Cmd::Connect(s) => {
                    open(&s, &mut live);
                    spec = Some(s);
                }
                Cmd::Ask(text) => {
                    if live.as_ref().is_none_or(|l| l.c.stopped())
                        && let Some(s) = &spec
                    {
                        open(s, &mut live); // Esc twice ended the last session for good
                    }
                    let Some(l) = live.as_mut() else {
                        let _ = app.send(AppMsg::Note("Not connected to the brain.".into()));
                        continue;
                    };
                    l.capture(&app);
                    if let Err(e) = l.c.send_text(&text) {
                        live = None;
                        let _ = app.send(AppMsg::Disconnected(e));
                    }
                }
                Cmd::Stop => {
                    if let Some(l) = &live {
                        let had = l.shared.borrow_mut().stop_task();
                        let _ = app.send(AppMsg::Stopped(if had { "Stopped." } else { "Nothing to stop." }.into()));
                    }
                }
                Cmd::Confirm { id, approved } => {
                    if let Some(l) = &live {
                        l.shared.borrow_mut().answer(&id, approved);
                    }
                }
                Cmd::Audio(pcm) => {
                    if let Some(l) = live.as_mut()
                        && let Err(e) = l.c.send_audio(&pcm)
                    {
                        let _ = app.send(AppMsg::Note(format!("Audio not sent: {e}")));
                    }
                }
                Cmd::AudioEnd => {
                    if let Some(l) = live.as_mut() {
                        l.capture(&app);
                        match l.c.end_audio() {
                            Ok(true) => {}
                            Ok(false) => {
                                let _ = app.send(AppMsg::Note("No sound from the microphone.".into()));
                            }
                            Err(e) => {
                                let _ = app.send(AppMsg::Note(format!("Audio not sent: {e}")));
                            }
                        }
                    }
                }
            }
        }
        let Some(l) = live.as_mut() else { continue };
        if let Err(e) = l.c.pump(Duration::from_millis(20)) {
            live = None;
            let _ = app.send(AppMsg::Disconnected(e));
            continue;
        }
        if let Some(w) = l.watch.as_mut() {
            for e in w.poll() {
                match l.c.on_user_event(e) {
                    Ok(Decision::KillAll) => {
                        l.shared.borrow_mut().deny_all();
                        let _ = app.send(AppMsg::Stopped("Esc pressed twice: everything stopped.".into()));
                    }
                    Ok(_) => {}
                    Err(e) => {
                        let _ = app.send(AppMsg::Note(e));
                    }
                }
            }
        }
        let busy = l.shared.borrow().active_task.is_some();
        if busy && !l.c.stopped() && l.last_frame.elapsed() >= Duration::from_secs(1) {
            l.capture(&app);
        }
    }
}
