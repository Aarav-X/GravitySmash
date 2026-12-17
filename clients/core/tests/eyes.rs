//! Capture and the controls on their own thread (`eyes`), with fake
//! backends that the test can hold, as an app that does not answer would:
//! the session goes on meanwhile, and what comes back late is checked, sent
//! once, or thrown away.

use std::time::{Duration, Instant};

use freefall_client_core::eyes::{Eyes, REBUILD_AFTER};
use freefall_client_core::fakes::{self, FakeHandles, SharedSight};
use freefall_client_core::media::{self, MediaKind};
use freefall_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{ASK_WAIT, SETTLE};
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const T: Duration = Duration::from_secs(2);
const ZERO: Option<Duration> = Some(Duration::ZERO);
const RARELY: Option<Duration> = Some(Duration::from_secs(30));

struct Brain(MemTransport);

impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }
    fn recv(&mut self, wait: Duration) -> Option<(String, Value)> {
        match self.0.recv(wait).unwrap()? {
            Incoming::Text(t) => {
                let v: Value = serde_json::from_str(&t).unwrap();
                Some((v["type"].as_str().unwrap().to_string(), v["data"].clone()))
            }
            Incoming::Binary(b) => {
                let (kind, ts, seq, _) = media::decode(&b).unwrap();
                Some(("media".into(), json!({"kind": kind as u8, "ts": ts, "seq": seq})))
            }
            Incoming::Closed => Some(("closed".into(), Value::Null)),
        }
    }
    fn expect(&mut self, kind: &str) -> Value {
        let (k, d) = self.recv(T).expect("the client sent nothing");
        assert_eq!(k, kind, "{d}");
        d
    }
}

/// A Live-capable session whose capture and controls run on the eyes thread.
fn session(mode: Mode, private: bool) -> (Client<MemTransport>, Brain, SharedSight, FakeHandles) {
    let (client_end, brain_end) = mem_pair();
    let target = private.then_some(APP);
    let (b, handles) = fakes::backends(target);
    let sight = SharedSight::new(target);
    let eyes = Eyes::spawn(sight.build(), T).unwrap();
    let mut cfg = ClientConfig::new("freefall-test/0.1");
    cfg.mode = mode;
    cfg.live = true;
    cfg.confirm = ConfirmPolicy::Ask;
    if private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "FixtureApp".into(),
        };
    }
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "freefall/0.2"}));
    let mut c = Client::with_eyes(cfg, client_end, b.input, b.probe, eyes);
    c.start(T).unwrap();
    let create = brain.expect("session.create");
    assert_eq!(create["displays"][0]["id"], json!(1), "displays from the eyes thread");
    (c, brain, sight, handles)
}

/// Run the client's loop (`see`, then read the brain) until `kind` arrives.
/// Returns everything that arrived, in order.
fn run_until(
    c: &mut Client<MemTransport>,
    brain: &mut Brain,
    every: Option<Duration>,
    kind: &str,
) -> Vec<(String, Value)> {
    let deadline = Instant::now() + T;
    let mut got = Vec::new();
    while Instant::now() < deadline {
        c.see(every).unwrap();
        if let Some(m) = brain.recv(Duration::from_millis(2)) {
            let done = m.0 == kind;
            got.push(m);
            if done {
                return got;
            }
        }
    }
    panic!("no {kind}: {got:?}, log {:?}", c.log);
}

/// Run the client's loop for `d`; returns what arrived.
fn run_for(c: &mut Client<MemTransport>, brain: &mut Brain, every: Option<Duration>, d: Duration) -> Vec<String> {
    let end = Instant::now() + d;
    let mut got = Vec::new();
    while Instant::now() < end {
        c.see(every).unwrap();
        while let Some((k, _)) = brain.recv(Duration::from_millis(2)) {
            got.push(k);
        }
    }
    got
}

fn kinds(got: &[(String, Value)]) -> Vec<&str> {
    got.iter().map(|(k, _)| k.as_str()).collect()
}

