//! The app's session worker and the window's model together, against an
//! in-memory brain: what the window shows matches what runs, above all
//! whether the microphone can be on.

use std::cell::{Cell, RefCell};
use std::collections::VecDeque;
use std::rc::Rc;
use std::sync::mpsc::{Receiver, channel};
use std::time::Duration;

use freefall_client_core::fakes;
use freefall_client_core::privacy::{CaptureScope, TargetBinding};
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::{Client, ClientConfig};
use freefall_windows::app::model::{Command, Live, Model, Update};
use freefall_windows::app::settings::Settings;
use freefall_windows::app::worker::{Connect, Mic, Problem, Speaker, Worker};
use serde_json::{Value, json};

type Log = Rc<RefCell<Vec<String>>>;

struct NoSpeaker;
impl Speaker for NoSpeaker {
    fn play(&mut self, _: &[u8]) {}
    fn pause(&mut self, _: bool) {}
    fn flush(&mut self) {}
    fn set_device(&mut self, _: Option<String>) {}
}

/// Each `open` takes the next answer; Ok once they run out.
struct FakeMic {
    log: Log,
    answers: Rc<RefCell<VecDeque<Result<(), String>>>>,
}
impl Mic for FakeMic {
    fn open(&mut self) -> Result<(), String> {
        self.log.borrow_mut().push("open".into());
        self.answers.borrow_mut().pop_front().unwrap_or(Ok(()))
    }
    fn close(&mut self) {
        self.log.borrow_mut().push("close".into());
    }
    fn set_device(&mut self, _: Option<String>) -> Result<(), String> {
        Ok(())
    }
}

struct Brain(MemTransport);
impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }
    /// The types of what the client sent so far (frames as media.frame.meta).
    fn sent(&mut self) -> Vec<String> {
        let mut out = Vec::new();
        while let Ok(Some(m)) = self.0.recv(Duration::from_millis(5)) {
            match m {
                Incoming::Text(t) => {
                    let v: Value = serde_json::from_str(&t).unwrap();
                    out.push(v["type"].as_str().unwrap().to_string());
                }
                Incoming::Binary(_) => {}
                Incoming::Closed => break,
            }
        }
        out
    }
    fn frames(&mut self) -> usize {
        self.sent().iter().filter(|k| *k == "media.frame.meta").count()
    }
}

/// The worker, and the window's model fed from it as the UI thread does.
struct App {
    worker: Worker<MemTransport>,
    brains: Receiver<Brain>,
    mic: Log,
    mic_answers: Rc<RefCell<VecDeque<Result<(), String>>>>,
    inbox: Rc<RefCell<Vec<Update>>>,
    seen: Vec<Update>,
    down: Rc<Cell<bool>>,
    model: Model,
}

impl App {
    fn new(settings: Settings) -> App {
        let (tx, brains) = channel();
        let down = Rc::new(Cell::new(false));
        let d = down.clone();
        let connect: Connect<MemTransport> = Box::new(move |s: &Settings| {
            if d.get() {
                return Err(Problem::Brain("cannot reach the brain: refused".into()));
            }
            let (client_end, brain_end) = mem_pair();
            let mut brain = Brain(brain_end);
            brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
            let mut cfg = ClientConfig::new("freefall-windows/0.2");
            cfg.mode = s.mode;
            cfg.live = true;
            cfg.confirm = ConfirmPolicy::Ask;
            let (backends, fake) = fakes::backends(None);
            if let Some(app) = &s.private {
                // The app runs but has no window on the fake screen, as when
                // it is minimized: no frame, and the session stays.
                let binding = TargetBinding { pid: 7, start_time: 1 };
                fake.alive.borrow_mut().insert(binding.pid, binding.start_time);
                cfg.scope = CaptureScope::Private {
                    display: 1,
                    binding,
                    name: app.clone(),
                };
            }
            let mut c = Client::new(cfg, client_end, backends);
            c.start(Duration::from_secs(1)).map_err(Problem::Brain)?;
            brain.sent();
            tx.send(brain).unwrap();
            Ok((c, "freefall/0.2".into()))
        });
        let mic: Log = Rc::default();
        let mic_answers: Rc<RefCell<VecDeque<Result<(), String>>>> = Rc::default();
        let inbox: Rc<RefCell<Vec<Update>>> = Rc::default();
        let i = inbox.clone();
        let worker = Worker::new(
            settings.clone(),
            connect,
            Box::new(NoSpeaker),
            Box::new(FakeMic {
                log: mic.clone(),
                answers: mic_answers.clone(),
            }),
            Box::new(move |u| i.borrow_mut().push(u)),
        );
        App {
            worker,
            brains,
            mic,
            mic_answers,
            inbox,
            seen: Vec::new(),
            down,
            model: Model::new(settings),
        }
    }

