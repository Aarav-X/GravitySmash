//! Runs the existing `freefall-client-core` session for the app: one task at a
//! time, on its own thread, against the brain, with the OS backend (or the
//! fakes).
//!
//! Stop reuses the client's own kill path: it injects Esc twice into the
//! session's user-input monitor, so held input is released and the task ends
//! exactly as if the user had pressed Esc twice.
//!
//! Drive mode is shown in the UI but refused here: it needs the consent flow
//! (roadmap phase 5), as the headless clients refuse it.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args};
use freefall_client_core::safety::{UserEvent, UserEventKind};
use freefall_client_core::session::UserMonitor;
use serde::Serialize;

use crate::os::BackendFactory;

pub const MODES: [Mode; 4] = [Mode::DryRun, Mode::Background, Mode::Guide, Mode::Drive];
const MAX_LINES: usize = 500;
const MAX_TASKS: usize = 50;
const MAX_TEXT: usize = 4000;

/// A refusal with a stable code the UI translates; `detail` is English text
/// from the core, shown small under the translated line.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct AppError {
    pub code: &'static str,
    pub detail: Option<String>,
}

impl AppError {
    fn new(code: &'static str) -> Self {
        AppError { code, detail: None }
    }
    fn with(code: &'static str, detail: impl Into<String>) -> Self {
        AppError {
            code,
            detail: Some(detail.into()),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskState {
    Running,
    Done,
    Stopped,
    Failed,
}

#[derive(Debug, Clone, Serialize)]
pub struct TaskInfo {
    pub id: u64,
    pub text: String,
    pub mode: &'static str,
    pub state: TaskState,
    pub lines: Vec<String>,
    pub error: Option<String>,
}

/// Where task changes go (the Tauri shell emits them to the window).
pub trait EventSink: Send + Sync + 'static {
    fn task_changed(&self, task: &TaskInfo);
}

pub struct NullSink;
impl EventSink for NullSink {
    fn task_changed(&self, _: &TaskInfo) {}
}

#[derive(Debug, Clone)]
pub struct BridgeConfig {
    pub brain_url: String,
    /// Longest a task may run, in seconds.
    pub seconds: u64,
}

struct Shared {
    tasks: Vec<TaskInfo>,
    stop: Option<Arc<AtomicBool>>,
    next_id: u64,
}

#[derive(Clone)]
pub struct Bridge {
    cfg: BridgeConfig,
    factory: Arc<dyn BackendFactory>,
    sink: Arc<dyn EventSink>,
    shared: Arc<Mutex<Shared>>,
}

impl Bridge {
    pub fn new(cfg: BridgeConfig, factory: Arc<dyn BackendFactory>, sink: Arc<dyn EventSink>) -> Self {
        Bridge {
            cfg,
            factory,
            sink,
            shared: Arc::new(Mutex::new(Shared {
                tasks: Vec::new(),
                stop: None,
                next_id: 1,
            })),
        }
    }

    pub fn tasks(&self) -> Vec<TaskInfo> {
        self.shared.lock().unwrap().tasks.clone()
    }

    /// Start a task. Returns its id at once; progress arrives through the sink.
    pub fn ask(&self, text: &str, mode: &str) -> Result<u64, AppError> {
        let text = text.trim();
        if text.is_empty() {
            return Err(AppError::new("empty"));
        }
        if text.chars().count() > MAX_TEXT {
            return Err(AppError::with("generic", "request too long"));
        }
        let mode = Mode::parse(mode).ok_or_else(|| AppError::with("generic", "unknown mode"))?;
        if mode == Mode::Drive {
            return Err(AppError::new("drive_gated"));
        }
        let (id, stop) = {
            let mut s = self.shared.lock().unwrap();
            if s.stop.is_some() {
                return Err(AppError::new("busy"));
            }
            let id = s.next_id;
            s.next_id += 1;
            let stop = Arc::new(AtomicBool::new(false));
            s.stop = Some(stop.clone());
            s.tasks.push(TaskInfo {
                id,
                text: text.to_string(),
                mode: mode.as_str(),
                state: TaskState::Running,
                lines: Vec::new(),
                error: None,
            });
            if s.tasks.len() > MAX_TASKS {
                s.tasks.remove(0);
            }
            (id, stop)
        };
        self.emit(id);
        let this = self.clone();
        let text = text.to_string();
        std::thread::spawn(move || this.run(id, text, mode, stop));
        Ok(id)
    }

    /// Ask the running task to stop (Esc twice, as the client sees it).
    pub fn stop(&self, id: u64) -> bool {
        let s = self.shared.lock().unwrap();
        let running = s.tasks.iter().any(|t| t.id == id && t.state == TaskState::Running);
        match (&s.stop, running) {
            (Some(flag), true) => {
                flag.store(true, Ordering::SeqCst);
                true
            }
            _ => false,
        }
    }

    fn update(&self, id: u64, f: impl FnOnce(&mut TaskInfo)) {
        {
            let mut s = self.shared.lock().unwrap();
            if let Some(t) = s.tasks.iter_mut().find(|t| t.id == id) {
                f(t);
            }
        }
        self.emit(id);
    }

    fn emit(&self, id: u64) {
        let task = self.shared.lock().unwrap().tasks.iter().find(|t| t.id == id).cloned();
        if let Some(t) = task {
            self.sink.task_changed(&t);
        }
    }

    fn run(&self, id: u64, text: String, mode: Mode, stop: Arc<AtomicBool>) {
        let result = self.run_session(id, &text, mode, &stop);
        let stopped = stop.load(Ordering::SeqCst);
        self.update(id, |t| match (&result, stopped) {
            (_, true) => t.state = TaskState::Stopped,
            (Ok(()), _) => t.state = TaskState::Done,
            (Err(e), _) if e == "task stopped" => t.state = TaskState::Stopped,
            (Err(e), _) => {
                t.state = TaskState::Failed;
                t.error = Some(e.clone());
            }
        });
        self.shared.lock().unwrap().stop = None;
    }

    fn run_session(&self, id: u64, text: &str, mode: Mode, stop: &Arc<AtomicBool>) -> Result<(), String> {
        let mut prepared = self.factory.build(mode)?;
        prepared.hooks.user_events = with_stop(prepared.hooks.user_events, stop.clone());
        let args = Args {
            brain: self.cfg.brain_url.clone(),
            text: Some(text.to_string()),
            mode,
            private: None,
            fake: false,
            seconds: self.cfg.seconds,
        };
        let name = self.factory.client_name();
        let this = self.clone();
        runner::run_with_output(&name, &args, prepared.backends, prepared.hooks, move |line| {
            this.update(id, |t| {
                t.lines.push(line);
                if t.lines.len() > MAX_LINES {
                    t.lines.remove(0);
                }
            })
        })
    }
}

/// Wrap the OS monitor: once `stop` is set, report Esc twice (once).
fn with_stop(mut inner: UserMonitor, stop: Arc<AtomicBool>) -> UserMonitor {
    let mut sent = false;
    Box::new(move || {
        let mut events = inner();
        if stop.load(Ordering::SeqCst) && !sent {
            sent = true;
            for t in [0.0, 0.1] {
                events.push(UserEvent {
                    kind: UserEventKind::KeyDown { escape: true },
                    tag: 0,
                    t,
                });
            }
        }
        events
    })
}

/// How long the UI waits for a finished task in tests.
pub const TEST_WAIT: Duration = Duration::from_secs(30);

#[cfg(test)]
mod tests {
    use super::*;
    use crate::os::FakeFactory;
    use std::sync::Mutex as M;

    #[derive(Default)]
    struct Rec(M<Vec<TaskInfo>>);
    impl EventSink for Rec {
        fn task_changed(&self, t: &TaskInfo) {
            self.0.lock().unwrap().push(t.clone());
        }
    }

    fn bridge(url: &str) -> (Bridge, Arc<Rec>) {
        let rec = Arc::new(Rec::default());
        let b = Bridge::new(
            BridgeConfig {
                brain_url: url.into(),
                seconds: 5,
            },
            Arc::new(FakeFactory),
            rec.clone(),
        );
        (b, rec)
    }

    fn wait_not_running(b: &Bridge, id: u64) -> TaskInfo {
        let end = std::time::Instant::now() + TEST_WAIT;
        loop {
            let t = b.tasks().into_iter().find(|t| t.id == id).unwrap();
            if t.state != TaskState::Running || std::time::Instant::now() > end {
                return t;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn drive_is_shown_but_refused() {
        let (b, _) = bridge("ws://127.0.0.1:1/v1/session");
        assert_eq!(b.ask("do it", "drive").unwrap_err().code, "drive_gated");
        assert!(MODES.contains(&Mode::Drive), "still listed for the UI");
        assert!(b.tasks().is_empty());
    }

    #[test]
    fn bad_input_is_refused_before_any_session() {
        let (b, _) = bridge("ws://127.0.0.1:1/v1/session");
        assert_eq!(b.ask("   ", "dry-run").unwrap_err().code, "empty");
        assert_eq!(b.ask("x", "warp").unwrap_err().code, "generic");
        assert_eq!(b.ask(&"x".repeat(MAX_TEXT + 1), "dry-run").unwrap_err().code, "generic");
        assert!(b.tasks().is_empty());
    }

    #[test]
    fn a_task_with_no_brain_fails_with_the_reason_and_frees_the_slot() {
        // Port 1 on loopback: nothing listens.
        let (b, rec) = bridge("ws://127.0.0.1:1/v1/session");
        let id = b.ask("hello", "dry-run").unwrap();
        let t = wait_not_running(&b, id);
        assert_eq!(t.state, TaskState::Failed);
        assert!(t.error.unwrap().contains("cannot reach the brain"));
        assert!(rec.0.lock().unwrap().len() >= 2, "started and finished events");
        // The slot is free again.
        assert!(b.ask("again", "guide").is_ok());
    }

    #[test]
    fn a_non_loopback_brain_never_connects() {
        let (b, _) = bridge("ws://10.0.0.2:8765/v1/session");
        let id = b.ask("hello", "dry-run").unwrap();
        let t = wait_not_running(&b, id);
        assert_eq!(t.state, TaskState::Failed);
        assert!(t.error.unwrap().contains("loopback"));
    }

    #[test]
    fn stop_injects_esc_twice_once() {
        let stop = Arc::new(AtomicBool::new(false));
        let mut m = with_stop(Box::new(Vec::new), stop.clone());
        assert!(m().is_empty());
        stop.store(true, Ordering::SeqCst);
        let ev = m();
        assert_eq!(ev.len(), 2);
        assert!(
            ev.iter()
                .all(|e| matches!(e.kind, UserEventKind::KeyDown { escape: true }))
        );
        assert!(m().is_empty(), "only once");
    }

    #[test]
    fn stopping_an_unknown_or_finished_task_does_nothing() {
        let (b, _) = bridge("ws://127.0.0.1:1/v1/session");
        assert!(!b.stop(99));
        let id = b.ask("hello", "dry-run").unwrap();
        wait_not_running(&b, id);
        assert!(!b.stop(id));
    }
}