fn meta(got: &[(String, Value)]) -> &Value {
    &got.iter().rfind(|(k, _)| k == "media.frame.meta").expect("a frame").1
}

fn button(title: &str, rect: [i64; 4]) -> AxNode {
    AxNode {
        role: "button".into(),
        title: Some(title.into()),
        enabled: true,
        owner: Some(APP),
        rect,
        ..Default::default()
    }
}

/// Start a frame and wait until its grab is stuck at the closed gate.
fn stuck_grab(c: &mut Client<MemTransport>, sight: &SharedSight) {
    sight.close();
    c.see(ZERO).unwrap();
    assert!(sight.wait_for(T, |s| s.waiting == 1), "the grab never started");
}

#[test]
fn a_grab_that_hangs_holds_up_no_audio_voice_confirmation_or_stop() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    stuck_grab(&mut c, &sight);
    let start = Instant::now();

    c.send_audio(&[0; 1920]).unwrap();
    assert_eq!(brain.expect("media")["kind"], json!(MediaKind::AudioIn as u8));
    brain
        .0
        .send_binary(media::encode(MediaKind::VoiceOut, 1.0, 1, &[7; 4]))
        .unwrap();
    c.pump(T).unwrap();
    assert_eq!(c.take_voice(), [vec![7; 4]]);
    brain.say(
        "confirm.request",
        json!({"confirm_id": "c1", "summary": "press return", "countdown_s": 30}),
    );
    c.pump(T).unwrap();
    c.answer_confirm("c1", true).unwrap();
    assert_eq!(brain.expect("confirm.reply")["approved"], json!(true));
    for _ in 0..20 {
        c.see(ZERO).unwrap();
    }
    assert_eq!(sight.state().waiting, 1, "one frame in flight; the rest wait for it");
    c.user_stop().unwrap();
    brain.expect("computer.input.nack");
    assert!(start.elapsed() < Duration::from_millis(500), "{:?}", start.elapsed());

    // What the stuck grab returns after the stop never goes out.
    sight.open();
    assert!(sight.wait_for(T, |s| s.grabs.len() == 1 && s.reads == 1));
    assert!(run_for(&mut c, &mut brain, ZERO, Duration::from_millis(100)).is_empty());
    assert_eq!(sight.state().grabs.len(), 1, "nothing is captured after a stop");
}

#[test]
fn ending_the_session_never_waits_and_the_thread_lets_go_later() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, false);
    stuck_grab(&mut c, &sight);
    let start = Instant::now();
    drop(c);
    assert!(start.elapsed() < Duration::from_millis(100), "{:?}", start.elapsed());
    assert_eq!(sight.state().dropped, 0, "still in the app");
    sight.open();
    assert!(
        sight.wait_for(T, |s| s.dropped == 2),
        "the backends (and capture sessions) go"
    );
    assert_eq!(brain.recv(T).unwrap().0, "closed", "and nothing was sent");
}

#[test]
fn one_frame_at_a_time_a_slow_one_delays_the_next_and_seq_only_rises() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, false);
    stuck_grab(&mut c, &sight);
    for _ in 0..20 {
        c.see(ZERO).unwrap();
        std::thread::sleep(Duration::from_millis(1));
    }
    sight.open();
    assert!(sight.wait_for(T, |s| s.grabs.len() == 1 && s.waiting == 0));
    std::thread::sleep(Duration::from_millis(50));
    assert_eq!(sight.state().grabs.len(), 1, "no requests piled up behind it");
    let mut seqs = Vec::new();
    for _ in 0..3 {
        seqs.push(meta(&run_until(&mut c, &mut brain, ZERO, "media.frame.meta"))["seq"].clone());
    }
    assert_eq!(seqs, [json!(1), json!(2), json!(3)]);
}

#[test]
fn frames_come_every_interval_and_not_at_all_without_one() {
    let (mut c, mut brain, _sight, _h) = session(Mode::DryRun, false);
    assert!(run_for(&mut c, &mut brain, None, Duration::from_millis(150)).is_empty());
    let got = run_for(
        &mut c,
        &mut brain,
        Some(Duration::from_millis(100)),
        Duration::from_millis(450),
    );
    let frames = got.iter().filter(|k| *k == "media").count();
    assert!((2..=5).contains(&frames), "{got:?}");
}

