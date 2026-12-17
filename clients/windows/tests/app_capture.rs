//! The app's session worker with capture and the controls on their own
//! thread (fake backends that the test can hold, as an app that hangs
//! would) against an in-memory brain: the microphone, the voice, Stop and
//! the end of a session never wait for the screen, a failed grab is not a
//! lost brain, and a closed shared app ends its session so the next
//! instance binds.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use freefall_client_core::eyes::Eyes;
use freefall_client_core::fakes::{self, SharedSight};
use freefall_client_core::media::{self, MediaKind};
use freefall_client_core::privacy::{CaptureScope, TargetBinding};
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::{Client, ClientConfig};
use freefall_windows::app::model::{Command, Update};
use freefall_windows::app::settings::Settings;
use freefall_windows::app::worker::{Connect, Mic, Problem, Speaker, Worker};
use serde_json::{Value, json};

const T: Duration = Duration::from_secs(2);
const APP: &str = "FixtureApp";

type Log = Rc<RefCell<Vec<String>>>;

struct FakeSpeaker(Log);
impl Speaker for FakeSpeaker {
    fn play(&mut self, pcm: &[u8]) {
        self.0.borrow_mut().push(format!("play {}", pcm[0]));
    }
    fn pause(&mut self, _on: bool) {}
    fn flush(&mut self) {}
    fn set_device(&mut self, _id: Option<String>) {}
}

struct FakeMic(Log);
impl Mic for FakeMic {
    fn open(&mut self) -> Result<(), String> {
        self.0.borrow_mut().push("mic open".into());
        Ok(())
    }
    fn close(&mut self) {
        self.0.borrow_mut().push("mic close".into());
    }
    fn set_device(&mut self, _id: Option<String>) -> Result<(), String> {
        Ok(())
    }
}

/// One session as the brain and the shared app see it.
struct Session {
    brain: MemTransport,
    sight: SharedSight,
    /// The fake process table: remove the pid and the shared app has ended.
    alive: Rc<RefCell<HashMap<u32, u64>>>,
    target: TargetBinding,
}

impl Session {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "session": "s_1", "ts": 1.0, "data": data});
        self.brain.send_text(env.to_string()).unwrap();
    }
    /// What the client sent so far ("media:N" for binary, "closed" at the end).
    fn kinds(&mut self) -> Vec<String> {
        let mut out = Vec::new();
        while let Some(m) = self.brain.recv(Duration::from_millis(5)).unwrap() {
            match m {
                Incoming::Text(t) => {
                    let v: Value = serde_json::from_str(&t).unwrap();
                    out.push(v["type"].as_str().unwrap().to_string());
                }
                Incoming::Binary(b) => out.push(format!("media:{}", media::decode(&b).unwrap().0 as u8)),
                Incoming::Closed => {
                    out.push("closed".into());
                    break;
                }
            }
        }
        out
    }
}

struct Rig {
    w: Worker<MemTransport>,
    sessions: Receiver<Session>,
    log: Log,
    ups: Rc<RefCell<Vec<Update>>>,
    /// The pid the shared app runs as now (a new instance gets a new one).
    pid: Rc<Cell<u32>>,
}

fn rig(mode: Mode) -> Rig {
    let (tx, sessions) = channel();
    let pid = Rc::new(Cell::new(4242));
    let p = pid.clone();
    let connect: Connect<MemTransport> = Box::new(move |s: &Settings| {
        let (client_end, brain) = mem_pair();
        let target = TargetBinding {
            pid: p.get(),
            start_time: 1,
        };
        let (b, handles) = fakes::backends(Some(target));
        let sight = SharedSight::new(Some(target));
        let eyes = Eyes::spawn(sight.build(), T).map_err(Problem::Brain)?;
        let mut cfg = ClientConfig::new("freefall-windows/0.2");
        cfg.mode = s.mode;
        cfg.live = true;
        cfg.confirm = ConfirmPolicy::Ask;
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: target,
            name: APP.into(),
        };
        let mut session = Session {
            brain,
            sight,
            alive: handles.alive,
            target,
        };
        session.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
        let mut c = Client::with_eyes(cfg, client_end, b.input, b.probe, eyes);
        c.start(T).map_err(Problem::Brain)?;
        session.kinds();
        tx.send(session).unwrap();
        Ok((c, "freefall/0.2".into()))
    });
    let log: Log = Rc::default();
    let ups: Rc<RefCell<Vec<Update>>> = Rc::default();
    let u = ups.clone();
    let settings = Settings {
        mode,
        private: Some(APP.into()),
        ..Settings::default()
    };
    let w = Worker::new(
        settings,
        connect,
        Box::new(FakeSpeaker(log.clone())),
        Box::new(FakeMic(log.clone())),
        Box::new(move |up| u.borrow_mut().push(up)),
    );
    Rig {
        w,
        sessions,
        log,
        ups,
        pid,
    }
}

