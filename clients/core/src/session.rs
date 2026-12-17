//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{Accessibility, AxAction, Backends, Capture, Input};
use crate::eyes::{self, Act, Done, Eyes, Job, Shot};
use crate::lines::{self, Line};
use crate::media::{self, MediaKind};
use crate::plan::{self, Mapping};
use crate::privacy::{self, AxNode, CaptureScope, FrameGuard, ProcessProbe, TargetBinding};
use crate::protocol::*;
use crate::safety::{self, ConfirmPolicy, Decision, InputArbiter, UserEvent};
use crate::transport::{Incoming, Transport};

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "freefall-windows/0.2".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// A client with a microphone and a speaker (the Windows app): declares
    /// `live` and `voice.out`, so it may start Live and gets the agent's voice.
    pub live: bool,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            live: false,
        }
    }
}

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;

const KEEP_FRAMES: usize = 16;
const KEEP_TABLES: usize = 8;
/// The frame after a batch that posted input is captured at least this
/// long after its results went out, so it shows what the input did.
pub const SETTLE: Duration = Duration::from_millis(200);
/// How long a typed request waits for the frame sent before it.
pub const ASK_WAIT: Duration = Duration::from_secs(1);

/// Where frames and element tables are read.
enum Sight {
    /// On the session thread, one call at a time (the command-line clients).
    Here(Box<dyn Capture>, Box<dyn Accessibility>),
    /// On a thread of their own (the app).
    Away(Box<Away>),
}

/// The session's side of the eyes thread: what is in flight there.
struct Away {
    eyes: Eyes,
    ids: u64,
    /// The one frame job in flight: a slow one delays the next frame.
    frame: Option<FrameJob>,
    /// Frame jobs started, and the newest that came back whole (its frame,
    /// and in Private mode its table or the table's failure).
    frames_started: u64,
    frames_back: u64,
    /// `ax.query` reads in flight: (job, query, frame size).
    queries: Vec<(u64, String, [u32; 2])>,
    /// The element command at the front of the queue, running there.
    element: Option<u64>,
    /// Typed requests waiting for the frame before them.
    texts: VecDeque<HeldText>,
}

struct FrameJob {
    id: u64,
    number: u64,
    /// A typed request waits for it: Live going off does not drop it.
    keep: bool,
    /// What it still returns is thrown away.
    drop: bool,
    /// The frame went out; its table comes next.
    sent: Option<(u32, Mapping)>,
}

struct HeldText {
    text: String,
    /// The frame job it waits for.
    after: u64,
    until: Instant,
}

const POINTER_REFUSAL_HINT: &str =
    "Background pointer input refused. Check that the requested point is inside the target window and unobstructed.";
const KEYBOARD_REFUSAL_HINT: &str = "Background keyboard/text input refused. Check that the target window is still open and the intended field is selected.";

struct InputRefusal {
    cmd_id: String,
    hint: &'static str,
}