    /// The UI thread takes what the worker sent.
    fn drain(&mut self) {
        let ups: Vec<Update> = self.inbox.borrow_mut().drain(..).collect();
        for u in ups {
            self.seen.push(u.clone());
            self.model.apply(u);
        }
    }

    fn tick(&mut self) {
        self.worker.tick(Duration::from_millis(5));
        self.drain();
    }

    fn send(&mut self, c: Command) {
        self.worker.command(c);
        self.drain();
    }

    /// A session opens now, if the brain answers.
    fn open(&mut self) -> Option<Brain> {
        self.worker.tick(Duration::ZERO);
        self.drain();
        self.brains.try_recv().ok()
    }

    /// The window's Live switch (`toggle_live` in `win::ui`): it refuses to
    /// turn on while not connected.
    fn switch(&mut self) {
        if self.model.live == Live::Off {
            if !self.model.ready() {
                return;
            }
            self.model.live = Live::Starting;
            self.send(Command::Live(true));
        } else {
            self.model.live = Live::Off;
            self.send(Command::Live(false));
        }
    }

    /// Live on as the user turns it on, the brain agreeing.
    fn live_on(&mut self, brain: &mut Brain) {
        self.switch();
        brain.say("live.state", json!({"on": true, "fps": 2}));
        self.tick();
        assert_eq!(self.model.live, Live::On);
    }

    fn mic(&self) -> Vec<String> {
        self.mic.borrow_mut().drain(..).collect()
    }

    fn notes(&self) -> Vec<(String, bool)> {
        self.seen
            .iter()
            .filter_map(|u| match u {
                Update::Note { text, error } => Some((text.clone(), *error)),
                _ => None,
            })
            .collect()
    }
}

#[test]
fn a_lost_brain_takes_live_with_it_for_good() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    assert_eq!(app.mic(), ["open"]);

    drop(brain);
    app.tick();
    app.tick();
    assert!(!app.worker.connected());
    assert_eq!(app.model.live, Live::Off);
    assert!(app.mic().contains(&"close".to_string()));
    app.switch();
    assert_eq!(app.model.live, Live::Off, "the switch waits for the brain");
    // A window that had not heard of the loss yet.
    app.model.live = Live::Starting;
    app.send(Command::Live(true));
    assert_eq!(app.model.live, Live::Off);
    assert!(app.notes().pop().is_some_and(|(t, _)| t.contains("Not connected")));

    app.send(Command::Retry);
    let mut brain = app.open().unwrap();
    assert!(app.model.ready());
    assert!(
        !brain.sent().contains(&"live.start".to_string()),
        "Live waits for the user"
    );
    assert_eq!(app.model.live, Live::Off);
    assert!(app.mic().is_empty(), "the microphone stays closed");
}

#[test]
fn a_restart_the_user_asked_for_keeps_live_and_says_so() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    app.mic();

    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    app.send(Command::Configure(guide));
    let mut brain = app.open().unwrap();
    assert_eq!(app.model.live, Live::Starting, "on its way back, not off");
    assert_eq!(app.model.live_hint(), "Starting");
    assert!(brain.sent().contains(&"live.start".to_string()));
    assert!(
        !app.mic().contains(&"open".to_string()),
        "the microphone waits for the brain"
    );
    brain.say("live.state", json!({"on": true, "fps": 2}));
    app.tick();
    assert_eq!((app.model.live, app.mic()), (Live::On, vec!["open".to_string()]));

    // Back to Dry-run, and the user turns Live off before the brain answers.
    app.send(Command::Configure(Settings::default()));
    let mut brain = app.open().unwrap();
    assert_eq!(app.model.live, Live::Starting);
    app.switch();
    brain.say("live.state", json!({"on": true, "fps": 2}));
    app.tick();
    assert_eq!(app.model.live, Live::Off);
    assert!(!app.mic().contains(&"open".to_string()));
    assert!(brain.sent().contains(&"live.stop".to_string()));
}

