//! A transport wrapper between the core session and the brain socket. It
//! copies what the popover shows (task steps, labels, say text, errors,
//! planned points) out to the UI, and it takes `confirm.request` away from the
//! core session, which would answer it from a fixed policy: this app has UI,
//! so the user answers. Replies, Stop (`task.dismiss`) and the like go out
//! through the outbox, flushed on every send and receive.

use std::cell::RefCell;
use std::collections::VecDeque;
use std::rc::Rc;
use std::time::{Duration, Instant};

use freefall_client_core::protocol::{ConfirmReply, ev};
use freefall_client_core::transport::{Incoming, Transport};
use serde_json::{Value, json};

use crate::overlay_map::planned_point;

/// What the UI is told about the brain's events.
#[derive(Debug, Clone, PartialEq)]
pub enum UiEvent {
    Created { brain: String, provider: Option<String> },
    Label { label: String, detail: Option<String> },
    Task { id: Value, state: String, title: String, notes: Vec<String> },
    Say(String),
    Error { code: String, message: String },
    Confirm { id: String, summary: String, countdown_s: f64 },
    /// One command line the brain sent (a step).
    Command { cmd_id: String, line: String },
    /// The result of a command; `point` is where a dry run planned to act.
    Result { cmd_id: String, ok: bool, error: Option<String>, point: Option<(f64, f64)> },
}

/// What one incoming text frame means for the UI, and whether the core
/// session still gets it.
pub fn decode(text: &str) -> (Vec<UiEvent>, bool) {
    let Ok(v) = serde_json::from_str::<Value>(text) else { return (Vec::new(), true) };
    let kind = v["type"].as_str().unwrap_or("");
    let d = &v["data"];
    let s = |k: &str| d[k].as_str().map(str::to_string);
    let events = match kind {
        ev::SESSION_CREATED => vec![UiEvent::Created { brain: s("brain").unwrap_or_default(), provider: s("provider") }],
        ev::LABEL_UPDATED => vec![UiEvent::Label { label: s("label").unwrap_or_default(), detail: s("detail") }],
        ev::TASK_UPDATED => {
            let notes = match &d["notes"] {
                Value::Array(a) => a.iter().filter_map(|n| n.as_str().map(str::to_string)).collect(),
                Value::String(n) if !n.is_empty() => vec![n.clone()],
                _ => Vec::new(),
            };
            vec![UiEvent::Task {
                id: d["task_id"].clone(),
                state: s("state").unwrap_or_default(),
                title: s("title").unwrap_or_default(),
                notes,
            }]
        }
        ev::SAY => s("text").map(UiEvent::Say).into_iter().collect(),
        ev::ERROR => vec![UiEvent::Error { code: s("code").unwrap_or_default(), message: s("message").unwrap_or_default() }],
        ev::COMMANDS => d["cmds"]
            .as_array()
            .map(|cmds| {
                cmds.iter()
                    .map(|c| UiEvent::Command {
                        cmd_id: c["cmd_id"].as_str().unwrap_or("").into(),
                        line: c["line"].as_str().unwrap_or("").into(),
                    })
                    .collect()
            })
            .unwrap_or_default(),
        ev::CONFIRM_REQUEST => {
            let Some(id) = s("confirm_id") else { return (Vec::new(), true) };
            let ui = UiEvent::Confirm { id, summary: s("summary").unwrap_or_default(), countdown_s: d["countdown_s"].as_f64().unwrap_or(30.0) };
            return (vec![ui], false); // the user answers, not the core policy
        }
        _ => Vec::new(),
    };
    (events, true)
}

/// The results this client sends back, as UI events (from the outgoing frame).
pub fn decode_outgoing(text: &str) -> Vec<UiEvent> {
    let Ok(v) = serde_json::from_str::<Value>(text) else { return Vec::new() };
    if v["type"] != ev::COMMAND_RESULTS {
        return Vec::new();
    }
    v["data"]["results"]
        .as_array()
        .map(|rs| {
            rs.iter()
                .map(|r| UiEvent::Result {
                    cmd_id: r["cmd_id"].as_str().unwrap_or("").into(),
                    ok: r["ok"].as_bool().unwrap_or(false),
                    error: r["error"].as_str().map(str::to_string),
                    point: planned_point(&r["observed"]),
                })
                .collect()
        })
        .unwrap_or_default()
}

/// State the session thread shares with the tap.
pub struct Shared {
    outbox: VecDeque<(String, Value)>,
    session: Option<String>,
    /// The task the brain is working on (active), for Stop.
    pub active_task: Option<Value>,
    pub pending_confirms: Vec<String>,
    ids: u64,
    started: Instant,
}