impl Rig {
    fn connect(&mut self) -> Session {
        self.w.tick(Duration::ZERO);
        assert!(self.w.connected(), "{:?}", self.ups.borrow());
        self.sessions.try_recv().unwrap()
    }
    /// Live on, as the brain confirms it.
    fn live(&mut self, s: &mut Session, fps: f64) {
        self.w.command(Command::Live(true));
        s.say("live.state", json!({"on": true, "fps": fps}));
        self.w.tick(Duration::from_millis(5));
        assert!(self.log().contains(&"mic open".to_string()));
    }
    fn pump_for(&mut self, d: Duration) {
        let end = Instant::now() + d;
        while Instant::now() < end {
            self.w.tick(Duration::from_millis(5));
        }
    }
    /// Run the worker until `f` holds for what the brain received.
    fn pump_until(&mut self, s: &mut Session, f: impl Fn(&[String]) -> bool) -> Vec<String> {
        let deadline = Instant::now() + T;
        let mut got = Vec::new();
        while Instant::now() < deadline {
            self.w.tick(Duration::from_millis(5));
            got.extend(s.kinds());
            if f(&got) {
                return got;
            }
        }
        panic!("not seen: {got:?}");
    }
    fn log(&self) -> Vec<String> {
        self.log.borrow_mut().drain(..).collect()
    }
    fn saw(&self, f: impl Fn(&Update) -> bool) -> bool {
        self.ups.borrow().iter().any(f)
    }
}

fn has(got: &[String], kind: &str) -> bool {
    got.iter().any(|k| k == kind)
}

#[test]
fn a_shared_app_that_hangs_holds_up_no_audio_voice_or_stop() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.close();
    r.live(&mut s, 2.0);
    assert!(
        s.sight.wait_for(T, |st| st.waiting == 1),
        "the grab is stuck in the app"
    );
    s.kinds();
    let start = Instant::now();

    r.w.command(Command::Audio(vec![0; 1920]));
    assert_eq!(s.kinds(), ["media:2"], "the microphone goes on");
    s.brain
        .send_binary(media::encode(MediaKind::VoiceOut, 1.0, 1, &[7; 4]))
        .unwrap();
    r.pump_for(Duration::from_millis(30));
    assert_eq!(r.log(), ["play 7"], "and the agent's voice");
    s.say(
        "confirm.request",
        json!({"confirm_id": "c1", "summary": "press return", "countdown_s": 30}),
    );
    r.pump_for(Duration::from_millis(30));
    r.w.command(Command::Confirm("c1".into(), true));
    assert_eq!(s.kinds(), ["confirm.reply"], "and confirmations");
    r.w.command(Command::Stop);
    r.w.tick(Duration::ZERO);
    assert!(r.saw(|u| *u == Update::Stopped));
    assert!(r.log().contains(&"mic close".to_string()));
    let sent = s.kinds();
    assert!(has(&sent, "computer.input.nack"), "{sent:?}");
    assert_eq!(sent.last().map(String::as_str), Some("closed"), "the session ended");
    assert!(start.elapsed() < Duration::from_millis(500), "{:?}", start.elapsed());

    // The stuck grab comes back after the session: nothing goes anywhere,
    // and the thread lets go of its capture.
    s.sight.open();
    assert!(s.sight.wait_for(T, |st| st.dropped == 2));
    assert_eq!(s.sight.state().grabs.len(), 1);
}

#[test]
fn ending_a_session_never_waits_for_a_stuck_app() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.close();
    r.live(&mut s, 2.0);
    assert!(s.sight.wait_for(T, |st| st.waiting == 1));
    let start = Instant::now();
    r.w.command(Command::Configure(Settings {
        mode: Mode::Guide,
        private: Some(APP.into()),
        ..Settings::default()
    }));
    assert!(!r.w.connected());
    r.w.command(Command::Quit);
    assert!(start.elapsed() < Duration::from_millis(100), "{:?}", start.elapsed());
    s.sight.open();
    assert!(s.sight.wait_for(T, |st| st.dropped == 2));
}