#[test]
fn a_frame_after_an_input_comes_a_settle_later_and_says_it_was_taken_before_a_slow_grab() {
    let (mut c, mut brain, sight, h) = session(Mode::Background, true);
    run_until(&mut c, &mut brain, RARELY, "ax.elements");
    // A grab that hangs started before the input.
    stuck_grab(&mut c, &sight);
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "background"}]}),
    );
    c.pump(T).unwrap();
    let results = brain.expect("computer.command.results");
    let at = results["results"][0]["at"].as_f64().unwrap();
    assert_eq!(results["results"][0]["observed"]["via"], json!("pid-events"));
    assert!(!h.posted.borrow().is_empty());
    sight.open();
    let got = run_until(&mut c, &mut brain, RARELY, "media.frame.meta");
    let slow = meta(&got)["captured"].as_f64().unwrap();
    assert!(
        slow < at,
        "captured {slow} is before the input at {at}: it does not show it"
    );

    // The regular frame is 30 s away; this one comes SETTLE after the results.
    let sent = Instant::now();
    let got = run_until(&mut c, &mut brain, RARELY, "media.frame.meta");
    assert!(
        kinds(&got).contains(&"ax.elements"),
        "the slow frame's table first: {got:?}"
    );
    let settled = meta(&got)["captured"].as_f64().unwrap();
    assert!(settled >= at + SETTLE.as_secs_f64(), "{settled} vs {at}");
    assert!(sent.elapsed() < Duration::from_secs(1));
    // It counts as the regular frame: nothing more.
    let more = run_for(&mut c, &mut brain, RARELY, Duration::from_millis(400));
    assert_eq!(more, ["ax.elements"]);
}

#[test]
fn a_dry_run_batch_posts_nothing_so_no_extra_frame() {
    let (mut c, mut brain, _sight, _h) = session(Mode::DryRun, false);
    run_until(&mut c, &mut brain, RARELY, "media.frame.meta");
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"}]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.command.results")["results"][0]["observed"]["via"],
        json!("dry-run")
    );
    assert!(run_for(&mut c, &mut brain, RARELY, Duration::from_millis(400)).is_empty());
}

/// One frame now, then everything the client sends until the eyes are idle.
fn one_frame(c: &mut Client<MemTransport>, brain: &mut Brain, sight: &SharedSight) -> Vec<String> {
    let before = sight.state().grabs.len();
    c.capture_once().unwrap();
    assert!(sight.wait_for(T, |s| s.grabs.len() > before && s.waiting == 0));
    run_for(c, brain, RARELY, Duration::from_millis(50))
}

#[test]
fn a_failed_grab_or_controls_read_is_skipped_said_and_recovers() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    sight.state().fail_grabs = 1;
    assert!(
        one_frame(&mut c, &mut brain, &sight).is_empty(),
        "not a lost connection"
    );
    assert_eq!(
        one_frame(&mut c, &mut brain, &sight),
        ["media", "media.frame.meta", "ax.elements"]
    );
    let log = std::mem::take(&mut c.log);
    assert_eq!(log.len(), 2, "{log:?}");
    assert!(log[0].starts_with("capture failed: capture: "), "{log:?}");
    assert_eq!(log[1], "capture ok");

    sight.state().fail_trees = 1;
    assert_eq!(one_frame(&mut c, &mut brain, &sight), ["media", "media.frame.meta"]);
    assert_eq!(
        one_frame(&mut c, &mut brain, &sight),
        ["media", "media.frame.meta", "ax.elements"]
    );
    let log = std::mem::take(&mut c.log);
    assert!(log[0].starts_with("capture failed: controls: "), "{log:?}");
    assert_eq!(log[1], "capture ok");
}