/// Only attribute refusals when the plan identifies exactly one input family.
fn refusal_hint(events: &[plan::PlannedEvent]) -> Option<&'static str> {
    let (mut pointer, mut keys) = (false, false);
    for e in events {
        match e {
            plan::PlannedEvent::MouseMove { .. }
            | plan::PlannedEvent::MouseDown { .. }
            | plan::PlannedEvent::MouseUp { .. }
            | plan::PlannedEvent::Scroll { .. } => pointer = true,
            plan::PlannedEvent::KeyDown { .. }
            | plan::PlannedEvent::KeyUp { .. }
            | plan::PlannedEvent::Unicode { .. } => keys = true,
            plan::PlannedEvent::Sleep { .. } => {}
        }
    }
    match (pointer, keys) {
        (true, false) => Some(POINTER_REFUSAL_HINT),
        (false, true) => Some(KEYBOARD_REFUSAL_HINT),
        _ => None,
    }
}

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    sight: Sight,
    input: Box<dyn Input>,
    probe: Box<dyn ProcessProbe>,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    frames: VecDeque<(u32, Mapping)>,
    guard: FrameGuard,
    tables: VecDeque<(String, Vec<AxElement>)>,
    last_table: Option<(Vec<AxElement>, [u32; 2])>,
    table_serial: u32,
    arbiter: InputArbiter,
    /// Commands not finished yet, the running one first.
    queue: VecDeque<WireCommand>,
    /// When the `wait` at the front of the queue is over.
    wake: Option<Instant>,
    /// Results not sent yet.
    finished: Vec<CommandResult>,
    stopped: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
    /// Local Windows diagnostics, kept separate from the session log and wire results.
    refusals: Vec<InputRefusal>,
    /// The agent's voice (PCM16 24 kHz mono) not yet taken by the speaker.
    voice: VecDeque<Vec<u8>>,
    audio_seq: u32,
    /// Confirmations held for the user (`ConfirmPolicy::Ask`), oldest first.
    pub confirms: Vec<ConfirmRequest>,
    /// A frame is wanted as soon as none is in flight; `true` when a typed
    /// request waits for it.
    want: Option<bool>,
    /// When the last frame was started ([`Client::see`] paces from it).
    last_frame: Option<Instant>,
    /// Input was posted since the last results went out.
    posted: bool,
    /// Session clock from which the frame after an input may be captured.
    settle: Option<f64>,
    /// A frame, table or action failed or was refused since the last frame
    /// that went out whole.
    blind: bool,
    /// When the probe was last asked whether the bound app runs, and its answer.
    alive_at: Option<Instant>,
    gone: bool,
}

impl<T: Transport> Client<T> {
    /// A session that captures and reads controls on the calling thread.
    pub fn new(cfg: ClientConfig, t: T, b: Backends) -> Self {
        Self::with_sight(cfg, t, Sight::Here(b.capture, b.ax), b.input, b.probe)
    }

    /// A session whose capture and controls run on the eyes thread: nothing
    /// here waits for the screen or for another app. Frames go out through
    /// [`Client::see`], typed requests through [`Client::ask`].
    pub fn with_eyes(cfg: ClientConfig, t: T, input: Box<dyn Input>, probe: Box<dyn ProcessProbe>, eyes: Eyes) -> Self {
        let away = Away {
            eyes,
            ids: 0,
            frame: None,
            frames_started: 0,
            frames_back: 0,
            queries: Vec::new(),
            element: None,
            texts: VecDeque::new(),
        };
        Self::with_sight(cfg, t, Sight::Away(Box::new(away)), input, probe)
    }