impl Default for Shared {
    fn default() -> Self {
        Shared { outbox: VecDeque::new(), session: None, active_task: None, pending_confirms: Vec::new(), ids: 0, started: Instant::now() }
    }
}

impl Shared {
    pub fn queue(&mut self, kind: &str, data: Value) {
        self.outbox.push_back((kind.to_string(), data));
    }

    /// The user's answer to a confirmation. Unknown or already answered ids are ignored.
    pub fn answer(&mut self, confirm_id: &str, approved: bool) -> bool {
        let Some(i) = self.pending_confirms.iter().position(|c| c == confirm_id) else { return false };
        self.pending_confirms.remove(i);
        let reply = ConfirmReply { confirm_id: confirm_id.to_string(), approved };
        self.queue(ev::CONFIRM_REPLY, serde_json::to_value(reply).expect("reply serializes"));
        true
    }

    /// Deny every open confirmation (Stop, Esc twice, disconnect).
    pub fn deny_all(&mut self) {
        for id in std::mem::take(&mut self.pending_confirms) {
            self.queue(ev::CONFIRM_REPLY, json!({ "confirm_id": id, "approved": false }));
        }
    }

    /// Stop the task on screen: deny its confirmations and dismiss it.
    pub fn stop_task(&mut self) -> bool {
        self.deny_all();
        match self.active_task.take() {
            Some(id) => {
                self.queue(ev::TASK_DISMISS, json!({ "task_id": id }));
                true
            }
            None => false,
        }
    }
}

pub struct Tap<T: Transport> {
    inner: T,
    shared: Rc<RefCell<Shared>>,
    sink: Box<dyn FnMut(UiEvent)>,
}

impl<T: Transport> Tap<T> {
    pub fn new(inner: T, shared: Rc<RefCell<Shared>>, sink: Box<dyn FnMut(UiEvent)>) -> Tap<T> {
        Tap { inner, shared, sink }
    }

    fn flush(&mut self) -> Result<(), String> {
        loop {
            let next = {
                let mut sh = self.shared.borrow_mut();
                let Some((kind, data)) = sh.outbox.pop_front() else { return Ok(()) };
                sh.ids += 1;
                // Our own id range, so ids never collide with the core session's.
                let id = (1u64 << 48) + sh.ids;
                freefall_client_core::protocol::encode(&kind, sh.session.as_deref(), sh.started.elapsed().as_secs_f64(), id, &data)
            };
            self.inner.send_text(next)?;
        }
    }
}