#[test]
fn failed_grabs_in_a_row_build_the_backends_again() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, false);
    sight.state().fail_grabs = REBUILD_AFTER;
    for _ in 0..REBUILD_AFTER {
        assert!(one_frame(&mut c, &mut brain, &sight).is_empty());
    }
    let s = sight.state();
    assert_eq!((s.builds, s.dropped), (1, 0));
    drop(s);
    assert_eq!(one_frame(&mut c, &mut brain, &sight), ["media", "media.frame.meta"]);
    let s = sight.state();
    assert_eq!(
        (s.builds, s.dropped),
        (2, 2),
        "the old ones went before the new ones came"
    );
}

#[test]
fn the_guard_runs_before_anything_is_sent_and_stays_tripped() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    sight.state().owner = Some(TargetBinding { pid: 99, start_time: 5 });
    assert!(run_for(&mut c, &mut brain, ZERO, Duration::from_millis(200)).is_empty());
    assert!(
        c.log
            .iter()
            .any(|l| l == "capture stopped: frame not from the bound target")
    );
    assert_eq!(
        sight.state().grabs.len(),
        1,
        "no frame is even started after it tripped"
    );
    sight.state().owner = Some(APP);
    assert!(run_for(&mut c, &mut brain, ZERO, Duration::from_millis(100)).is_empty());
}

#[test]
fn queries_are_read_there_and_a_failed_read_answers_no_elements() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    sight.state().tree.push(button("Search", [600, 300, 80, 30]));
    run_until(&mut c, &mut brain, RARELY, "ax.elements");
    sight.close();
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    assert!(
        brain.recv(Duration::from_millis(20)).is_none(),
        "answered when the read is back"
    );
    sight.open();
    let got = run_until(&mut c, &mut brain, RARELY, "ax.result");
    let res = &got.last().unwrap().1;
    assert_eq!(res["query_id"], json!("q1"));
    assert_eq!(res["elements"][0]["title"], json!("Search"));

    sight.state().fail_trees = 1;
    brain.say("ax.query", json!({"query_id": "q2"}));
    c.pump(T).unwrap();
    let got = run_until(&mut c, &mut brain, RARELY, "ax.result");
    assert_eq!(got.last().unwrap().1["elements"], json!([]));
}

#[test]
fn an_element_command_waits_at_the_front_and_a_stop_answers_it_before_it_acts() {
    let (mut c, mut brain, sight, _h) = session(Mode::Background, true);
    sight.state().tree.push(button("Search", [600, 300, 80, 30]));
    run_until(&mut c, &mut brain, RARELY, "ax.elements");
    let el = json!({"table": "t1", "n": 1});
    let batch = |a: &str, b: &str| {
        json!({"cmds": [
            {"cmd_id": a, "line": "press #1", "frame_seq": 1, "mode": "background", "element": el},
            {"cmd_id": b, "line": "click 640 360", "frame_seq": 1, "mode": "background"},
        ]})
    };
    sight.close();
    brain.say("computer.commands", batch("c1", "c2"));
    c.pump(T).unwrap();
    assert!(
        brain.recv(Duration::from_millis(20)).is_none(),
        "nothing before the press is back"
    );
    c.send_audio(&[0; 1920]).unwrap();
    assert_eq!(brain.expect("media")["kind"], json!(MediaKind::AudioIn as u8));
    sight.open();
    let got = run_until(&mut c, &mut brain, RARELY, "computer.command.results");
    let r = &got.last().unwrap().1["results"];
    assert_eq!(r[0]["cmd_id"], json!("c1"));
    assert_eq!(r[0]["observed"]["via"], json!("ax-press"));
    assert_eq!(r[1]["cmd_id"], json!("c2"), "the rest ran after it");
    assert_eq!(sight.state().acted.len(), 1);

    // Stopped while the app is still being read: answered with the rest,
    // and the press never happens.
    sight.close();
    brain.say("computer.commands", batch("c3", "c4"));
    c.pump(T).unwrap();
    assert!(sight.wait_for(T, |s| s.waiting == 1));
    c.user_stop().unwrap();
    let nack = brain.expect("computer.input.nack");
    assert_eq!(nack["cmd_ids"], json!(["c3", "c4"]));
    let r = brain.expect("computer.command.results")["results"].clone();
    assert_eq!(r[0]["error"], json!("bad_command: interrupted by the user"));
    sight.open();
    assert!(sight.wait_for(T, |s| s.waiting == 0 && s.reads >= 3));
    assert!(run_for(&mut c, &mut brain, RARELY, Duration::from_millis(100)).is_empty());
    assert_eq!(sight.state().acted.len(), 1, "no press after the stop");
}

