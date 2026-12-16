//! One asked task, start to end, for the app: connect, create the session,
//! send the request, answer the brain until the task ends, and report every
//! step as a [`SessionEvent`]. The session, safety and privacy rules are the
//! shared core's, as for the command line; only the reporting is new.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Backends;
use freefall_client_core::protocol::BrainEvent;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig, UserMonitor};
use freefall_client_core::transport::Transport;

use super::model::SessionEvent;
use crate::hooks;

/// How long a task may run before the app gives up on it.
pub const TASK_SECONDS: u64 = 180;

/// The user monitor plus the app's own Stop button: a pressed Stop reads as
/// Esc twice, so it takes the same path (NACK, release, stop).
pub fn with_stop(mut monitor: UserMonitor, stop: Arc<AtomicBool>) -> UserMonitor {
    let clock = Instant::now();
    Box::new(move || {
        let mut events = monitor();
        if stop.swap(false, Ordering::SeqCst) {
            events.extend(hooks::hooks_lost(clock.elapsed().as_secs_f64()));
        }
        events
    })
}

/// Run one task and report it. Always ends with [`SessionEvent::Ended`].
pub fn run<T: Transport>(
    cfg: ClientConfig,
    connect: impl FnOnce() -> Result<T, String>,
    backends: Backends,
    monitor: UserMonitor,
    text: &str,
    budget: Duration,
    emit: &mut dyn FnMut(SessionEvent),
) {
    emit(SessionEvent::Submitted { text: text.to_string() });
    let mut stopped = false;
    let outcome = (|| {
        let t = match connect() {
            Ok(t) => t,
            Err(e) => {
                emit(SessionEvent::Unreachable {
                    note: unreachable_note(&e),
                });
                return Err(e);
            }
        };
        let mut c = Client::new(cfg, t, backends);
        c.set_user_monitor(monitor);
        let created = c.start(Duration::from_secs(5))?;
        emit(SessionEvent::Connected { brain: created.brain });
        c.capture_once()?;
        c.send_text(text)?;
        let r = follow(&mut c, budget, emit);
        stopped = c.stopped();
        let _ = c.release_input();
        r
    })();
    emit(SessionEvent::Ended {
        error: if stopped { None } else { outcome.err() },
        stopped,
    });
}

/// Can the brain be reached? One `session.create`, then close.
pub fn check<T: Transport>(
    cfg: ClientConfig,
    connect: impl FnOnce() -> Result<T, String>,
    backends: Backends,
) -> SessionEvent {
    match connect().and_then(|t| Client::new(cfg, t, backends).start(Duration::from_secs(5))) {
        Ok(created) => SessionEvent::Connected { brain: created.brain },
        Err(e) => SessionEvent::Unreachable {
            note: unreachable_note(&e),
        },
    }
}

pub fn unreachable_note(e: &str) -> String {
    if e.starts_with("cannot reach the brain") {
        "The Freefall brain isn't running on this PC. Start it (Freefall Brain in the Start menu), then retry.".into()
    } else {
        format!("The brain didn't answer: {e}")
    }
}

