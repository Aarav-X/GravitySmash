//! The session worker: one thread owns the brain session and drives the
//! microphone, the speaker and the screen frames from what the brain says.
//! OS-neutral and tested with an in-memory brain; `win::ui` gives it the
//! real WebSocket, backends, WASAPI microphone and speaker.
//!
//! - Live on: the microphone opens only after the brain says Live is on,
//!   and closes the moment it is off (or the session ends). Only the user
//!   turns it on: a session that ends on its own takes Live with it, and
//!   only a restart the user asked for (`Configure`) carries it over.
//! - The agent's voice goes to the speaker as it arrives. The user starting
//!   to talk pauses it, stopping lets it go on, and the brain's
//!   `interrupted` drops what is queued (barge-in).
//! - Frames go out only while Live is on or a task runs, at most twice a
//!   second; nothing is captured while the app sits idle.

use std::sync::mpsc::{Receiver, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use freefall_client_core::Client;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::{BrainEvent, Mode, Point};
use freefall_client_core::transport::Transport;

use super::model::{Command, Update};
use super::settings::Settings;

pub trait Speaker {
    /// PCM16 24 kHz mono, queued behind what is playing.
    fn play(&mut self, pcm: &[u8]);
    /// Hold or let go of the queue where it is (the user is talking).
    fn pause(&mut self, on: bool);
    /// Drop everything queued (barge-in, Live off, a stop).
    fn flush(&mut self);
    /// Play on this device from now on (a Windows endpoint id; None: the default).
    fn set_device(&mut self, id: Option<String>);
}

pub trait Mic {
    /// Start sending 40 ms chunks to the worker as [`Command::Audio`].
    fn open(&mut self) -> Result<(), String>;
    fn close(&mut self);
    /// Listen on this device from now on; an open microphone moves to it.
    fn set_device(&mut self, id: Option<String>) -> Result<(), String>;
}

/// Why a session could not open.
#[derive(Debug, Clone, PartialEq)]
pub enum Problem {
    /// The brain did not answer (or refused the session).
    Brain(String),
    /// The app chosen for Private mode has no window on screen.
    App(String),
}

/// Anything else that stops a session is the brain's side.
impl From<String> for Problem {
    fn from(e: String) -> Problem {
        Problem::Brain(e)
    }
}

/// A new session for these settings: the client and the brain's name.
pub type Connect<T> = Box<dyn FnMut(&Settings) -> Result<(Client<T>, String), Problem>>;

/// Where the pointer is and which app instance is in front, for Drive's
/// `client.state` (only the shared app's name ever goes to the brain).
pub type StateProbe = Box<dyn FnMut() -> (Point, Option<TargetBinding>)>;

const RETRY: Duration = Duration::from_secs(3);
/// How often Drive reports the pointer, held keys and the front app.
const STATE_EVERY: Duration = Duration::from_millis(500);
const TASK_FRAME: Duration = Duration::from_secs(1);
/// The microphone giving out this often within the window ends Live: the
/// device keeps failing, and opening it again would only cut the user off.
/// One that delivers nothing takes up to 5 s to notice each time
/// (`sound::STALL`), so the window is much longer than that.
const MIC_LOSSES: usize = 3;
const MIC_LOSS_WINDOW: Duration = Duration::from_secs(30);
/// `Client::log` lines that say why nothing is seen. They repeat with every
/// frame until `capture ok`.
const CAPTURE_TROUBLE: [&str; 3] = ["no frame", "capture stopped", "capture failed"];
/// How often the worker checks that the shared app still runs.
const ALIVE_EVERY: Duration = Duration::from_secs(1);

pub struct Worker<T: Transport> {
    connect: Connect<T>,
    client: Option<Client<T>>,
    settings: Settings,
    /// The user wants Live; it is on once the brain says so.
    live_wanted: bool,
    live_on: bool,
    /// `live.stop`s sent that the brain has not answered with an off yet.
    stops: u32,
    fps: f64,
    /// The brain's tasks that run now, by id; frames follow them.
    tasks: Vec<String>,
    task_active: bool,
    retry_at: Option<Instant>,
    speaker: Box<dyn Speaker>,
    mic: Box<dyn Mic>,
    out: Box<dyn FnMut(Update)>,
    confirms: Vec<String>,
    /// A capture line was shown and its trouble has not ended yet.
    capture_trouble: bool,
    /// When the open microphone gave out lately.
    mic_losses: Vec<Instant>,
    state: Option<StateProbe>,
    last_state: Option<Instant>,
    quit: bool,
}

impl<T: Transport> Worker<T> {
    pub fn new(
        settings: Settings,
        connect: Connect<T>,
        mut speaker: Box<dyn Speaker>,
        mut mic: Box<dyn Mic>,
        out: Box<dyn FnMut(Update)>,
    ) -> Self {
        speaker.set_device(settings.speaker.as_ref().map(|(id, _)| id.clone()));
        let _ = mic.set_device(settings.mic.as_ref().map(|(id, _)| id.clone()));
        Worker {
            connect,
            client: None,
            settings,
            live_wanted: false,
            live_on: false,
            stops: 0,
            fps: 1.0,
            tasks: Vec::new(),
            task_active: false,
            retry_at: None,
            speaker,
            mic,
            out,
            confirms: Vec::new(),
            capture_trouble: false,
            mic_losses: Vec::new(),
            state: None,
            last_state: None,
            quit: false,
        }
    }

    /// Drive reports the pointer and the front app with this probe.
    pub fn with_state(mut self, probe: StateProbe) -> Self {
        self.state = Some(probe);
        self
    }

    pub fn connected(&self) -> bool {
        self.client.is_some()
    }

    /// Run until [`Command::Quit`] or the UI goes away.
    pub fn run(mut self, rx: Receiver<Command>) {
        loop {
            loop {
                match rx.try_recv() {
                    Ok(c) => self.command(c),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => return self.command(Command::Quit),
                }
                if self.quit {
                    return;
                }
            }
            if self.client.is_some() {
                // Short reads: microphone chunks wait at most this long.
                self.tick(Duration::from_millis(10));
                continue;
            }
            let wait = self
                .retry_at
                .map_or(Duration::ZERO, |t| t.saturating_duration_since(Instant::now()));
            match rx.recv_timeout(wait.max(Duration::from_millis(1))) {
                Ok(c) => self.command(c),
                Err(RecvTimeoutError::Timeout) => self.tick(Duration::ZERO),
                Err(RecvTimeoutError::Disconnected) => return self.command(Command::Quit),
            }
            if self.quit {
                return;
            }
        }
    }

    pub fn command(&mut self, c: Command) {
        if matches!(c, Command::Ask(_) | Command::Live(true)) {
            // The user acts on what the window says: trouble that lasts is news again.
            self.capture_trouble = false;
        }
        match c {
            Command::Configure(s) => {
                let new_session = s.mode != self.settings.mode
                    || s.private != self.settings.private
                    || s.brain != self.settings.brain;
                let speak = s.speak != self.settings.speak;
                if s.mic != self.settings.mic
                    && let Err(e) = self.mic.set_device(s.mic.as_ref().map(|(id, _)| id.clone()))
                {
                    let why = format!("That microphone did not open: {e}");
                    if self.live_on && self.live_wanted {
                        // The switch closed the open one and neither it nor
                        // the Windows default started: nothing listens now.
                        self.live_off(Some(format!("{why}. Live is off.")));
                    } else {
                        self.note(&why, true);
                    }
                }
                if s.speaker != self.settings.speaker {
                    self.speaker.set_device(s.speaker.as_ref().map(|(id, _)| id.clone()));
                }
                self.settings = s;
                if new_session {
                    // The user asked for this restart: Live carries over.
                    let live = self.live_wanted;
                    self.end_session();
                    self.live_wanted = live;
                    self.retry_at = None;
                } else if speak && self.live_on {
                    // `speak` is chosen at live.start: start Live again with it.
                    let speak = self.settings.speak;
                    self.stops += 1;
                    self.with_client(|c| c.live_stop().and_then(|_| c.live_start(speak)));
                }
            }
            Command::Ask(text) => {
                if self.client.is_none() {
                    return self.note("Not connected to the brain yet.", true);
                }
                if self.client.as_mut().is_some_and(|c| c.target_gone(Duration::ZERO)) {
                    self.app_gone();
                    return self.note("The shared app was closed, so that was not sent.", true);
                }
                // The frame first: the brain plans from what the screen shows now.
                self.with_client(|c| c.ask(&text));
            }
            Command::Live(on) => {
                if on && self.client.is_none() {
                    // Kept for the next session, the wish would open the
                    // microphone whenever the brain comes back.
                    self.note("Not connected to the brain yet.", true);
                    return (self.out)(Update::LiveOff);
                }
                self.live_wanted = on;
                if on {
                    self.mic_losses.clear();
                    let speak = self.settings.speak;
                    self.with_client(|c| c.live_start(speak));
                } else {
                    self.mic.close();
                    self.hush();
                    if self.live_on {
                        self.stops += 1;
                        self.with_client(|c| c.live_stop());
                    }
                }
            }
            Command::Audio(pcm) => {
                if self.live_on {
                    self.with_client(|c| c.send_audio(&pcm));
                }
            }
            Command::MicLost(why) => self.mic_lost(why),
            Command::Confirm(id, approved) => {
                self.with_client(|c| c.answer_confirm(&id, approved));
                self.confirms.retain(|c| *c != id);
                (self.out)(Update::ConfirmGone(id));
            }
            Command::Stop => {
                self.speaker.flush();
                if self.client.is_none() {
                    // No session to stop, but a Live wish would start the next one.
                    self.live_wanted = false;
                    self.mic.close();
                    return (self.out)(Update::Stopped);
                }
                self.with_client(|c| c.user_stop());
            }
            Command::Retry => {
                if self.client.is_none() {
                    self.retry_at = None;
                }
            }
            Command::Quit => {
                self.end_session();
                self.quit = true;
            }
        }
    }

    /// One pass: connect when due, read the brain, play, ask, capture.
    pub fn tick(&mut self, wait: Duration) {
        if self.client.is_none() {
            if self.retry_at.is_none_or(|t| Instant::now() >= t) {
                self.open_session();
            }
            return;
        }
        let read = {
            let c = self.client.as_mut().unwrap();
            c.poll_user().and_then(|_| c.pump(wait))
        };
        match read {
            Ok(Some(event)) => self.event(event),
            Ok(None) => {}
            Err(e) => return self.lost(e),
        }
        let Some(c) = self.client.as_mut() else { return };
        for pcm in c.take_voice() {
            self.speaker.play(&pcm);
        }
        let held: Vec<_> = c.confirms.clone();
        let stopped = c.stopped();
        let log = std::mem::take(&mut c.log);
        // Settled without the app (a spoken answer, the countdown): gone here too.
        let gone: Vec<String> = self
            .confirms
            .iter()
            .filter(|id| !held.iter().any(|r| r.confirm_id == **id))
            .cloned()
            .collect();
        for id in gone {
            self.confirms.retain(|c| *c != id);
            (self.out)(Update::ConfirmGone(id));
        }
        for r in held {
            if !self.confirms.contains(&r.confirm_id) {
                self.confirms.push(r.confirm_id.clone());
                (self.out)(Update::Confirm(r));
            }
        }
        for line in log {
            // Capture refusals say why nothing is seen (the shared app has no
            // window), once while it lasts: the line comes with every frame.
            if line.starts_with("capture ok") {
                self.capture_trouble = false;
            } else if CAPTURE_TROUBLE.iter().any(|p| line.starts_with(p))
                && !std::mem::replace(&mut self.capture_trouble, true)
            {
                let what = if self.settings.private.is_some() {
                    "the shared app"
                } else {
                    "the screen"
                };
                self.note(&format!("Freefall cannot see {what} ({line})."), true);
            }
        }
        if stopped {
            return self.stopped();
        }
        if self.settings.mode == Mode::Drive
            && self.last_state.is_none_or(|t| t.elapsed() >= STATE_EVERY)
            && let Some(probe) = self.state.as_mut()
        {
            self.last_state = Some(Instant::now());
            let (pointer, front) = probe();
            self.with_client(|c| {
                let held = c.held();
                c.send_state(held, pointer, front)
            });
        }
        // The shared app was closed: this session can never see it again.
        if self.client.as_mut().is_some_and(|c| c.target_gone(ALIVE_EVERY)) {
            return self.app_gone();
        }
        // Frames are captured on the eyes thread; this only paces them and
        // sends what came back. Live turned off counts at once.
        let every = if self.live_on && self.live_wanted {
            Some(Duration::from_secs_f64(1.0 / self.fps.clamp(0.2, 2.0)))
        } else if self.task_active {
            Some(TASK_FRAME)
        } else {
            None
        };
        self.with_client(|c| c.see(every));
    }

    fn event(&mut self, e: BrainEvent) {
        match &e {
            BrainEvent::LiveState(l) => {
                self.live_on = l.on;
                self.fps = l.fps.unwrap_or(1.0);
                if l.on {
                    // The window hears "on" only with the microphone open.
                    if !self.live_wanted {
                        // Turned off while it was starting.
                        return self.live_off(None);
                    }
                    if let Err(err) = self.mic.open() {
                        return self.live_off(Some(format!("The microphone did not open: {err}")));
                    }
                } else {
                    self.mic.close();
                    self.hush();
                    // An off nobody here asked for (the brain's frame guard,
                    // for one) ends the wish too: only the user turns Live on.
                    let asked = self.stops > 0;
                    self.stops = self.stops.saturating_sub(1);
                    if !asked || l.error.is_some() {
                        self.live_wanted = false;
                    }
                }
            }
            BrainEvent::LiveActivity(a) => {
                if a.interrupted {
                    self.speaker.flush();
                }
                if a.who == "user" {
                    self.speaker.pause(a.active);
                }
            }
            BrainEvent::TaskUpdated(t) => {
                // Each task reports on its own: one that ends says nothing
                // about another still running, and a queued one waits.
                let id = t.task_id.to_string();
                self.tasks.retain(|k| *k != id);
                if t.state == "active" {
                    self.tasks.push(id);
                }
                self.task_active = !self.tasks.is_empty();
            }
            BrainEvent::Commands(_) | BrainEvent::AxQuery(_) | BrainEvent::SessionCreated(_) => return,
            _ => {}
        }
        (self.out)(Update::Event(e));
    }

    fn open_session(&mut self) {
        (self.out)(Update::Connecting { live: self.live_wanted });
        let session = (self.connect)(&self.settings);
        if session.is_err() {
            // A restart carries Live into the session it opens, not past it.
            self.live_wanted = false;
        }
        match session {
            Ok((c, brain)) => {
                self.client = Some(c);
                self.retry_at = None;
                (self.out)(Update::Connected { brain });
                if self.live_wanted {
                    let speak = self.settings.speak;
                    self.with_client(|c| c.live_start(speak));
                }
            }
            Err(Problem::Brain(e)) => {
                self.retry_at = Some(Instant::now() + RETRY);
                (self.out)(Update::Unreachable(e));
            }
            Err(Problem::App(e)) => {
                // Tried again every few seconds: it connects once the app is open.
                self.retry_at = Some(Instant::now() + RETRY);
                (self.out)(Update::NoApp(e));
            }
        }
    }

    fn end_session(&mut self) {
        self.mic.close();
        self.hush();
        // Best effort: the brain may already be gone.
        if std::mem::take(&mut self.live_on)
            && let Some(c) = self.client.as_mut()
        {
            let _ = c.live_stop();
        }
        // Live stays off until the user turns it on; only `Configure` keeps it.
        self.live_wanted = false;
        self.stops = 0;
        self.tasks.clear();
        self.task_active = false;
        self.confirms.clear();
        self.capture_trouble = false;
        // Dropping the client lets go of held input and takes the hooks off.
        self.client = None;
    }

    /// The shared app was closed: end the session as when it is not open
    /// (`Problem::App`), so the retry binds to the next instance. Live is
    /// off until the user turns it on again.
    fn app_gone(&mut self) {
        self.live_wanted = false;
        self.end_session();
        self.retry_at = Some(Instant::now() + RETRY);
        let name = self.settings.private.clone().unwrap_or_default();
        (self.out)(Update::NoApp(format!("{name} was closed")));
    }

    fn lost(&mut self, e: String) {
        self.end_session();
        self.retry_at = Some(Instant::now() + RETRY);
        (self.out)(Update::Unreachable(e));
    }

    /// Esc twice or Stop: this session is over; Live stays off until asked.
    fn stopped(&mut self) {
        self.end_session();
        self.retry_at = None;
        (self.out)(Update::Stopped);
    }

    fn with_client(&mut self, f: impl FnOnce(&mut Client<T>) -> Result<(), String>) {
        let Some(c) = self.client.as_mut() else { return };
        if let Err(e) = f(c) {
            self.lost(e);
        }
    }

    /// The open microphone gave out (unplugged, for one): open it once
    /// more, which takes the Windows default when the chosen one is gone.
    fn mic_lost(&mut self, why: String) {
        if !(self.live_on && self.live_wanted) {
            // Closed on purpose, or Live is ending anyway.
            return;
        }
        self.mic.close();
        let now = Instant::now();
        self.mic_losses.retain(|t| now.duration_since(*t) < MIC_LOSS_WINDOW);
        self.mic_losses.push(now);
        if self.mic_losses.len() >= MIC_LOSSES {
            return self.live_off(Some(format!(
                "The microphone keeps disconnecting ({why}). Live is off."
            )));
        }
        match self.mic.open() {
            // `open` does not say which device it took: the same one back
            // (after sleep, for one) or the Windows default.
            Ok(()) => self.note(
                "The microphone dropped out. Freefall is listening again, on the Windows default if yours is gone.",
                false,
            ),
            Err(e) => self.live_off(Some(format!(
                "The microphone was disconnected and no other one opened ({e}). Live is off."
            ))),
        }
    }

    /// Live ends on this side (the microphone failed, or it came on after
    /// the user turned it off): the brain stops it and the window shows it off.
    fn live_off(&mut self, why: Option<String>) {
        self.live_wanted = false;
        self.mic.close();
        self.hush();
        if let Some(why) = why {
            self.note(&why, true);
        }
        (self.out)(Update::LiveOff);
        if std::mem::take(&mut self.live_on) {
            self.stops += 1;
            self.with_client(|c| c.live_stop());
        }
    }

    /// Live is over: nothing queued, and no pause from the user's talking
    /// left in force (no "stopped talking" comes after Live ends), so the
    /// next Live's first words play.
    fn hush(&mut self) {
        self.speaker.flush();
        self.speaker.pause(false);
    }

    fn note(&mut self, text: &str, error: bool) {
        (self.out)(Update::Note {
            text: text.to_string(),
            error,
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::rc::Rc;
    use std::sync::mpsc::{Sender, channel};

    use freefall_client_core::ClientConfig;
    use freefall_client_core::fakes;
    use freefall_client_core::media::{self, MediaKind};
    use freefall_client_core::safety::ConfirmPolicy;
    use freefall_client_core::transport::{Incoming, MemTransport, mem_pair};
    use serde_json::{Value, json};

    type Log = Rc<RefCell<Vec<String>>>;

    struct FakeSpeaker(Log);
    impl Speaker for FakeSpeaker {
        fn play(&mut self, pcm: &[u8]) {
            self.0.borrow_mut().push(format!("play {}", pcm[0]));
        }
        fn pause(&mut self, on: bool) {
            self.0.borrow_mut().push(format!("pause {on}"));
        }
        fn flush(&mut self) {
            self.0.borrow_mut().push("flush".into());
        }
        fn set_device(&mut self, id: Option<String>) {
            if let Some(id) = id {
                self.0.borrow_mut().push(format!("speaker {id}"));
            }
        }
    }

    struct FakeMic(Log, bool);
    impl Mic for FakeMic {
        fn open(&mut self) -> Result<(), String> {
            self.0.borrow_mut().push("mic open".into());
            if self.1 { Err("no microphone".into()) } else { Ok(()) }
        }
        fn close(&mut self) {
            self.0.borrow_mut().push("mic close".into());
        }
        fn set_device(&mut self, id: Option<String>) -> Result<(), String> {
            if let Some(id) = id {
                self.0.borrow_mut().push(format!("mic {id}"));
            }
            Ok(())
        }
    }

    struct Brain(MemTransport);
    impl Brain {
        fn say(&mut self, kind: &str, data: Value) {
            let env = json!({"type": kind, "session": "s_1", "ts": 1.0, "data": data});
            self.0.send_text(env.to_string()).unwrap();
        }
        fn voice(&mut self, n: u8) {
            self.0
                .send_binary(media::encode(MediaKind::VoiceOut, 1.0, n as u32, &[n; 4]))
                .unwrap();
        }
        /// Every event the client sent so far, by type ("media:N" for binary).
        fn drain(&mut self) -> Vec<(String, Value)> {
            let mut out = Vec::new();
            while let Some(m) = self.0.recv(Duration::from_millis(5)).unwrap() {
                match m {
                    Incoming::Text(t) => {
                        let v: Value = serde_json::from_str(&t).unwrap();
                        out.push((v["type"].as_str().unwrap().to_string(), v["data"].clone()));
                    }
                    Incoming::Binary(b) => {
                        let kind = media::decode(&b).unwrap().0 as u8;
                        out.push((format!("media:{kind}"), Value::Null));
                    }
                    Incoming::Closed => break,
                }
            }
            out
        }
        fn kinds(&mut self) -> Vec<String> {
            self.drain().into_iter().map(|(k, _)| k).collect()
        }
    }

    struct Rig {
        w: Worker<MemTransport>,
        brains: Receiver<Brain>,
        log: Log,
        updates: Rc<RefCell<Vec<Update>>>,
        fail: Rc<RefCell<bool>>,
    }

    fn rig(mic_fails: bool) -> Rig {
        let log: Log = Rc::default();
        let updates: Rc<RefCell<Vec<Update>>> = Rc::default();
        let fail = Rc::new(RefCell::new(false));
        let (tx, brains): (Sender<Brain>, Receiver<Brain>) = channel();
        let f = fail.clone();
        let connect: Connect<MemTransport> = Box::new(move |s: &Settings| {
            if *f.borrow() {
                return Err(Problem::Brain("cannot reach the brain: refused".into()));
            }
            let (client_end, brain_end) = mem_pair();
            let mut brain = Brain(brain_end);
            brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
            let mut cfg = ClientConfig::new("freefall-windows/0.2");
            cfg.mode = s.mode;
            cfg.drive_consent = s.drive_consent;
            cfg.live = true;
            cfg.confirm = ConfirmPolicy::Ask;
            let mut c = Client::new(cfg, client_end, fakes::backends(None).0);
            c.start(Duration::from_secs(1)).map_err(Problem::Brain)?;
            brain.drain();
            tx.send(brain).unwrap();
            Ok((c, "freefall/0.2".into()))
        });
        let u = updates.clone();
        let w = Worker::new(
            Settings::default(),
            connect,
            Box::new(FakeSpeaker(log.clone())),
            Box::new(FakeMic(log.clone(), mic_fails)),
            Box::new(move |up| u.borrow_mut().push(up)),
        );
        Rig {
            w,
            brains,
            log,
            updates,
            fail,
        }
    }

    impl Rig {
        fn connect(&mut self) -> Brain {
            self.w.tick(Duration::ZERO);
            assert!(self.w.connected());
            self.brains.try_recv().unwrap()
        }
        fn pump(&mut self, n: usize) {
            for _ in 0..n {
                self.w.tick(Duration::from_millis(5));
            }
        }
        fn log(&self) -> Vec<String> {
            self.log.borrow_mut().drain(..).collect()
        }
    }

    #[test]
    fn live_opens_the_mic_plays_pauses_and_drops_on_barge_in() {
        let mut r = rig(false);
        let mut brain = r.connect();
        r.w.command(Command::Audio(vec![0; 1920]));
        assert!(brain.kinds().is_empty(), "no audio before Live is on");

        r.w.command(Command::Live(true));
        assert_eq!(brain.drain(), [("live.start".to_string(), json!({"speak": true}))]);
        assert!(r.log().is_empty(), "the mic waits for the brain");
        brain.say(
            "live.state",
            json!({"on": true, "provider": "local", "fps": 2, "audio_rate": 24000}),
        );
        r.pump(1);
        assert_eq!(r.log(), ["mic open"]);
        r.w.command(Command::Audio(vec![0; 1920]));
        let sent = brain.kinds();
        assert!(sent.contains(&"media:2".to_string()), "{sent:?}");
        assert!(sent.contains(&"media:1".to_string()), "Live sends frames: {sent:?}");

        brain.voice(1);
        brain.voice(2);
        r.pump(2);
        brain.say("live.activity", json!({"who": "user", "active": true}));
        brain.voice(3);
        brain.say(
            "live.activity",
            json!({"who": "agent", "active": false, "interrupted": true}),
        );
        brain.say("live.activity", json!({"who": "user", "active": false}));
        r.pump(4);
        assert_eq!(
            r.log(),
            ["play 1", "play 2", "pause true", "play 3", "flush", "pause false"],
            "talking pauses the voice; barge-in drops it"
        );

        r.w.command(Command::Live(false));
        assert_eq!(r.log(), ["mic close", "flush", "pause false"]);
        assert_eq!(brain.kinds(), ["live.stop"]);
        brain.say("live.state", json!({"on": false}));
        r.pump(1);
        let ups = r.updates.borrow();
        assert!(
            ups.iter()
                .any(|u| matches!(u, Update::Event(BrainEvent::LiveState(l)) if !l.on))
        );
    }

    #[test]
    fn a_mic_that_does_not_open_turns_live_off_and_says_so() {
        let mut r = rig(true);
        let mut brain = r.connect();
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        let sent = brain.kinds();
        assert!(sent.ends_with(&["live.stop".to_string()]), "{sent:?}");
        let ups = r.updates.borrow();
        assert!(
            ups.iter()
                .any(|u| matches!(u, Update::Note { text, error: true } if text.contains("no microphone")))
        );
    }

    #[test]
    fn asking_sends_the_screen_first_and_frames_follow_the_task_only() {
        let mut r = rig(false);
        let mut brain = r.connect();
        r.pump(3);
        assert!(brain.kinds().is_empty(), "idle: nothing captured");
        r.w.command(Command::Ask("type Ada".into()));
        let sent = brain.drain();
        let kinds: Vec<&str> = sent.iter().map(|(k, _)| k.as_str()).collect();
        assert_eq!(kinds, ["media:1", "media.frame.meta", "input.text.append"]);
        assert_eq!(sent[2].1, json!({"text": "type Ada"}));
        brain.say(
            "task.updated",
            json!({"task_id": 1, "state": "done", "title": "type Ada"}),
        );
        r.pump(2);
        assert!(brain.kinds().is_empty(), "done: no more frames");
    }

    #[test]
    fn confirmations_wait_for_the_user_and_stop_starts_over() {
        let mut r = rig(false);
        let mut brain = r.connect();
        brain.say(
            "confirm.request",
            json!({"confirm_id": "c1", "summary": "press return (send)", "countdown_s": 30}),
        );
        r.pump(1);
        assert!(brain.kinds().is_empty(), "held for the user");
        assert!(
            r.updates
                .borrow()
                .iter()
                .any(|u| matches!(u, Update::Confirm(c) if c.confirm_id == "c1"))
        );
        brain.say(
            "confirm.request",
            json!({"confirm_id": "c9", "cmd_id": "0009", "summary": "press return", "countdown_s": 30}),
        );
        r.pump(1);
        brain.say(
            "computer.safety.finished",
            json!({"cmd_id": "0009", "outcome": "confirm"}),
        );
        r.pump(1);
        assert!(
            r.updates.borrow().contains(&Update::ConfirmGone("c9".into())),
            "answered by voice: the card goes"
        );
        r.w.command(Command::Confirm("c1".into(), true));
        assert_eq!(
            brain.drain(),
            [(
                "confirm.reply".to_string(),
                json!({"confirm_id": "c1", "approved": true})
            )]
        );

        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        brain.drain();
        r.log();
        r.w.command(Command::Stop);
        r.pump(1);
        let sent = brain.kinds();
        assert!(sent.contains(&"computer.input.nack".to_string()), "{sent:?}");
        assert!(r.updates.borrow().contains(&Update::Stopped));
        let log = r.log();
        assert!(log.contains(&"mic close".to_string()), "{log:?}");
        assert!(!r.w.connected());
        let mut fresh = r.connect();
        assert!(fresh.kinds().is_empty(), "the new session leaves Live off");
    }

    #[test]
    fn a_lost_brain_is_retried_and_live_stays_off() {
        let mut r = rig(false);
        let mut brain = r.connect();
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        r.log();
        drop(brain);
        r.pump(1);
        assert!(!r.w.connected());
        assert!(matches!(r.updates.borrow().last(), Some(Update::Unreachable(_))));
        assert_eq!(r.log()[0], "mic close");
        *r.fail.borrow_mut() = true;
        r.w.retry_at = None;
        r.w.tick(Duration::ZERO);
        assert!(!r.w.connected());
        *r.fail.borrow_mut() = false;
        r.w.retry_at = None;
        let mut again = r.connect();
        assert!(again.kinds().is_empty(), "Live waits for the user to turn it on");
    }

    #[test]
    fn drive_reports_the_pointer_and_the_front_app() {
        let mut r = rig(false);
        let probe: StateProbe = Box::new(|| (Point { x: 10.0, y: 20.0 }, None));
        r.w = std::mem::replace(
            &mut r.w,
            Worker::new(
                Settings::default(),
                Box::new(|_| Err(Problem::Brain("unused".into()))),
                Box::new(FakeSpeaker(Rc::default())),
                Box::new(FakeMic(Rc::default(), false)),
                Box::new(|_| {}),
            ),
        )
        .with_state(probe);
        let mut brain = r.connect();
        r.pump(2);
        assert!(brain.kinds().is_empty(), "no state outside Drive");
        let s = Settings {
            mode: Mode::Drive,
            private: Some("notepad".into()),
            drive_consent: true,
            ..Settings::default()
        };
        r.w.command(Command::Configure(s));
        let mut brain = r.connect();
        r.pump(1);
        let sent = brain.drain();
        let state = sent.iter().find(|(k, _)| k == "client.state").expect("a state report");
        assert_eq!(state.1["pointer"], json!({"x": 10.0, "y": 20.0}));
        assert_eq!(state.1["frontmost_app"], Value::Null, "another app in front: no name");
        assert_eq!(state.1["drive_consent"], json!(true));
        r.pump(2);
        assert!(
            !brain.kinds().contains(&"client.state".to_string()),
            "twice a second, not every tick"
        );
    }

    #[test]
    fn a_new_mode_is_a_new_session_and_voice_restarts_live() {
        let mut r = rig(false);
        let mut brain = r.connect();
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        brain.drain();
        let mut s = Settings {
            speak: false,
            ..Settings::default()
        };
        r.w.command(Command::Configure(s.clone()));
        let sent = brain.drain();
        assert_eq!(sent[0].0, "live.stop");
        assert_eq!(sent[1], ("live.start".to_string(), json!({"speak": false})));
        r.log();
        s.mic = Some(("{c920}".into(), "Microphone (C920)".into()));
        s.speaker = Some(("{phones}".into(), "Headphones".into()));
        r.w.command(Command::Configure(s.clone()));
        assert_eq!(r.log(), ["mic {c920}", "speaker {phones}"], "devices change in place");
        assert!(
            r.w.connected() && brain.kinds().is_empty(),
            "no new session for a device"
        );
        s.mode = freefall_client_core::protocol::Mode::Guide;
        r.w.command(Command::Configure(s));
        assert!(!r.w.connected(), "a new mode needs a new session");
        r.connect();
    }

    #[test]
    fn a_microphone_that_never_delivers_is_given_up_too() {
        // Each stall is noticed after up to twice STALL, so all of them have
        // to fit in the window that counts them.
        assert!(MIC_LOSS_WINDOW > super::super::sound::STALL * 2 * MIC_LOSSES as u32);
    }

    #[test]
    fn a_capture_line_shows_once_until_capture_ok() {
        let mut r = rig(false);
        let _brain = r.connect();
        let say = |r: &mut Rig, line: &str| {
            r.w.client.as_mut().unwrap().log.push(line.into());
            r.pump(1);
        };
        say(&mut r, "no frame: NoTargetWindow");
        say(&mut r, "no frame: NoTargetWindow");
        say(&mut r, "capture failed: timeout");
        say(&mut r, "capture ok");
        say(&mut r, "capture stopped: guard");
        let notes: Vec<String> = r
            .updates
            .borrow()
            .iter()
            .filter_map(|u| match u {
                Update::Note { text, .. } => Some(text.clone()),
                _ => None,
            })
            .collect();
        assert_eq!(
            notes,
            [
                "Freefall cannot see the screen (no frame: NoTargetWindow).",
                "Freefall cannot see the screen (capture stopped: guard).",
            ]
        );
    }

    #[test]
    fn a_new_live_starts_with_the_voice_unpaused() {
        let mut r = rig(false);
        let mut brain = r.connect();
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        // Live off while the user talks: no "stopped talking" follows.
        brain.say("live.activity", json!({"who": "user", "active": true}));
        r.pump(1);
        r.w.command(Command::Live(false));
        brain.say("live.state", json!({"on": false}));
        r.pump(2);
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        brain.voice(7);
        r.pump(3);
        let log = r.log();
        let last_pause = log.iter().rev().find(|l| l.starts_with("pause"));
        assert_eq!(last_pause.map(String::as_str), Some("pause false"), "{log:?}");
        assert!(log.ends_with(&["play 7".to_string()]), "{log:?}");
    }

    /// As `sound::Microphone`: switching closes the open one, and here
    /// neither the new one nor the Windows default starts.
    struct SwitchFails(Log);
    impl Mic for SwitchFails {
        fn open(&mut self) -> Result<(), String> {
            self.0.borrow_mut().push("mic open".into());
            Ok(())
        }
        fn close(&mut self) {
            self.0.borrow_mut().push("mic close".into());
        }
        fn set_device(&mut self, _: Option<String>) -> Result<(), String> {
            self.0.borrow_mut().push("mic close".into());
            Err("the microphone did not start".into())
        }
    }

    #[test]
    fn a_microphone_switch_that_fails_turns_live_off() {
        let mut r = rig(false);
        r.w.mic = Box::new(SwitchFails(r.log.clone()));
        let mut brain = r.connect();
        r.w.command(Command::Live(true));
        brain.say("live.state", json!({"on": true, "fps": 1}));
        r.pump(1);
        brain.drain();
        let picked = Settings {
            mic: Some(("usb-mic".into(), "USB mic".into())),
            ..Settings::default()
        };
        r.w.command(Command::Configure(picked));
        assert!(!r.w.live_on && !r.w.live_wanted);
        assert_eq!(brain.kinds(), ["live.stop"]);
        let ups = r.updates.borrow();
        assert!(ups.contains(&Update::LiveOff), "the window shows it off");
        assert!(ups.iter().any(|u| matches!(u, Update::Note { text, error: true }
            if text.contains("did not start") && text.contains("Live is off"))));
    }
}
