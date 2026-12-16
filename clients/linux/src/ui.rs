//! `freefall-linux ui`: one long session driven by the GTK app (app-linux/).
//!
//! stdin, one JSON per line: `{"text": "..."}`, `{"audio": "<hex PCM16 24 kHz>"}`,
//! `{"audio_end": true}`, `{"confirm": "id", "ok": true}`, `{"apps": {"name": "id.desktop"}}`.
//! stdout, one JSON per line with an `ev` field. Closing stdin ends the session
//! and releases whatever the agent holds. The app that started the brain sets
//! `FREEFALL_OWNER_PROOF`; without it the brain refuses Drive.

use std::cell::RefCell;
use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::process::{Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{Receiver, TryRecvError, channel};
use std::time::{Duration, Instant};

use freefall_client_core::lines;
use freefall_client_core::plan::Mapping;
use freefall_client_core::privacy::CaptureScope;
use freefall_client_core::protocol::{BrainEvent, Mode, WireCommand};
use freefall_client_core::runner;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig, OwnerProof};
use freefall_client_core::transport::WsTransport;
use serde_json::{Value, json};

const FRAME_EVERY: Duration = Duration::from_millis(500);

fn emit(v: Value) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{v}").and_then(|()| out.flush());
}

fn unhex(s: &str) -> Option<Vec<u8>> {
    if s.len() % 4 != 0 || !s.is_ascii() {
        return None; // whole PCM16 samples only
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

/// The installed app `name` means: the exact name, else the only one containing it.
fn find_app<'a>(apps: &'a HashMap<String, String>, name: &str) -> Result<&'a str, String> {
    let want = name.trim().to_lowercase();
    if let Some(id) = apps.get(&want) {
        return Ok(id);
    }
    let mut hits = apps.iter().filter(|(n, _)| !want.is_empty() && n.contains(&want));
    match (hits.next(), hits.next()) {
        (Some((_, id)), None) => Ok(id),
        (None, _) => Err(format!("bad_command: no installed app is called {name}")),
        _ => Err(format!("bad_command: more than one app matches {name}")),
    }
}

fn launch(id: &str) -> Result<(), String> {
    let mut child = Command::new("gtk-launch")
        .arg(id)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .spawn()
        .map_err(|e| format!("bad_command: cannot start gtk-launch: {e}"))?;
    std::thread::spawn(move || child.wait());
    Ok(())
}

/// The frame pixel a line acts on or shows: the element's centre, else its first two numbers.
fn aim(line: &str, element: Option<[i64; 4]>) -> Option<(i64, i64)> {
    if let Some([x, y, w, h]) = element {
        return Some((x + w / 2, y + h / 2));
    }
    if let Some(p) = lines::parse(line).ok()?.point() {
        return Some(p);
    }
    let mut words = line
        .split(|c: char| c.is_whitespace() || c == ',')
        .filter(|t| !t.is_empty());
    if words.next()? != "point" {
        return None;
    }
    Some((words.next()?.parse().ok()?, words.next()?.parse().ok()?))
}

/// Seconds the buddy flies `distance` points (Flight.swift), then settles.
fn flight(distance: f64) -> f64 {
    if distance < 4.0 {
        0.0
    } else {
        (distance / 900.0).clamp(0.55, 1.2) + 0.05
    }
}

/// Tells the app what is about to happen and waits for the buddy to land, as
/// the Mac app does. The session checks for a takeover or Esc right after.
fn announcer() -> impl FnMut(&WireCommand, Option<Mapping>, Option<[i64; 4]>) {
    let mut last = (0.0, 0.0);
    move |c, mapping, element| {
        let at = aim(&c.line, element).and_then(|(x, y)| mapping?.to_global(x, y).ok());
        let fly = at.map_or(0.0, |(x, y): (f64, f64)| flight((x - last.0).hypot(y - last.1)));
        last = at.unwrap_or(last);
        emit(json!({"ev": "act", "line": c.line, "at": at, "fly": fly,
            "region": mapping.map(|m| m.region), "frame": mapping.map(|m| m.frame)}));
        std::thread::sleep(Duration::from_secs_f64(fly));
    }
}

