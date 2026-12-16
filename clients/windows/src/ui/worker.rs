//! Session worker for the Windows app: runs one task or a persistent
//! interactive session (supporting confirmations, voice hold-to-talk, Live
//! mode, answer insert, memory sync, and on-screen drawings) and reports every
//! step as a [`SessionEvent`].

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Receiver;
use std::time::{Duration, Instant};

use freefall_client_core::backend::Backends;
use freefall_client_core::protocol::{BrainEvent, DrawEvent};
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::{Client, ClientConfig, DrawAction, UserMonitor, VoiceOutHandler};
use freefall_client_core::transport::Transport;

use super::model::{SessionEvent, StepClocks};
use crate::hooks;

/// How long a task may run before the app gives up on it.
pub const TASK_SECONDS: u64 = 180;

/// Commands sent from the UI thread to an interactive session worker.
#[derive(Debug)]
pub enum WorkerCmd {
    Submit {
        text: String,
        replay: bool,
    },
    ConfirmReply {
        id: String,
        approved: bool,
    },
    AnswerInsert {
        text: String,
    },
    AudioChunk(Vec<u8>),
    AudioEnd,
    LiveStart {
        provider: Option<String>,
        speak: Option<bool>,
    },
    LiveStop,
    MemorySet(String),
    DrawEvent(DrawEvent),
    Stop,
    Shutdown,
}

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
    let (_tx, rx) = std::sync::mpsc::channel();
    run_interactive(
        cfg, connect, backends, monitor, text, false, None, rx, None, budget, emit,
    );
}

/// Run one interactive task (supporting confirm replies, draw events, audio,
/// memory, answer insert, etc.). Always ends with [`SessionEvent::Ended`].
#[allow(clippy::too_many_arguments)]
pub fn run_interactive<T: Transport>(
    cfg: ClientConfig,
    connect: impl FnOnce() -> Result<T, String>,
    backends: Backends,
    monitor: UserMonitor,
    text: &str,
    replay: bool,
    initial_memory: Option<&str>,
    cmds: Receiver<WorkerCmd>,
    voice_out: Option<VoiceOutHandler>,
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
        if let Some(vo) = voice_out {
            c.set_voice_out(vo);
        }
        let draw_queue = Arc::new(std::sync::Mutex::new(Vec::<DrawAction>::new()));
        let dq = draw_queue.clone();
        c.set_draw_handler(Box::new(move |action| {
            if let Ok(mut q) = dq.lock() {
                q.push(action);
            }
            Ok(())
        }));
        let created = c.start(Duration::from_secs(5))?;
        emit(SessionEvent::Connected {
            brain: created.brain,
            voice_local: created.voice_local.unwrap_or(false),
        });
        if let Some(mem) = initial_memory
            && !mem.trim().is_empty()
        {
            let _ = c.send_memory(mem);
        }
        c.capture_once()?;
        c.send_text_ex(text, replay)?;
        let r = follow(&mut c, &cmds, &draw_queue, budget, emit);
        stopped = c.stopped();
        let _ = c.release_input();
        r
    })();
    emit(SessionEvent::Ended {
        error: if stopped { None } else { outcome.err() },
        stopped,
    });
}