#[test]
fn a_restart_that_cannot_connect_ends_live() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);

    app.down.set(true);
    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    app.send(Command::Configure(guide));
    assert!(app.open().is_none());
    assert_eq!(app.model.live, Live::Off);

    app.down.set(false);
    app.send(Command::Retry);
    let mut brain = app.open().unwrap();
    assert!(!brain.sent().contains(&"live.start".to_string()));
    assert_eq!(app.model.live, Live::Off);
}

#[test]
fn stop_without_a_session_still_ends_live() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    // Stop before the new session opens.
    app.send(Command::Configure(guide));
    app.send(Command::Stop);
    assert!(app.seen.contains(&Update::Stopped));
    let mut brain = app.open().unwrap();
    assert!(!brain.sent().contains(&"live.start".to_string()));
    assert_eq!(app.model.live, Live::Off);
}

#[test]
fn a_mode_change_clears_the_old_task_and_its_frames() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    brain.say(
        "task.updated",
        json!({"task_id": "t1", "title": "Open settings", "state": "active"}),
    );
    brain.say(
        "confirm.request",
        json!({"confirm_id": "c1", "summary": "press return", "countdown_s": 30}),
    );
    brain.say("live.activity", json!({"who": "user", "active": true}));
    for _ in 0..3 {
        app.tick();
    }
    assert!(app.model.task.is_some() && !app.model.confirms.is_empty() && app.model.hearing);
    let turns = app.model.turns.len();

    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    app.send(Command::Configure(guide));
    let mut brain = app.open().unwrap();
    assert!(app.model.ready());
    assert!(app.model.task.is_none(), "the old session's task is over");
    assert!(app.model.confirms.is_empty() && !app.model.hearing);
    assert_eq!(app.model.turns.len(), turns, "the conversation stays");
    app.tick();
    assert_eq!(brain.frames(), 0, "no frames for the old task");
}

#[test]
fn every_microphone_that_does_not_open_says_why() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    for _ in 0..2 {
        app.mic_answers.borrow_mut().push_back(Err("blocked".into()));
        app.switch();
        brain.say("live.state", json!({"on": true, "fps": 2}));
        app.tick();
        assert_eq!(app.model.live, Live::Off, "the window shows it off");
    }
    let notes = app.notes();
    assert_eq!(notes.len(), 2, "{notes:?}");
    assert!(notes.iter().all(|(t, error)| *error && t.contains("blocked")));
}

#[test]
fn a_microphone_that_drops_out_is_opened_again_once() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    app.mic();
    brain.sent();

    app.send(Command::MicLost("device unplugged".into()));
    assert_eq!(app.mic(), ["close", "open"]);
    assert_eq!(app.model.live, Live::On);
    let (text, error) = app.notes().pop().unwrap();
    assert!(
        !error && text.contains("listening again, on the Windows default if yours is gone"),
        "{text}"
    );

    app.mic_answers.borrow_mut().push_back(Err("no microphone".into()));
    app.send(Command::MicLost("device unplugged".into()));
    assert_eq!(app.mic(), ["close", "open", "close"]);
    assert_eq!(app.model.live, Live::Off);
    let (text, error) = app.notes().pop().unwrap();
    assert!(error && text.contains("no microphone"), "{text}");
    assert_eq!(brain.sent(), ["live.stop"]);

    let notes = app.notes().len();
    app.send(Command::MicLost("device unplugged".into()));
    assert!(
        app.mic().is_empty() && app.notes().len() == notes,
        "Live is off: nothing to do"
    );
}

#[test]
fn a_microphone_that_keeps_going_away_ends_live() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    app.mic();
    for _ in 0..3 {
        app.send(Command::MicLost("device unplugged".into()));
    }
    let opens = app.mic().iter().filter(|m| *m == "open").count();
    assert_eq!(opens, 2, "tried twice, then stopped trying");
    assert_eq!(app.model.live, Live::Off);
    let (text, error) = app.notes().pop().unwrap();
    assert!(error && text.contains("keeps disconnecting"), "{text}");
    assert!(brain.sent().contains(&"live.stop".to_string()));
}