#[test]
fn a_failed_grab_is_not_a_lost_brain() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.state().fail_grabs = 1;
    r.live(&mut s, 2.0);
    let got = r.pump_until(&mut s, |k| has(k, "ax.elements"));
    assert!(r.w.connected());
    assert!(!has(&got, "live.stop"), "{got:?}");
    assert!(!r.saw(|u| matches!(u, Update::Unreachable(_))));
    assert!(!r.log().contains(&"mic close".to_string()), "Live stays on");
}

#[test]
fn live_going_off_drops_the_frame_in_flight() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.close();
    r.live(&mut s, 2.0);
    assert!(s.sight.wait_for(T, |st| st.waiting == 1));
    s.kinds();
    r.w.command(Command::Live(false));
    r.w.tick(Duration::ZERO);
    s.sight.open();
    assert!(s.sight.wait_for(T, |st| st.reads == 1));
    r.pump_for(Duration::from_millis(100));
    assert_eq!(s.kinds(), ["live.stop"], "the frame taken while Live was on never goes");
}

#[test]
fn asking_returns_at_once_and_the_text_follows_its_frame_and_table() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.close();
    let start = Instant::now();
    r.w.command(Command::Ask("open the settings".into()));
    assert!(start.elapsed() < Duration::from_millis(50));
    assert!(s.sight.wait_for(T, |st| st.waiting == 1));
    r.pump_for(Duration::from_millis(100));
    assert!(s.kinds().is_empty(), "the text waits for the frame");
    s.sight.open();
    let got = r.pump_until(&mut s, |k| has(k, "input.text.append") && has(k, "ax.elements"));
    assert_eq!(
        got,
        ["media:1", "media.frame.meta", "ax.elements", "input.text.append"],
        "the frame and its table, then the text"
    );
}

#[test]
fn a_frame_follows_an_action_without_waiting_for_the_next_one() {
    let mut r = rig(Mode::Background);
    let mut s = r.connect();
    // Live at its slowest: the regular frame is five seconds away.
    r.live(&mut s, 0.2);
    r.pump_until(&mut s, |k| has(k, "ax.elements"));
    s.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "background"}]}),
    );
    let start = Instant::now();
    let got = r.pump_until(&mut s, |k| has(k, "media:1") && has(k, "ax.elements"));
    assert!(has(&got, "computer.command.results"), "{got:?}");
    let waited = start.elapsed();
    assert!(
        waited >= Duration::from_millis(150) && waited < Duration::from_secs(1),
        "{waited:?}"
    );
    r.pump_for(Duration::from_millis(400));
    assert!(
        !has(&s.kinds(), "media:1"),
        "it was the regular frame, not an extra one"
    );
}

#[test]
fn a_closed_shared_app_ends_the_session_and_its_next_instance_binds() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    r.live(&mut s, 2.0);
    let gone = Instant::now();
    s.alive.borrow_mut().remove(&s.target.pid);
    while r.w.connected() && gone.elapsed() < T {
        r.w.tick(Duration::from_millis(5));
    }
    assert!(
        gone.elapsed() < Duration::from_millis(1500),
        "noticed in {:?}",
        gone.elapsed()
    );
    assert!(!r.w.connected());
    assert!(r.saw(|u| matches!(u, Update::NoApp(why) if why.contains("closed"))));
    assert!(r.log().contains(&"mic close".to_string()));
    assert!(has(&s.kinds(), "closed"));

    // Opened again: a new process. The retry binds it, with Live off.
    r.pid.set(5151);
    r.w.command(Command::Retry);
    let mut again = r.connect();
    assert_eq!(again.target.pid, 5151);
    r.pump_for(Duration::from_millis(50));
    assert!(
        !has(&again.kinds(), "live.start"),
        "Live stays off until the user turns it on"
    );
}

#[test]
fn a_minimized_shared_app_keeps_its_session() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.sight.state().windows.clear();
    r.live(&mut s, 2.0);
    r.pump_for(Duration::from_millis(1300));
    assert!(r.w.connected());
    assert!(!r.saw(|u| matches!(u, Update::NoApp(_))));
    assert!(r.saw(|u| matches!(u, Update::Note { text, .. } if text.contains("NoTargetWindow"))));
}

#[test]
fn asking_after_the_shared_app_closed_says_so_at_once() {
    let mut r = rig(Mode::DryRun);
    let mut s = r.connect();
    s.alive.borrow_mut().clear();
    r.w.command(Command::Ask("open the settings".into()));
    assert!(!r.w.connected());
    assert!(r.saw(|u| matches!(u, Update::NoApp(_))));
    assert!(r.saw(|u| matches!(u, Update::Note { text, error: true } if text.contains("not sent"))));
    assert_eq!(s.kinds(), ["closed"], "the text never went");
}