/// Run a persistent interactive session (for Live mode, hold-to-talk voice,
/// answer insert, and sequential tasks) until `WorkerCmd::Shutdown` or disconnect.
#[allow(clippy::too_many_arguments)]
pub fn run_persistent<T: Transport>(
    cfg: ClientConfig,
    connect: impl FnOnce() -> Result<T, String>,
    backends: Backends,
    monitor: UserMonitor,
    initial_memory: Option<&str>,
    cmds: Receiver<WorkerCmd>,
    voice_out: Option<VoiceOutHandler>,
    draw_paused: Arc<AtomicBool>,
    emit: &mut dyn FnMut(SessionEvent),
) {
    let t = match connect() {
        Ok(t) => t,
        Err(e) => {
            emit(SessionEvent::Unreachable {
                note: unreachable_note(&e),
            });
            return;
        }
    };
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(monitor);
    if let Some(vo) = voice_out {
        c.set_voice_out(vo);
    }
    let draw_queue = Arc::new(std::sync::Mutex::new(Vec::<DrawAction>::new()));
    let dq = draw_queue.clone();
    let dp = draw_paused;
    c.set_draw_handler(Box::new(move |action| {
        if dp.load(Ordering::Relaxed) && !matches!(action, DrawAction::Clear) {
            return Err("draw_paused".into());
        }
        if let Ok(mut q) = dq.lock() {
            q.push(action);
        }
        Ok(())
    }));
    let created = match c.start(Duration::from_secs(5)) {
        Ok(cr) => cr,
        Err(e) => {
            emit(SessionEvent::Unreachable {
                note: unreachable_note(&e),
            });
            return;
        }
    };
    emit(SessionEvent::Connected {
        brain: created.brain,
        voice_local: created.voice_local.unwrap_or(false),
    });
    if let Some(mem) = initial_memory
        && !mem.trim().is_empty()
    {
        let _ = c.send_memory(mem);
    }

    let mut reported = c.results.len();
    let mut said = c.said.len();
    let mut task_active = false;
    let mut live_on = false;
    let mut listening_voice = false;
    let mut last_frame = Instant::now() - Duration::from_secs(10);

    loop {
        while let Ok(cmd) = cmds.try_recv() {
            match cmd {
                WorkerCmd::Submit { text, replay } => {
                    emit(SessionEvent::Submitted { text: text.clone() });
                    task_active = true;
                    let _ = c.capture_once();
                    last_frame = Instant::now();
                    if let Err(e) = c.send_text_ex(&text, replay) {
                        task_active = false;
                        emit(SessionEvent::Ended {
                            error: Some(e),
                            stopped: false,
                        });
                    }
                }
                WorkerCmd::ConfirmReply { id, approved } => {
                    let _ = c.reply_confirm(&id, approved);
                }
                WorkerCmd::AnswerInsert { text } => {
                    let _ = c.send_answer_insert(&text);
                }
                WorkerCmd::AudioChunk(pcm) => {
                    if !listening_voice && !live_on {
                        listening_voice = true;
                        let _ = c.capture_once();
                        last_frame = Instant::now();
                    }
                    let _ = c.send_audio(&pcm);
                }
                WorkerCmd::AudioEnd => {
                    listening_voice = false;
                    let _ = c.capture_once();
                    last_frame = Instant::now();
                    let _ = c.send_audio_end();
                }
                WorkerCmd::LiveStart { provider, speak } => {
                    live_on = true;
                    let _ = c.capture_once();
                    last_frame = Instant::now();
                    let _ = c.send_live_start(provider, speak);
                }
                WorkerCmd::LiveStop => {
                    live_on = false;
                    let _ = c.send_live_stop();
                }
                WorkerCmd::MemorySet(mem) => {
                    let _ = c.send_memory(&mem);
                }
                WorkerCmd::DrawEvent(ev) => {
                    let _ = c.send_draw_event(&ev);
                }
                WorkerCmd::Stop => {
                    let _ = c.release_input();
                    if live_on {
                        let _ = c.send_live_stop();
                    }
                    if task_active {
                        emit(SessionEvent::Ended {
                            error: None,
                            stopped: true,
                        });
                    }
                    return;
                }
                WorkerCmd::Shutdown => {
                    let _ = c.release_input();
                    if live_on {
                        let _ = c.send_live_stop();
                    }
                    return;
                }
            }
        }

        if let Err(e) = c.poll_user() {
            if task_active {
                emit(SessionEvent::Ended {
                    error: Some(e),
                    stopped: false,
                });
            }
            return;
        }
        if c.stopped() {
            if task_active {
                emit(SessionEvent::Ended {
                    error: None,
                    stopped: true,
                });
            }
            return;
        }
        let event = match c.pump(Duration::from_millis(50)) {
            Ok(ev) => ev,
            Err(e) => {
                if task_active {
                    emit(SessionEvent::Ended {
                        error: Some(e.clone()),
                        stopped: false,
                    });
                }
                emit(SessionEvent::Unreachable {
                    note: unreachable_note(&e),
                });
                return;
            }
        };
        if let Some(ev) = &event {
            if let BrainEvent::LiveState(ls) = ev {
                live_on = ls.on;
            }
            if let Some(res) = emit_brain_event(&c, ev, emit) {
                if task_active {
                    task_active = false;
                    emit(SessionEvent::Ended {
                        error: res.err(),
                        stopped: false,
                    });
                }
            }
        }
        flush_draws(&draw_queue, emit);
        flush_results(&c, &mut reported, &mut said, emit);
        if c.stopped() {
            if task_active {
                emit(SessionEvent::Ended {
                    error: None,
                    stopped: true,
                });
            }
            return;
        }
        if (task_active || live_on) && last_frame.elapsed() >= Duration::from_secs(1) {
            let _ = c.capture_once();
            last_frame = Instant::now();
        }
    }
}