#[test]
fn a_capture_problem_shows_once_while_it_lasts() {
    let notepad = Settings {
        private: Some("notepad".into()),
        ..Settings::default()
    };
    let mut app = App::new(notepad.clone());
    let mut brain = app.open().unwrap();
    app.send(Command::Ask("type Ada".into()));
    app.tick();
    assert_eq!(app.notes().len(), 1, "{:?}", app.notes());
    assert!(app.notes()[0].0.contains("cannot see the shared app"));

    // Live sends a frame every half second; each one finds no window. A
    // frame goes out at the end of a tick, its line is read on the next.
    let half = || std::thread::sleep(Duration::from_millis(550));
    app.live_on(&mut brain);
    half();
    app.tick();
    app.tick();
    assert_eq!(app.notes().len(), 2, "Live turned on: said again");
    half();
    app.tick();
    app.tick();
    assert_eq!(app.notes().len(), 2, "still the same trouble");

    app.send(Command::Ask("type Ada".into()));
    app.tick();
    assert_eq!(app.notes().len(), 3, "a new request: said again");

    // A new session (another app) starts over too.
    let paint = Settings {
        private: Some("mspaint".into()),
        ..notepad
    };
    app.send(Command::Configure(paint));
    let mut brain = app.open().unwrap();
    brain.say("live.state", json!({"on": true, "fps": 2}));
    app.tick();
    half();
    app.tick();
    app.tick();
    assert_eq!(app.notes().len(), 4, "{:?}", app.notes());
}

#[test]
fn a_queued_task_waits_and_one_that_ends_leaves_the_other_running() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    brain.say(
        "task.updated",
        json!({"task_id": 2, "title": "later", "state": "queued"}),
    );
    app.tick();
    app.tick();
    assert!(app.model.task.is_none());
    assert_eq!(brain.frames(), 0, "nothing runs: nothing captured");

    brain.say("task.updated", json!({"task_id": 1, "title": "now", "state": "active"}));
    app.tick();
    app.tick();
    assert_eq!(brain.frames(), 1);
    brain.say("task.updated", json!({"task_id": 3, "title": "other", "state": "done"}));
    app.tick();
    std::thread::sleep(Duration::from_millis(1050));
    app.tick();
    assert_eq!(brain.frames(), 1, "task 1 still runs");
    assert_eq!(app.model.task.as_ref().map(|t| t.title.as_str()), Some("now"));
}

#[test]
fn live_the_brain_turned_off_stays_off_across_a_restart() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    // The brain's frame guard tripped: Live off, no error, nobody here asked.
    brain.say("live.state", json!({"on": false}));
    app.tick();
    assert_eq!(app.model.live, Live::Off);

    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    app.send(Command::Configure(guide));
    let mut brain = app.open().unwrap();
    assert!(!brain.sent().contains(&"live.start".to_string()));
    assert_eq!(app.model.live, Live::Off);
}

#[test]
fn flipping_voice_replies_twice_keeps_live_on() {
    let mut app = App::new(Settings::default());
    let mut brain = app.open().unwrap();
    app.live_on(&mut brain);
    brain.sent();
    let quiet = Settings {
        speak: false,
        ..Settings::default()
    };
    app.send(Command::Configure(quiet));
    app.send(Command::Configure(Settings::default()));
    assert_eq!(brain.sent(), ["live.stop", "live.start", "live.stop", "live.start"]);
    for on in [false, true, false, true] {
        brain.say("live.state", json!({"on": on, "fps": 2}));
        app.tick();
    }
    assert_eq!(app.model.live, Live::On);
    assert_eq!(app.mic().last().map(String::as_str), Some("open"));

    // Still the user's wish: a new mode carries it over.
    let guide = Settings {
        mode: Mode::Guide,
        ..Settings::default()
    };
    app.send(Command::Configure(guide));
    let mut brain = app.open().unwrap();
    assert!(brain.sent().contains(&"live.start".to_string()));
}