    fn with_sight(cfg: ClientConfig, t: T, sight: Sight, input: Box<dyn Input>, probe: Box<dyn ProcessProbe>) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        Client {
            cfg,
            t,
            sight,
            input,
            probe,
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            frames: VecDeque::new(),
            guard,
            tables: VecDeque::new(),
            last_table: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            queue: VecDeque::new(),
            wake: None,
            finished: Vec::new(),
            stopped: false,
            monitor: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
            refusals: Vec::new(),
            voice: VecDeque::new(),
            audio_seq: 0,
            confirms: Vec::new(),
            want: None,
            last_frame: None,
            posted: false,
            settle: None,
            blind: false,
            alive_at: None,
            gone: false,
        }
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![CAPABILITIES[0].to_string()];
        if target_app.is_some() {
            capabilities.push(CAPABILITIES[1].to_string()); // element tables need a bound target
        }
        if self.cfg.live {
            capabilities.extend(LIVE_CAPABILITIES.iter().map(|c| c.to_string()));
        }
        // The brain uses the first display until the frame metadata arrives.
        let mut displays = match &self.sight {
            Sight::Here(capture, _) => capture.displays(),
            Sight::Away(a) => a.eyes.displays().to_vec(),
        };
        if self.cfg.platform.as_deref() == Some("windows")
            && let CaptureScope::Private { display, .. } = self.cfg.scope
            && let Some(index) = displays.iter().position(|d| d.id == display)
        {
            displays[..=index].rotate_right(1);
        }
        let create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays,
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
        };
        self.send(ev::SESSION_CREATE, &create)?;
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if let Some(BrainEvent::SessionCreated(c)) = self.pump(deadline - Instant::now())? {
                return Ok(c);
            }
        }
        Err("no session.created from the brain".into())
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Start Live: the brain hears the microphone from now on and, with
    /// `speak`, answers aloud. Needs `ClientConfig::live`.
    pub fn live_start(&mut self, speak: bool) -> Result<(), String> {
        if !self.cfg.live {
            return Err("this client has no microphone or speaker".into());
        }
        let start = LiveStart {
            provider: None,
            speak: Some(speak),
        };
        self.send(ev::LIVE_START, &start)
    }

    pub fn live_stop(&mut self) -> Result<(), String> {
        self.voice.clear();
        self.send(ev::LIVE_STOP, &json!({}))
    }

    /// One chunk of microphone audio, PCM16 24 kHz mono. Sent only while
    /// Live is on (the app's microphone is closed otherwise).
    pub fn send_audio(&mut self, pcm: &[u8]) -> Result<(), String> {
        if self.stopped || pcm.is_empty() || pcm.len() % 2 != 0 {
            return Ok(());
        }
        self.audio_seq += 1;
        self.t
            .send_binary(media::encode(MediaKind::AudioIn, self.now(), self.audio_seq, pcm))
    }

    /// The agent's voice received since the last call, oldest first.
    pub fn take_voice(&mut self) -> Vec<Vec<u8>> {
        self.voice.drain(..).collect()
    }

    /// The user's answer to a held confirmation. An unknown or already
    /// answered id sends nothing.
    pub fn answer_confirm(&mut self, confirm_id: &str, approved: bool) -> Result<(), String> {
        let Some(i) = self.confirms.iter().position(|r| r.confirm_id == confirm_id) else {
            return Ok(());
        };
        self.confirms.remove(i);
        let approved = approved && !self.stopped;
        self.log.push(format!("confirm {confirm_id}: {approved} by the user"));
        self.send(
            ev::CONFIRM_REPLY,
            &ConfirmReply {
                confirm_id: confirm_id.to_string(),
                approved,
            },
        )
    }

    /// The app's Stop: exactly what Esc twice does. The session stops for
    /// good (a new one is needed), held input is let go, the brain ends the
    /// task and Live.
    pub fn user_stop(&mut self) -> Result<(), String> {
        if self.stopped {
            return Ok(());
        }
        self.stopped = true;
        self.halt(NackScope::Escape)
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent. A
    /// failed grab or controls read is an error. With the eyes on their own
    /// thread this only asks for a frame, and [`Client::see`] sends it.
    pub fn capture_once(&mut self) -> Result<bool, String> {
        if matches!(self.sight, Sight::Away(_)) {
            self.want_frame(false);
            self.start_frame()?;
            return Ok(false);
        }
        self.capture_here(true)
    }

    /// Frames for a client that watches the screen: one every `every` (None:
    /// none, and frames still in flight are thrown away unless a typed
    /// request waits for them), and one captured [`SETTLE`] after a batch
    /// that posted input went out, in place of the regular one. A failed
    /// frame or table is logged and skipped; only a lost connection is an
    /// error. With the eyes on their own thread this is also where their
    /// results are checked and sent and held requests go out, so call it
    /// on every pass of the loop.
    pub fn see(&mut self, every: Option<Duration>) -> Result<(), String> {
        self.take_done()?;
        if self.stopped {
            self.drop_eyes(true);
            return Ok(());
        }
        match every {
            None => {
                self.settle = None;
                self.drop_eyes(false);
            }
            Some(every) => {
                if self.frame_due(every) {
                    self.want_frame(false);
                }
            }
        }
        self.start_frame()?;
        self.release_texts()
    }

    /// A typed request, after a frame of the screen as it is now, so the
    /// brain plans from it. With the eyes on their own thread the text waits
    /// for that frame and its table for at most [`ASK_WAIT`], then goes anyway.
    pub fn ask(&mut self, text: &str) -> Result<(), String> {
        let Sight::Away(a) = &mut self.sight else {
            self.want_frame(true);
            self.start_frame()?;
            return self.send_text(text);
        };
        if self.stopped || self.guard.tripped().is_some() {
            return self.send_text(text);
        }
        a.texts.push_back(HeldText {
            text: text.to_string(),
            after: a.frames_started + 1,
            until: Instant::now() + ASK_WAIT,
        });
        self.want_frame(true);
        self.start_frame()
    }

    /// The bound app instance has ended (the shared app was closed; a
    /// minimized or hidden one still runs). Asks the probe again when its
    /// last answer is older than `within`. Full screen: never.
    pub fn target_gone(&mut self, within: Duration) -> bool {
        let Some(t) = self.binding() else { return false };
        if !self.gone && self.alive_at.is_none_or(|at| at.elapsed() >= within) {
            self.alive_at = Some(Instant::now());
            self.gone = self.probe.start_time(t.pid) != Some(t.start_time);
        }
        self.gone
    }

    fn frame_due(&self, every: Duration) -> bool {
        // The frame after an input stands in for the regular one, which waits
        // for it when it is less than SETTLE away.
        if let Some(at) = self.settle
            && self.queue.is_empty()
        {
            return self.now() >= at;
        }
        self.last_frame.is_none_or(|t| t.elapsed() >= every)
    }

    fn want_frame(&mut self, keep: bool) {
        self.want = Some(keep || self.want == Some(true));
    }

    /// Start the wanted frame: on this thread, or on the eyes thread when
    /// none is in flight there.
    fn start_frame(&mut self) -> Result<(), String> {
        let Some(keep) = self.want else { return Ok(()) };
        if self.stopped || self.guard.tripped().is_some() {
            self.want = None;
            return Ok(());
        }
        let now = self.now();
        let start = Instant::now();
        match &mut self.sight {
            Sight::Here(..) => {
                self.want = None;
                self.last_frame = Some(start);
                self.settle = self.settle.filter(|at| now < *at);
                self.capture_here(false)?;
            }
            Sight::Away(a) => {
                if a.frame.is_some() {
                    return Ok(());
                }
                self.want = None;
                self.last_frame = Some(start);
                // The job reads the clock when it starts, not before now.
                self.settle = self.settle.filter(|at| now < *at);
                a.ids += 1;
                a.frames_started += 1;
                a.frame = Some(FrameJob {
                    id: a.ids,
                    number: a.frames_started,
                    keep,
                    drop: false,
                    sent: None,
                });
                a.eyes.send(Job::Frame {
                    id: a.ids,
                    scope: self.cfg.scope.clone(),
                    clock: self.started,
                });
            }
        }
        Ok(())
    }

    /// What the eyes thread returns is thrown away from now on: everything
    /// after a stop (`all`), else the frames no typed request waits for.
    fn drop_eyes(&mut self, all: bool) {
        if all || self.want == Some(false) {
            self.want = None;
        }
        if let Sight::Away(a) = &mut self.sight {
            if let Some(job) = &mut a.frame
                && (all || !job.keep)
            {
                job.drop = true;
            }
            if all {
                a.texts.clear();
                a.queries.clear();
            }
        }
    }

    fn capture_here(&mut self, strict: bool) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        let Sight::Here(capture, _) = &mut self.sight else {
            return Ok(false);
        };
        // Commands run in this same loop, so no input is posted during the grab.
        let shot = eyes::shoot(capture.as_mut(), &self.cfg.scope, self.started);
        let Some((seq, m)) = self.send_frame(shot, strict)? else {
            return Ok(false);
        };
        if let Some(target) = self.binding()
            && let Sight::Here(_, ax) = &mut self.sight
        {
            match ax.tree(target, m.region, m.frame) {
                Ok(tree) => self.send_table(target, seq, m, &tree)?,
                Err(e) if strict => return Err(e),
                Err(e) => {
                    self.blind(format!("capture failed: controls: {e}"));
                    return Ok(true);
                }
            }
        }
        self.seen();
        Ok(true)
    }

    /// Check one capture cycle's frame and send it. Returns its sequence
    /// number and mapping when it went out. `strict`: a failed grab is an
    /// error, not a log line.
    fn send_frame(&mut self, shot: Shot, strict: bool) -> Result<Option<(u32, Mapping)>, String> {
        let (display, plan, frame, captured) = match shot {
            Shot::Took {
                display,
                plan,
                frame,
                captured,
            } => (display, plan, frame, captured),
            Shot::Refused(why) => {
                self.blind(format!("no frame: {why:?}"));
                return Ok(None);
            }
            Shot::Failed(e) if strict => return Err(e),
            Shot::Failed(e) => {
                self.blind(format!("capture failed: {e}"));
                return Ok(None);
            }
        };
        if !self.guard.allow(frame.owner, self.probe.as_ref()) {
            let why = self.guard.tripped().unwrap_or("guard").to_string();
            self.blind(format!("capture stopped: {why}"));
            return Ok(None);
        }
        self.seq += 1;
        let seq = self.seq;
        let m = Mapping {
            region: plan.region,
            frame: [frame.width, frame.height],
        };
        // Recorded before the brain can name it.
        self.frames.push_back((seq, m));
        while self.frames.len() > KEEP_FRAMES {
            self.frames.pop_front();
        }
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: None,
            region: private.then_some(plan.region),
            windows: plan.windows,
            captured: Some(captured),
        };
        self.send(ev::FRAME_META, &meta)?;
        Ok(Some((seq, m)))
    }

    /// A frame or table did not go out: say why (the app shows these lines).
    fn blind(&mut self, line: String) {
        self.blind = true;
        self.log.push(line);
    }

    /// A frame and its table went out whole.
    fn seen(&mut self) {
        if std::mem::take(&mut self.blind) {
            self.log.push("capture ok".into());
        }
    }

    fn send_table(&mut self, target: TargetBinding, seq: u32, m: Mapping, tree: &[AxNode]) -> Result<(), String> {
        let size = m.frame;
        let (elements, truncated) = privacy::element_table(tree, target, size);
        if self.last_table.as_ref() == Some(&(elements.clone(), size))
            && let Some((table, _)) = self.tables.back()
        {
            let table = table.clone();
            return self.send(
                ev::AX_ELEMENTS,
                &AxElements {
                    table,
                    frame_seq: seq,
                    frame: size,
                    elements: None,
                    truncated: None,
                    unchanged: Some(true),
                },
            );
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), elements.clone()));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((elements.clone(), size));
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
            },
        )
    }

    /// Check and send what the eyes thread finished.
    fn take_done(&mut self) -> Result<(), String> {
        loop {
            let Sight::Away(a) = &mut self.sight else { return Ok(()) };
            let Some(done) = a.eyes.poll() else { return Ok(()) };
            self.on_done(done)?;
        }
    }

    fn on_done(&mut self, done: Done) -> Result<(), String> {
        let Sight::Away(a) = &mut self.sight else { return Ok(()) };
        match done {
            Done::Frame { id, shot } => {
                let Some(mut job) = a.frame.take_if(|j| j.id == id) else {
                    return Ok(());
                };
                let table = matches!(shot, Shot::Took { .. }) && self.cfg.scope.binding().is_some();
                // A typed request waits for the table too (or its failure):
                // the brain plans with the element ids of this frame.
                if !table {
                    a.frames_back = job.number;
                }
                if !job.drop && !self.stopped {
                    job.sent = self.send_frame(shot, false)?;
                    job.drop = job.sent.is_none();
                    if job.sent.is_some() && !table {
                        self.seen();
                    }
                }
                if table && let Sight::Away(a) = &mut self.sight {
                    a.frame = Some(job);
                }
            }
            Done::Table { id, tree } => {
                let Some(job) = a.frame.take_if(|j| j.id == id) else {
                    return Ok(());
                };
                a.frames_back = job.number;
                if let (false, false, Some((seq, m)), Some(target)) = (job.drop, self.stopped, job.sent, self.binding())
                {
                    match tree {
                        Ok(tree) => {
                            self.send_table(target, seq, m, &tree)?;
                            self.seen();
                        }
                        Err(e) => self.blind(format!("capture failed: controls: {e}")),
                    }
                }
            }
            Done::Tree { id, tree } => {
                let Some(i) = a.queries.iter().position(|q| q.0 == id) else {
                    return Ok(());
                };
                let (_, query_id, frame) = a.queries.remove(i);
                let Some(target) = self.binding().filter(|_| !self.stopped) else {
                    return Ok(());
                };
                let elements = match tree {
                    Ok(tree) => privacy::element_table(&tree, target, frame).0,
                    Err(e) => {
                        // No elements, as for a target with none: the brain
                        // carries on from the pixels.
                        self.log.push(format!("ax query failed: {e}"));
                        Vec::new()
                    }
                };
                self.send_ax_result(query_id, elements, Some(frame))?;
            }
            Done::Act { id, at, result } => {
                if a.element != Some(id) {
                    return Ok(()); // answered already: stopped, or the task ended
                }
                a.element = None;
                let Some(c) = self.queue.pop_front() else { return Ok(()) };
                if result.is_ok() && !self.cfg.mode.posts_nothing() {
                    self.posted = true;
                }
                self.finished.push(command_result(&c.cmd_id, at, result));
                self.run_queue()?;
            }
        }
        Ok(())
    }

    /// Typed requests whose frame came back, or that waited long enough.
    fn release_texts(&mut self) -> Result<(), String> {
        loop {
            let Sight::Away(a) = &mut self.sight else { return Ok(()) };
            let ready = a
                .texts
                .front()
                .is_some_and(|h| h.after <= a.frames_back || Instant::now() >= h.until);
            if !ready {
                return Ok(());
            }
            let held = a.texts.pop_front().expect("checked above");
            self.send_text(&held.text)?;
        }
    }

    fn send_ax_result(
        &mut self,
        query_id: String,
        elements: Vec<AxElement>,
        frame: Option<[u32; 2]>,
    ) -> Result<(), String> {
        let app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        self.send(
            ev::AX_RESULT,
            &AxResult {
                query_id,
                app,
                elements,
                frame,
            },
        )
    }

    /// Receive and handle at most one message, and carry on after a `wait`
    /// that is over. Returns early when a `wait` ends before `timeout`.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let left = |t: Instant| t.saturating_duration_since(Instant::now());
        let timeout = self.wake.map_or(timeout, |t| timeout.min(left(t)));
        let text = match self.t.recv(timeout)? {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(b)) => {
                // The agent's voice, kept for the speaker of a client that
                // asked for it; other media from the brain is ignored.
                if self.cfg.live
                    && let Ok((MediaKind::VoiceOut, _, _, pcm)) = media::decode(&b)
                    && !self.stopped
                {
                    self.voice.push_back(pcm.to_vec());
                }
                return Ok(None);
            }
            Some(Incoming::Closed) => return Err("brain closed the session".into()),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text)?;
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Label(l) => {
                if matches!(l.label.as_str(), "Paused" | "Listening") {
                    // The task ended. As on macOS, what is left never runs and
                    // nothing stays held; the brain forgets its holds here too.
                    self.clear_queue();
                    self.release_input();
                }
                self.labels.push(l.label.clone());
            }
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) if self.cfg.confirm == ConfirmPolicy::Ask && !self.stopped => {
                self.log.push(format!("confirm asked: {}", r.summary));
                self.confirms.push(r.clone());
            }
            BrainEvent::ConfirmRequest(r) => {
                let approved = self.cfg.confirm == ConfirmPolicy::Approve && !self.stopped;
                self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; without one, nothing (no other app is read).
                let (elements, frame) = match (self.binding(), self.frames.back().map(|(_, m)| *m), &mut self.sight) {
                    (Some(target), Some(m), Sight::Here(_, ax)) => {
                        let tree = ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    (Some(target), Some(m), Sight::Away(a)) => {
                        // Answered when the eyes thread has read the tree.
                        a.ids += 1;
                        a.queries.push((a.ids, q.query_id.clone(), m.frame));
                        a.eyes.send(Job::Tree {
                            id: a.ids,
                            target,
                            map: m,
                        });
                        return Ok(());
                    }
                    _ => (Vec::new(), None),
                };
                self.send_ax_result(q.query_id.clone(), elements, frame)?;
            }
            // The gate is done with this command: a confirmation asked for it
            // is settled (by the user here, by voice, or by the countdown).
            BrainEvent::SafetyFinished(e) => self.confirms.retain(|r| r.cmd_id.as_deref() != Some(e.cmd_id.as_str())),
            BrainEvent::LiveState(l) if !l.on => self.voice.clear(),
            BrainEvent::LiveActivity(a) if a.interrupted => self.voice.clear(),
            BrainEvent::TaskUpdated(_)
            | BrainEvent::LiveState(_)
            | BrainEvent::LiveTranscript(_)
            | BrainEvent::LiveActivity(_)
            | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
            // The user moves first: a takeover or Esc twice since the last
            // command NACKs the rest, which then never run.
            if self.poll_user()? != Decision::Ignore {
                break;
            }
            // An element command running on the eyes thread stays at the
            // front, as a `wait` does, until its result comes back.
            if matches!(&self.sight, Sight::Away(a) if a.element.is_some()) {
                break;
            }
            if let Ok(Line::Wait { ms }) = lines::parse(&c.line)
                && !self.stopped
            {
                let now = Instant::now();
                if now < *self.wake.get_or_insert(now + Duration::from_millis(ms)) {
                    break;
                }
                self.wake = None;
            }
            let Some(result) = self.execute(&c) else { break };
            self.finished.push(result);
            self.queue.pop_front();
        }
        self.send_results()
    }

    /// Drop every queued command without running or answering it (the task
    /// ended); an element command in flight is forgotten too.
    fn clear_queue(&mut self) {
        self.queue.clear();
        self.wake = None;
        if let Sight::Away(a) = &mut self.sight {
            a.element = None;
            a.eyes.halt();
        }
    }

    fn send_results(&mut self) -> Result<(), String> {
        if self.finished.is_empty() {
            return Ok(());
        }
        if std::mem::take(&mut self.posted) {
            // The next frame shows what this batch did (contract 7).
            self.settle = Some(self.now() + SETTLE.as_secs_f64());
        }
        let results = std::mem::take(&mut self.finished);
        self.results.extend(results.iter().cloned());
        self.send(ev::COMMAND_RESULTS, &CommandResults { results })
    }

    /// Run one command. None: it runs on the eyes thread and is answered
    /// when it comes back.
    fn execute(&mut self, c: &WireCommand) -> Option<CommandResult> {
        let outcome = self.run(c).transpose()?;
        Some(command_result(&c.cmd_id, self.now(), outcome))
    }

    fn run(&mut self, c: &WireCommand) -> Result<Option<Value>, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if !line.posts_input() {
            return Ok(Some(json!({ "via": "noop" })));
        }
        let target = self.binding();
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if line.is_element() {
            return self.run_element(c, &line);
        }
        self.run_input(c, &line, target).map(Some)
    }

    fn run_input(&mut self, c: &WireCommand, line: &Line, target: Option<TargetBinding>) -> Result<Value, String> {
        if matches!(line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target } = line {
            return self.open(target);
        }
        let seq = c.frame_seq.or(c.seq).ok_or("no_frame_mapping")?;
        let mapping = self
            .frames
            .iter()
            .find(|(s, _)| *s == seq)
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        let events = plan::plan(line, &mapping)?;
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        match self.input.post(&events, self.cfg.mode, target) {
            Ok(via) => {
                self.posted = true;
                Ok(json!({ "via": via }))
            }
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                if self.cfg.platform.as_deref() == Some("windows")
                    && self.cfg.mode == Mode::Background
                    && e == "off_target_window"
                    && let Some(hint) = refusal_hint(&events)
                {
                    self.refusals.push(InputRefusal {
                        cmd_id: c.cmd_id.clone(),
                        hint,
                    });
                }
                Err(e)
            }
        }
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.input.let_go()
        } else {
            self.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    pub fn poll_user(&mut self) -> Result<Decision, String> {
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; the clients
    /// have no launcher yet, so acting says so instead of acknowledging it.
    fn open(&self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        if let CaptureScope::Private { name: target, .. } = &self.cfg.scope
            && app(name) != app(target)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        Err("bad_command: this client cannot open apps or folders yet".into())
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Option<Value>, String> {
        let target = self.binding().ok_or("no_target_app")?;
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        let (_, table) = self.tables.iter().find(|(t, _)| *t == r.table).ok_or("stale_target")?;
        let listed = table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?;
        let map = self.frames.back().map(|(_, m)| *m).ok_or("no_frame_mapping")?;
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        let act = Act {
            target,
            map,
            listed,
            n,
            action,
            mode: self.cfg.mode,
        };
        match &mut self.sight {
            Sight::Here(_, ax) => {
                let observed = eyes::act(ax.as_mut(), &act, &|| true)?;
                self.posted |= !self.cfg.mode.posts_nothing();
                Ok(Some(observed))
            }
            Sight::Away(a) => {
                a.ids += 1;
                a.element = Some(a.ids);
                a.eyes.send(Job::Act {
                    id: a.ids,
                    clock: self.started,
                    halts: a.eyes.halts(),
                    act: Box::new(act),
                });
                Ok(None)
            }
        }
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover follows the macOS client: it applies while commands are in
    /// flight or the agent holds a key or button, and not in background or
    /// guide mode (the user keeps working elsewhere there). Esc twice applies
    /// in every mode. Both let go of whatever the agent holds.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        let busy = interrupts && (!self.queue.is_empty() || !self.input.held().is_empty());
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        self.halt(scope)?;
        Ok(d)
    }

    /// Drop what is queued, let go of held input and tell the brain why.
    fn halt(&mut self, scope: NackScope) -> Result<(), String> {
        if scope == NackScope::Escape {
            self.voice.clear();
            // A held confirmation is denied: nothing approved runs after a stop.
            for r in std::mem::take(&mut self.confirms) {
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id,
                        approved: false,
                    },
                )?;
            }
        }
        let released = self.release_input();
        self.wake = None;
        // An element command still running on the eyes thread is answered
        // here with the rest and does not act if it has not yet; what it
        // returns later is thrown away.
        if let Sight::Away(a) = &mut self.sight {
            a.element = None;
            a.eyes.halt();
        }
        let cmd_ids: Vec<String> = self.queue.drain(..).map(|c| c.cmd_id).collect();
        let at = self.now();
        self.finished.extend(cmd_ids.iter().map(|id| CommandResult {
            cmd_id: id.clone(),
            ok: false,
            at,
            error: Some(eyes::INTERRUPTED.into()),
            observed: None,
        }));
        let nack = InputNack {
            scope,
            cmd_ids,
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        self.send_results()
    }

    /// `client.state` with the pointer and held keys. `frontmost` is the
    /// frontmost app instance; only the target's name is ever sent.
    pub fn send_state(
        &mut self,
        held: Vec<String>,
        pointer: Point,
        frontmost: Option<TargetBinding>,
    ) -> Result<(), String> {
        let state = ClientState {
            held,
            frontmost_app: privacy::frontmost_for_wire(frontmost, &self.cfg.scope),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
        };
        self.send(ev::CLIENT_STATE, &state)
    }

    /// Keys and buttons the agent holds down now (for `client.state`).
    pub fn held(&self) -> Vec<String> {
        self.input.held()
    }

    /// The CLI prints these once at exit, after releasing input.
    pub fn refusal_hints(&self) -> impl Iterator<Item = String> + '_ {
        self.refusals.iter().map(|r| format!("{}: {}", r.cmd_id, r.hint))
    }
}

fn command_result(cmd_id: &str, at: f64, outcome: Result<Value, String>) -> CommandResult {
    let (ok, error, observed) = match outcome {
        Ok(observed) => (true, None, Some(observed)),
        Err(error) => (false, Some(error), None),
    };
    CommandResult {
        cmd_id: cmd_id.to_string(),
        ok,
        at,
        error,
        observed,
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        let _ = self.release_input();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refusal_hint_needs_one_unambiguous_input_family() {
        use crate::lines::parse;
        use crate::plan::plan;
        let m = Mapping {
            region: [0.0, 0.0, 10.0, 10.0],
            frame: [10, 10],
        };
        let planned = |l: &str| plan(&parse(l).unwrap(), &m).unwrap();
        assert_eq!(refusal_hint(&planned("click 1 1")), Some(POINTER_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned(r#"type "x""#)), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("press a")), Some(KEYBOARD_REFUSAL_HINT));
        assert_eq!(refusal_hint(&planned("wait 10")), None, "sleeps only");
        assert_eq!(refusal_hint(&[]), None, "nothing to post");
        let mixed = [planned("click 1 1"), planned("press a")].concat();
        assert_eq!(refusal_hint(&mixed), None, "both families: no guess");
    }
}