/// Can the brain be reached? One `session.create`, then close.
pub fn check<T: Transport>(
    cfg: ClientConfig,
    connect: impl FnOnce() -> Result<T, String>,
    backends: Backends,
) -> SessionEvent {
    match connect().and_then(|t| Client::new(cfg, t, backends).start(Duration::from_secs(5))) {
        Ok(created) => SessionEvent::Connected {
            brain: created.brain,
            voice_local: created.voice_local.unwrap_or(false),
        },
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

fn flush_draws(draw_queue: &Arc<std::sync::Mutex<Vec<DrawAction>>>, emit: &mut dyn FnMut(SessionEvent)) {
    if let Ok(mut q) = draw_queue.lock() {
        for action in q.drain(..) {
            emit(SessionEvent::Draw(action));
        }
    }
}

fn flush_results<T: Transport>(
    c: &Client<T>,
    reported: &mut usize,
    said: &mut usize,
    emit: &mut dyn FnMut(SessionEvent),
) {
    for r in &c.results[*reported..] {
        emit(SessionEvent::Result {
            cmd_id: r.cmd_id.clone(),
            ok: r.ok,
            error: r.error.clone(),
        });
    }
    *reported = c.results.len();
    for s in &c.said[*said..] {
        emit(SessionEvent::Said { text: s.clone() });
    }
    *said = c.said.len();
}

/// Translate one decoded [`BrainEvent`] into [`SessionEvent`]s.
/// Returns `Some(Ok(()))` on task done, `Some(Err(...))` on task stopped.
fn emit_brain_event<T: Transport>(
    c: &Client<T>,
    event: &BrainEvent,
    emit: &mut dyn FnMut(SessionEvent),
) -> Option<Result<(), String>> {
    match event {
        BrainEvent::Label(l) => emit(SessionEvent::Label {
            label: l.label.clone(),
            detail: l.detail.clone(),
        }),
        BrainEvent::Commands(cmds) => {
            for cmd in &cmds.cmds {
                emit(SessionEvent::Planned {
                    cmd_id: cmd.cmd_id.clone(),
                    line: cmd.line.clone(),
                });
            }
        }
        BrainEvent::ConfirmRequest(r) => {
            if c.cfg.confirm == ConfirmPolicy::Ask && !c.stopped() {
                emit(SessionEvent::ConfirmRequested {
                    id: r.confirm_id.clone(),
                    summary: r.summary.clone(),
                    countdown_s: r.countdown_s,
                });
            } else {
                emit(SessionEvent::Confirm {
                    summary: r.summary.clone(),
                    approved: c.cfg.confirm == ConfirmPolicy::Approve && !c.stopped(),
                });
            }
        }
        BrainEvent::SafetyStarted(s) => {
            let target = s.target.as_ref().and_then(|t| {
                c.mapping_for(s.frame_seq)
                    .and_then(|m| m.to_global(t.x.round() as i64, t.y.round() as i64).ok())
            });
            emit(SessionEvent::SafetyStarted {
                cmd_id: s.cmd_id.clone(),
                target,
            });
        }
        BrainEvent::SafetyFinished(s) => {
            emit(SessionEvent::SafetyFinished {
                cmd_id: s.cmd_id.clone(),
                outcome: s.outcome.map(|o| format!("{o:?}").to_lowercase()),
                withdrawn: s.withdrawn.unwrap_or(false),
            });
        }
        BrainEvent::ClockReport(cr) => {
            emit(SessionEvent::Clock {
                cmd_id: cr.cmd_id.clone(),
                clocks: StepClocks {
                    obs: cr.obs,
                    net: cr.net,
                    inf: cr.inf,
                    line: cr.line,
                    disp: cr.disp,
                    app: cr.app,
                    fb: cr.fb,
                },
            });
        }
        BrainEvent::Error(e) => {
            emit(SessionEvent::BrainError {
                code: e.code.clone(),
                message: e.message.clone(),
            });
        }
        BrainEvent::LiveState(ls) => {
            emit(SessionEvent::LiveState {
                on: ls.on,
                provider: ls.provider.clone(),
                error: ls.error.clone(),
            });
        }
        BrainEvent::LiveTranscript(lt) => {
            emit(SessionEvent::LiveTranscript {
                user: matches!(lt.role, freefall_client_core::protocol::Speaker::User),
                text: lt.text.clone(),
                is_final: lt.is_final.unwrap_or(false),
            });
        }
        BrainEvent::LiveActivity(la) => {
            emit(SessionEvent::LiveActivity {
                user: matches!(la.who, freefall_client_core::protocol::Speaker::User),
                active: la.active,
                interrupted: la.interrupted.unwrap_or(false),
            });
        }
        BrainEvent::InkDraw(ink) => {
            emit(SessionEvent::InkDraw(ink.clone()));
        }
        BrainEvent::TaskUpdated(t) => {
            emit(SessionEvent::TaskUpdated {
                title: t.title.clone(),
                state: t.state.clone(),
                origin: t.origin.clone(),
            });
            match t.state.as_str() {
                "done" => return Some(Ok(())),
                "stopped" => return Some(Err("task stopped".to_string())),
                _ => {}
            }
        }
        _ => {}
    }
    None
}

/// Answer the brain until the task ends, reporting as it goes. Same loop as
/// the command line's: poll the user, pump, handle interactive commands,
/// refresh the frame each second.
fn follow<T: Transport>(
    c: &mut Client<T>,
    cmds: &Receiver<WorkerCmd>,
    draw_queue: &Arc<std::sync::Mutex<Vec<DrawAction>>>,
    budget: Duration,
    emit: &mut dyn FnMut(SessionEvent),
) -> Result<(), String> {
    let start = Instant::now();
    let mut last_frame = Duration::ZERO;
    let mut reported = c.results.len();
    let mut said = c.said.len();
    loop {
        while let Ok(cmd) = cmds.try_recv() {
            match cmd {
                WorkerCmd::ConfirmReply { id, approved } => {
                    c.reply_confirm(&id, approved)?;
                }
                WorkerCmd::DrawEvent(ev) => {
                    let _ = c.send_draw_event(&ev);
                }
                WorkerCmd::MemorySet(mem) => {
                    let _ = c.send_memory(&mem);
                }
                WorkerCmd::Stop | WorkerCmd::Shutdown => {
                    return Ok(());
                }
                _ => {}
            }
        }
        let remaining = budget.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err("timed out before the task ended".into());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(60)))?;
        let ended = event.as_ref().and_then(|ev| emit_brain_event(c, ev, emit));
        flush_draws(draw_queue, emit);
        flush_results(c, &mut reported, &mut said, emit);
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
        assert!(matches!(
            events.last(),
            Some(SessionEvent::Ended {
                error: None,
                stopped: false
            })
        ));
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
        assert!(matches!(
            events.last(),
            Some(SessionEvent::Ended {
                error: None,
                stopped: true
            })
        ));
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