#[test]
fn the_end_of_a_task_forgets_an_element_command_in_flight() {
    let (mut c, mut brain, sight, _h) = session(Mode::Background, true);
    sight.state().tree.push(button("Search", [600, 300, 80, 30]));
    run_until(&mut c, &mut brain, RARELY, "ax.elements");
    sight.close();
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "press #1", "frame_seq": 1, "mode": "background",
                         "element": {"table": "t1", "n": 1}}]}),
    );
    c.pump(T).unwrap();
    brain.say("computer.label.updated", json!({"label": "Paused"}));
    c.pump(T).unwrap();
    sight.open();
    assert!(run_for(&mut c, &mut brain, RARELY, Duration::from_millis(150)).is_empty());
    assert!(sight.state().acted.is_empty());
}

#[test]
fn live_going_off_drops_the_frame_in_flight_unless_a_request_waits_for_it() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    stuck_grab(&mut c, &sight);
    c.see(None).unwrap();
    sight.open();
    assert!(sight.wait_for(T, |s| s.reads == 1));
    assert!(run_for(&mut c, &mut brain, None, Duration::from_millis(100)).is_empty());

    // A typed request's frame and table go out even with nothing watching.
    sight.close();
    c.ask("open the settings").unwrap();
    assert!(sight.wait_for(T, |s| s.waiting == 1));
    c.see(None).unwrap();
    sight.open();
    let got = run_until(&mut c, &mut brain, None, "input.text.append");
    assert_eq!(
        kinds(&got),
        ["media", "media.frame.meta", "ax.elements", "input.text.append"],
        "the frame and its table before the text"
    );
    assert_eq!(got[3].1["text"], json!("open the settings"));
}

#[test]
fn a_typed_request_waits_for_its_frames_table() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    sight.state().tree.push(button("Search", [600, 300, 80, 30]));
    // The frame comes back; the app's controls take their time.
    sight.hold(true, false);
    c.ask("press search").unwrap();
    assert!(sight.wait_for(T, |s| s.trees_waiting == 1));
    let got = run_for(&mut c, &mut brain, None, Duration::from_millis(300));
    assert_eq!(
        got,
        ["media", "media.frame.meta"],
        "no text before the frame's element ids"
    );
    sight.hold(false, false);
    let got = run_until(&mut c, &mut brain, None, "input.text.append");
    assert_eq!(kinds(&got), ["ax.elements", "input.text.append"]);
    assert_eq!(got[0].1["elements"][0]["title"], json!("Search"));
}

#[test]
fn a_typed_request_waits_for_a_table_that_never_comes_at_most_a_second() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, true);
    sight.hold(true, false);
    let start = Instant::now();
    c.ask("press search").unwrap();
    let got = run_until(&mut c, &mut brain, None, "input.text.append");
    assert_eq!(kinds(&got), ["media", "media.frame.meta", "input.text.append"]);
    assert!(start.elapsed() >= ASK_WAIT, "{:?}", start.elapsed());
    sight.hold(false, false);
}

/// A session with one button in its table, and a press of it sent.
fn pressing(mode: Mode) -> (Client<MemTransport>, Brain, SharedSight) {
    let (mut c, mut brain, sight, _h) = session(mode, true);
    sight.state().tree.push(button("Search", [600, 300, 80, 30]));
    run_until(&mut c, &mut brain, RARELY, "ax.elements");
    (c, brain, sight)
}