impl<T: Transport> Transport for Tap<T> {
    fn send_text(&mut self, text: String) -> Result<(), String> {
        self.flush()?;
        for e in decode_outgoing(&text) {
            (self.sink)(e);
        }
        self.inner.send_text(text)
    }

    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String> {
        self.flush()?;
        self.inner.send_binary(bytes)
    }

    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String> {
        self.flush()?;
        let got = self.inner.recv(timeout)?;
        let Some(Incoming::Text(text)) = &got else { return Ok(got) };
        let (events, pass) = decode(text);
        for e in events {
            match &e {
                UiEvent::Created { .. } => {
                    let v: Value = serde_json::from_str(text).unwrap_or_default();
                    self.shared.borrow_mut().session = v["data"]["session"].as_str().map(str::to_string);
                }
                UiEvent::Task { id, state, .. } => {
                    let mut sh = self.shared.borrow_mut();
                    if state == "active" {
                        sh.active_task = Some(id.clone());
                    } else if sh.active_task.as_ref() == Some(id) {
                        sh.active_task = None;
                    }
                }
                UiEvent::Confirm { id, .. } => self.shared.borrow_mut().pending_confirms.push(id.clone()),
                _ => {}
            }
            (self.sink)(e);
        }
        Ok(if pass { got } else { None })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::fakes;
    use freefall_client_core::transport::mem_pair;
    use freefall_client_core::{Client, ClientConfig};
    use std::sync::mpsc;

    fn brain_says(b: &mut impl Transport, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        b.send_text(env.to_string()).unwrap();
    }

    fn next_text(b: &mut impl Transport) -> Value {
        loop {
            match b.recv(Duration::from_millis(200)).unwrap().expect("nothing from the client") {
                Incoming::Text(t) => return serde_json::from_str(&t).unwrap(),
                Incoming::Binary(_) => continue,
                Incoming::Closed => panic!("closed"),
            }
        }
    }

    #[test]
    fn decodes_steps_notes_and_confirmations() {
        let (ev, pass) = decode(r#"{"type":"task.updated","data":{"task_id":3,"state":"active","title":"Search","notes":["opened"]}}"#);
        assert!(pass);
        assert_eq!(ev, vec![UiEvent::Task { id: json!(3), state: "active".into(), title: "Search".into(), notes: vec!["opened".into()] }]);
        let (ev, pass) = decode(r#"{"type":"confirm.request","data":{"confirm_id":"c4","summary":"press return (send)","countdown_s":60}}"#);
        assert!(!pass, "the core session never sees a confirmation");
        assert_eq!(ev, vec![UiEvent::Confirm { id: "c4".into(), summary: "press return (send)".into(), countdown_s: 60.0 }]);
        let (ev, _) = decode(r#"{"type":"computer.commands","data":{"cmds":[{"cmd_id":"1","line":"click 10 20"}]}}"#);
        assert_eq!(ev, vec![UiEvent::Command { cmd_id: "1".into(), line: "click 10 20".into() }]);
        assert_eq!(decode("not json"), (vec![], true));
        let out = decode_outgoing(
            r#"{"type":"computer.command.results","data":{"results":[{"cmd_id":"1","ok":true,"at":1,"observed":{"via":"dry-run","planned":["mouse_move 10.5 20.5"]}}]}}"#,
        );
        assert_eq!(out, vec![UiEvent::Result { cmd_id: "1".into(), ok: true, error: None, point: Some((10.5, 20.5)) }]);
    }

    /// A whole dry run through the tap with the core session and fakes: the
    /// user approves one confirmation, then stops the task.
    #[test]
    fn session_through_the_tap_asks_the_user() {
        let (client_end, mut brain) = mem_pair();
        let shared = Rc::new(RefCell::new(Shared::default()));
        let (tx, rx) = mpsc::channel();
        let tap = Tap::new(client_end, shared.clone(), Box::new(move |e| tx.send(e).unwrap()));
        let mut c = Client::new(ClientConfig::new("freefall-tray-test/0.1"), tap, fakes::backends(None).0);
        brain_says(&mut brain, "session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
        c.start(Duration::from_secs(1)).unwrap();
        assert_eq!(next_text(&mut brain)["type"], "session.create");
        assert!(matches!(rx.try_recv().unwrap(), UiEvent::Created { .. }));

        c.capture_once().unwrap();
        assert_eq!(next_text(&mut brain)["type"], "media.frame.meta");
        brain_says(&mut brain, "task.updated", json!({"task_id": 1, "state": "active", "title": "click it", "notes": []}));
        brain_says(&mut brain, "computer.commands", json!({"cmds": [{"cmd_id": "c1", "line": "click 640 400", "seq": 1, "frame_seq": 1, "mode": "dry-run"}]}));
        brain_says(&mut brain, "confirm.request", json!({"confirm_id": "k1", "summary": "press return (send)", "countdown_s": 30}));
        for _ in 0..3 {
            c.pump(Duration::from_millis(100)).unwrap();
        }
        let results = next_text(&mut brain);
        assert_eq!(results["type"], "computer.command.results");
        assert_eq!(results["data"]["results"][0]["observed"]["via"], "dry-run");
        // The core session did not answer the confirmation by itself.
        assert!(brain.recv(Duration::from_millis(20)).unwrap().is_none());
        let seen: Vec<UiEvent> = rx.try_iter().collect();
        assert!(seen.iter().any(|e| matches!(e, UiEvent::Confirm { id, .. } if id == "k1")));
        let point = seen.iter().find_map(|e| match e {
            UiEvent::Result { point, .. } => *point,
            _ => None,
        });
        assert_eq!(point, Some((640.5, 400.5)), "the fixture frame maps 1:1 to points");

        assert!(shared.borrow_mut().answer("k1", true));
        assert!(!shared.borrow_mut().answer("k1", false), "answered once");
        c.pump(Duration::from_millis(10)).unwrap();
        let reply = next_text(&mut brain);
        assert_eq!((reply["type"].as_str(), &reply["data"]), (Some("confirm.reply"), &json!({"confirm_id": "k1", "approved": true})));
        assert_eq!(reply["session"], "s_1");

        assert!(shared.borrow_mut().stop_task());
        c.pump(Duration::from_millis(10)).unwrap();
        let stop = next_text(&mut brain);
        assert_eq!((stop["type"].as_str(), &stop["data"]), (Some("task.dismiss"), &json!({"task_id": 1})));
        assert!(!shared.borrow_mut().stop_task(), "nothing active any more");
    }
}