/// Answer the brain until the task ends, reporting as it goes. Same loop as
/// the command line's: poll the user, pump, refresh the frame each second.
fn follow<T: Transport>(c: &mut Client<T>, budget: Duration, emit: &mut dyn FnMut(SessionEvent)) -> Result<(), String> {
    let start = Instant::now();
    let mut last_frame = Duration::ZERO;
    let mut reported = c.results.len();
    let mut said = c.said.len();
    loop {
        let remaining = budget.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err("timed out before the task ended".into());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        let mut ended = None;
        match &event {
            Some(BrainEvent::Label(l)) => emit(SessionEvent::Label {
                label: l.label.clone(),
                detail: l.detail.clone(),
            }),
            Some(BrainEvent::Commands(cmds)) => {
                for cmd in &cmds.cmds {
                    emit(SessionEvent::Planned {
                        cmd_id: cmd.cmd_id.clone(),
                        line: cmd.line.clone(),
                    });
                }
            }
            Some(BrainEvent::ConfirmRequest(r)) => {
                emit(SessionEvent::Confirm {
                    summary: r.summary.clone(),
                    approved: c.cfg.confirm == ConfirmPolicy::Approve && !c.stopped(),
                });
            }
            Some(BrainEvent::TaskUpdated(t)) => {
                emit(SessionEvent::TaskUpdated {
                    title: t.title.clone(),
                    state: t.state.clone(),
                });
                match t.state.as_str() {
                    "done" => ended = Some(Ok(())),
                    "stopped" => ended = Some(Err("task stopped".to_string())),
                    _ => {}
                }
            }
            _ => {}
        }
        for r in &c.results[reported..] {
            emit(SessionEvent::Result {
                cmd_id: r.cmd_id.clone(),
                ok: r.ok,
                error: r.error.clone(),
            });
        }
        reported = c.results.len();
        for s in &c.said[said..] {
            emit(SessionEvent::Said { text: s.clone() });
        }
        said = c.said.len();
        if c.stopped() {
            return Ok(());
        }
        if let Some(r) = ended {
            return r;
        }
        let now = start.elapsed();
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = start.elapsed();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::fakes;
    use freefall_client_core::protocol::{encode, ev};
    use freefall_client_core::transport::mem_pair;
    use serde_json::json;

    fn brain_script(brain: &mut impl Transport, events: &[(&str, serde_json::Value)]) {
        for (i, (kind, data)) in events.iter().enumerate() {
            brain
                .send_text(encode(kind, Some("s_1"), 0.0, i as u64 + 1, data))
                .unwrap();
        }
    }

    #[test]
    fn a_task_reports_its_steps_in_order() {
        let (transport, mut brain) = mem_pair();
        brain_script(
            &mut brain,
            &[
                (ev::SESSION_CREATED, json!({"session": "s_1", "brain": "test"})),
                (ev::LABEL_UPDATED, json!({"label": "Working"})),
                (
                    ev::COMMANDS,
                    json!({"cmds": [{"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1}]}),
                ),
                (ev::SAY, json!({"text": "Clicked it"})),
                (
                    ev::TASK_UPDATED,
                    json!({"task_id": 1, "state": "done", "title": "Click"}),
                ),
            ],
        );
        let (backends, _) = fakes::backends(None);
        let mut events = Vec::new();
        let stop = Arc::new(AtomicBool::new(false));
        run(
            ClientConfig::new("freefall-windows/0.1"),
            || Ok(transport),
            backends,
            with_stop(Box::new(Vec::new), stop),
            "click it",
            Duration::from_secs(5),
            &mut |e| events.push(e),
        );
        let kinds: Vec<String> = events
            .iter()
            .map(|e| format!("{e:?}").split([' ', '{', '(']).next().unwrap().to_string())
            .collect();
        assert_eq!(
            kinds,
            [
                "Submitted",
                "Connected",
                "Label",
                "Planned",
                "Result",
                "Said",
                "TaskUpdated",
                "Ended"
            ]
        );
        assert!(
            matches!(&events[4], SessionEvent::Result { ok: true, .. }),
            "{:?}",
            events[4]
        );
        assert_eq!(
            events.last(),
            Some(&SessionEvent::Ended {
                error: None,
                stopped: false
            })
        );
    }

    #[test]
    fn stop_ends_the_task_as_esc_twice_does() {
        let (transport, mut brain) = mem_pair();
        brain_script(
            &mut brain,
            &[(ev::SESSION_CREATED, json!({"session": "s_1", "brain": "test"}))],
        );
        let (backends, _) = fakes::backends(None);
        let stop = Arc::new(AtomicBool::new(true));
        let mut events = Vec::new();
        run(
            ClientConfig::new("freefall-windows/0.1"),
            || Ok(transport),
            backends,
            with_stop(Box::new(Vec::new), stop),
            "anything",
            Duration::from_secs(5),
            &mut |e| events.push(e),
        );
        assert_eq!(
            events.last(),
            Some(&SessionEvent::Ended {
                error: None,
                stopped: true
            })
        );
    }

    #[test]
    fn no_brain_is_said_plainly() {
        let (backends, _) = fakes::backends(None);
        let e = check::<freefall_client_core::transport::MemTransport>(
            ClientConfig::new("freefall-windows/0.1"),
            || Err("cannot reach the brain: refused".into()),
            backends,
        );
        assert!(matches!(e, SessionEvent::Unreachable { note } if note.contains("isn't running")));
    }
}