fn press(c: &mut Client<MemTransport>, brain: &mut Brain) {
    brain.say(
        "computer.commands",
        json!({"cmds": [{"cmd_id": "c1", "line": "press #1", "frame_seq": 1, "mode": "background",
                         "element": {"table": "t1", "n": 1}}]}),
    );
    c.pump(T).unwrap();
}

#[test]
fn the_end_of_the_session_while_an_element_is_read_again_means_it_never_acts() {
    // Another mode or app, the brain lost, Quit: the worker drops the client.
    let (mut c, mut brain, sight) = pressing(Mode::Background);
    sight.close();
    press(&mut c, &mut brain);
    assert!(sight.wait_for(T, |s| s.waiting == 1), "reading the element again");
    drop(c);
    sight.open();
    assert!(sight.wait_for(T, |s| s.dropped == 2), "the thread is done");
    assert!(sight.state().acted.is_empty(), "pressed after the session ended");
}

#[test]
fn a_stop_while_the_backend_prepares_an_action_means_it_never_acts() {
    let (mut c, mut brain, sight) = pressing(Mode::Background);
    sight.hold(false, true);
    press(&mut c, &mut brain);
    assert!(sight.wait_for(T, |s| s.act_waiting == 1), "inside the backend's act");
    c.user_stop().unwrap();
    assert_eq!(brain.expect("computer.input.nack")["cmd_ids"], json!(["c1"]));
    let r = brain.expect("computer.command.results")["results"].clone();
    assert_eq!(r[0]["error"], json!("bad_command: interrupted by the user"));
    sight.hold(false, false);
    assert!(sight.wait_for(T, |s| s.act_waiting == 0));
    assert!(run_for(&mut c, &mut brain, RARELY, Duration::from_millis(100)).is_empty());
    assert!(sight.state().acted.is_empty(), "pressed after Stop");
}

#[test]
fn the_end_of_the_session_while_the_backend_prepares_an_action_means_it_never_acts() {
    let (mut c, mut brain, sight) = pressing(Mode::Background);
    sight.hold(false, true);
    press(&mut c, &mut brain);
    assert!(sight.wait_for(T, |s| s.act_waiting == 1), "inside the backend's act");
    drop(c);
    sight.hold(false, false);
    assert!(sight.wait_for(T, |s| s.dropped == 2), "the thread is done");
    assert!(sight.state().acted.is_empty(), "pressed after the session ended");
}

#[test]
fn a_request_waits_for_its_frame_at_most_a_second() {
    let (mut c, mut brain, sight, _h) = session(Mode::DryRun, false);
    sight.close();
    let start = Instant::now();
    c.ask("hello").unwrap();
    let got = run_until(&mut c, &mut brain, None, "input.text.append");
    let waited = start.elapsed();
    assert_eq!(kinds(&got), ["input.text.append"]);
    assert!(
        waited >= ASK_WAIT && waited < ASK_WAIT + Duration::from_millis(300),
        "{waited:?}"
    );
    sight.open();
    let got = run_until(&mut c, &mut brain, None, "media.frame.meta");
    assert_eq!(kinds(&got), ["media", "media.frame.meta"], "the late frame still goes");
}

#[test]
fn the_shared_app_is_gone_only_when_its_process_ended() {
    let (mut c, mut brain, sight, h) = session(Mode::DryRun, true);
    // Minimized or hidden: no window on screen, the process runs.
    sight.state().windows.clear();
    assert!(run_for(&mut c, &mut brain, ZERO, Duration::from_millis(50)).is_empty());
    assert!(c.log.iter().any(|l| l == "no frame: NoTargetWindow"));
    assert!(!c.target_gone(Duration::ZERO));
    h.alive.borrow_mut().clear();
    assert!(
        !c.target_gone(Duration::from_secs(60)),
        "asked again only when the answer is old"
    );
    assert!(c.target_gone(Duration::ZERO));
    h.alive.borrow_mut().insert(APP.pid, APP.start_time);
    assert!(c.target_gone(Duration::ZERO), "an ended process never comes back");
}