/// Drive needs `--drive-consent`: the app passes it only after its own dialog.
/// The flag is taken out before the shared parser, which refuses drive.
fn parse(args: &[String]) -> Result<(runner::Args, bool), String> {
    let consent = args.iter().any(|a| a == "--drive-consent");
    let mut rest: Vec<String> = args.iter().filter(|a| *a != "--drive-consent").cloned().collect();
    let drive = rest.windows(2).position(|w| w[0] == "--mode" && w[1] == "drive");
    if let (Some(i), true) = (drive, consent) {
        rest.drain(i..i + 2);
    }
    let mut a = runner::parse_args(&rest)?;
    if drive.is_some() && consent {
        a.mode = Mode::Drive;
    }
    let consent = a.mode == Mode::Drive;
    Ok((a, consent))
}

/// `FREEFALL_OWNER_PROOF`: nonce, the app's proof and the proof the brain must answer.
fn owner(value: &str) -> Option<OwnerProof> {
    let [nonce, app, brain] = value.split(' ').collect::<Vec<_>>().try_into().ok()?;
    let own = |s: &str| s.to_string();
    Some(OwnerProof {
        nonce: own(nonce),
        app: own(app),
        brain: own(brain),
    })
}

pub fn run(args: &[String]) -> Result<(), String> {
    let (a, consent) = parse(args)?;
    let real = crate::real_backends(a.mode, a.private.as_deref())?;
    let monitor = crate::require_monitor(a.mode, real.monitor)?;
    let mut cfg = ClientConfig::new(crate::CLIENT_NAME);
    cfg.mode = a.mode;
    cfg.drive_consent = consent;
    cfg.confirm = ConfirmPolicy::Ask;
    cfg.owner = std::env::var("FREEFALL_OWNER_PROOF").ok().as_deref().and_then(owner);
    if let (Some(name), Some(binding)) = (&a.private, real.target) {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding,
            name: name.clone(),
        };
    }
    let mut c = Client::new(
        cfg,
        WsTransport::connect(&a.brain, Duration::from_secs(5))?,
        real.backends,
    );
    c.set_user_monitor(crate::user_monitor(monitor));
    let apps: Rc<RefCell<HashMap<String, String>>> = Rc::default();
    let known = apps.clone();
    c.opener = Some(Box::new(move |name| launch(find_app(&known.borrow(), name)?)));
    c.before = Some(Box::new(announcer()));
    let created = c.start(Duration::from_secs(5))?;
    emit(json!({"ev": "ready", "provider": created.provider, "mode": a.mode}));

    let (tx, rx) = channel();
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    session(&mut c, &rx, &apps)
}

fn session(
    c: &mut Client<WsTransport>,
    rx: &Receiver<String>,
    apps: &RefCell<HashMap<String, String>>,
) -> Result<(), String> {
    let mut busy = false;
    let mut lines: HashMap<String, String> = HashMap::new();
    let mut last_frame = Instant::now();
    loop {
        loop {
            let line = match rx.try_recv() {
                Ok(l) => l,
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => return Ok(()),
            };
            let Ok(m) = serde_json::from_str::<Value>(&line) else {
                emit(json!({"ev": "error", "message": "bad message from the app"}));
                continue;
            };
            if let Some(text) = m["text"].as_str() {
                c.capture_once()?;
                c.send_text(text)?;
                busy = true;
            } else if let Some(pcm) = m["audio"].as_str().and_then(unhex) {
                c.send_audio(&pcm)?;
            } else if m["audio_end"] == true {
                c.capture_once()?;
                c.end_audio()?;
            } else if let Some(id) = m["confirm"].as_str() {
                c.reply_confirm(id, m["ok"] == true)?;
            } else if let Some(list) = m["apps"].as_object() {
                *apps.borrow_mut() = list
                    .iter()
                    .filter_map(|(n, id)| Some((n.to_lowercase(), id.as_str()?.to_string())))
                    .collect();
            }
        }
        c.poll_user()?;
        if !c.stopped() {
            match c.pump(Duration::from_millis(50))? {
                Some(BrainEvent::Label(l)) => emit(json!({"ev": "label", "text": l.label, "detail": l.detail})),
                Some(BrainEvent::Say(s)) => emit(json!({"ev": "say", "text": s.text})),
                Some(BrainEvent::Error(e)) => emit(json!({"ev": "error", "message": e.message})),
                Some(BrainEvent::ConfirmRequest(r)) => {
                    emit(json!({"ev": "confirm", "id": r.confirm_id, "summary": r.summary, "countdown": r.countdown_s}))
                }
                Some(BrainEvent::Commands(cmds)) => {
                    lines.extend(cmds.cmds.into_iter().map(|c| (c.cmd_id, c.line)));
                }
                Some(BrainEvent::TaskUpdated(t)) => {
                    busy = matches!(t.state.as_str(), "active" | "queued");
                    emit(json!({"ev": "task", "id": t.task_id, "state": t.state, "title": t.title}));
                }
                _ => {}
            }
        }
        // A `wait` holds the commands after it back, so results can come later than their batch.
        for r in c.results.drain(..) {
            if let Some(line) = lines.remove(&r.cmd_id) {
                emit(json!({"ev": "command", "line": line, "ok": r.ok, "error": r.error}));
            }
        }
        if c.stopped() {
            emit(json!({"ev": "stopped"}));
            return Ok(());
        }
        c.log.clear();
        c.said.clear();
        c.labels.clear();
        if busy && last_frame.elapsed() >= FRAME_EVERY {
            c.capture_once()?;
            last_frame = Instant::now();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_owner_proof_has_three_parts() {
        let o = owner("n a b").unwrap();
        assert_eq!((o.nonce.as_str(), o.app.as_str(), o.brain.as_str()), ("n", "a", "b"));
        assert!(owner("n a").is_none() && owner("").is_none());
    }

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn drive_needs_consent() {
        assert!(parse(&s(&["--mode", "drive"])).is_err());
        let (a, consent) = parse(&s(&["--mode", "drive", "--drive-consent"])).unwrap();
        assert_eq!((a.mode, consent), (Mode::Drive, true));
        let (a, consent) = parse(&s(&["--drive-consent"])).unwrap();
        assert_eq!((a.mode, consent), (Mode::DryRun, false));
    }

    #[test]
    fn the_buddy_knows_where_to_fly() {
        assert_eq!(aim("click 10 20", None), Some((10, 20)));
        assert_eq!(aim("press #3", Some([10, 10, 20, 6])), Some((20, 13)));
        assert_eq!(aim("point 5 6 \"Save\"", None), Some((5, 6)));
        assert_eq!(aim("type \"1 2\"", None), None);
        assert_eq!(aim("point \"the 2 buttons\"", None), None);
        assert_eq!(
            (flight(0.0), flight(100.0), flight(9000.0)),
            (0.0, 0.55 + 0.05, 1.2 + 0.05)
        );
    }

    #[test]
    fn audio_is_whole_samples() {
        assert_eq!(unhex("00ff7f80"), Some(vec![0, 255, 127, 128]));
        assert_eq!(unhex("00ff7f"), None);
        assert_eq!(unhex("zzzz"), None);
    }

    #[test]
    fn apps_match_exactly_or_alone() {
        let apps = [("files", "a"), ("text editor", "b"), ("video editor", "c")]
            .map(|(n, i)| (n.to_string(), i.to_string()))
            .into();
        assert_eq!(find_app(&apps, "Files"), Ok("a"));
        assert_eq!(find_app(&apps, "text"), Ok("b"));
        assert!(find_app(&apps, "editor").is_err());
        assert!(find_app(&apps, " ").is_err());
    }
}
