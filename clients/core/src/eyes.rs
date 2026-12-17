//! Capture and the controls on a thread of their own (the Windows app).
//!
//! The session thread also sends the microphone, plays the agent's voice and
//! handles Stop, Esc twice and confirmations, so it must never wait for the
//! screen or for another app: a grab can wait seconds for its first frame and
//! UI Automation waits for an app that does not answer. This thread owns the
//! [`Capture`] and [`Accessibility`] backends and runs one job at a time; the
//! session ([`crate::session::Client`]) keeps at most one frame job in flight
//! and does every check and every send itself.
//!
//! The thread builds its own backends: the Windows ones hold COM and Direct3D
//! objects that cannot move between threads. It builds them again after
//! [`REBUILD_AFTER`] failed grabs in a row (a display driver reset leaves the
//! old Direct3D device useless). When the session ends it drops its side
//! without waiting; the thread finishes what it is doing, finds nobody to
//! answer, and drops its backends, which closes the capture sessions.

use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::backend::{Accessibility, AxAction, Capture, Frame};
use crate::plan::Mapping;
use crate::privacy::{self, AxNode, CapturePlan, CaptureScope, Refusal, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// The capture and accessibility backends of one session.
pub type Sight = (Box<dyn Capture>, Box<dyn Accessibility>);

/// Builds the backends on the eyes thread, first when it starts and again
/// after failures.
pub type BuildSight = Box<dyn FnMut() -> Result<Sight, String> + Send>;

/// Failed grabs in a row before the thread builds its backends again.
pub const REBUILD_AFTER: u32 = 3;

/// What a command that was stopped before it happened answers.
pub const INTERRUPTED: &str = "bad_command: interrupted by the user";

/// What one capture cycle saw.
pub(crate) enum Shot {
    /// The scope allows no frame now (Private mode: no window on screen).
    Refused(Refusal),
    Failed(String),
    Took {
        display: u32,
        plan: CapturePlan,
        frame: Frame,
        /// Session clock when the cycle started.
        captured: f64,
    },
}

/// One capture cycle: the live layout, the window list, the plan, the pixels.
pub(crate) fn shoot(capture: &mut dyn Capture, scope: &CaptureScope, clock: Instant) -> Shot {
    // Taken before anything is read: an input acknowledged before this
    // instant was posted before the layout, the windows and the pixels were.
    let captured = clock.elapsed().as_secs_f64();
    // Live layout first (#748): bounds, windows and input must agree with
    // the OS right now, not with startup coordinates.
    capture.refresh();
    let display = scope.display();
    let Some(bounds) = capture.display_bounds(display) else {
        return Shot::Failed("unknown display".into());
    };
    let windows = capture.windows();
    let plan = match privacy::plan_capture(scope, bounds, &windows) {
        Ok(p) => p,
        Err(why) => return Shot::Refused(why),
    };
    match capture.grab(display, &plan) {
        Ok(frame) => Shot::Took {
            display,
            plan,
            frame,
            captured,
        },
        Err(e) => Shot::Failed(e),
    }
}

/// An element command the session has matched to its table.
pub(crate) struct Act {
    pub target: TargetBinding,
    /// The newest frame: the element is read again in its pixels.
    pub map: Mapping,
    /// The element as the table listed it.
    pub listed: AxElement,
    pub n: u32,
    pub action: AxAction,
    pub mode: Mode,
}

/// Read the element again and act on it: it must still be there with the
/// same role, name and frame. `go` is asked right before acting: a stop
/// that came during the read means the action never happens. Returns
/// `observed`.
pub(crate) fn act(ax: &mut dyn Accessibility, a: &Act, go: &dyn Fn() -> bool) -> Result<Value, String> {
    let el = &a.listed;
    let tree = ax.tree(a.target, a.map.region, a.map.frame)?;
    let (now, _) = privacy::element_table(&tree, a.target, a.map.frame);
    let same = |e: &AxElement| {
        e.role == el.role
            && (
                e.title.as_ref(),
                e.label.as_ref(),
                e.placeholder.as_ref(),
                e.id.as_ref(),
            ) == (
                el.title.as_ref(),
                el.label.as_ref(),
                el.placeholder.as_ref(),
                el.id.as_ref(),
            )
            && (e.x - el.x).abs() <= 1
            && (e.y - el.y).abs() <= 1
            && (e.w - el.w).abs() <= 1
            && (e.h - el.h).abs() <= 1
    };
    let current = now.into_iter().find(same).ok_or("stale_target")?;
    if current.enabled == Some(false) && a.action != AxAction::Focus {
        return Err("element_disabled".into());
    }
    // Background mode must not steal foreground focus (#747): a Focus
    // action (or Press on a text field, which focuses) is refused
    // recoverably so the planner can use coordinates or ask for Drive.
    // Dry-run above already planned it without posting anything.
    if a.mode == Mode::Background
        && (matches!(a.action, AxAction::Focus)
            || (matches!(a.action, AxAction::Press)
                && matches!(current.role.as_str(), "field" | "combobox" | "document")))
    {
        return Err(
            "background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode"
                .into(),
        );
    }
    let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
    if a.mode == Mode::DryRun {
        let verb = match a.action {
            AxAction::Press => "press",
            AxAction::Focus => "focus",
            AxAction::Insert(_) => "insert",
        };
        return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{}", a.n)], "element": read_back }));
    }
    let via = ax.act_if(a.target, &current, &a.action, go)?;
    Ok(json!({ "via": via, "element": read_back }))
}

pub(crate) enum Job {
    /// A frame, then the target's tree for its table (Private mode).
    Frame {
        id: u64,
        scope: CaptureScope,
        clock: Instant,
    },
    /// The target's tree for `ax.query`.
    Tree {
        id: u64,
        target: TargetBinding,
        map: Mapping,
    },
    Act {
        id: u64,
        clock: Instant,
        /// [`Eyes::halt`] calls before it was sent.
        halts: u64,
        act: Box<Act>,
    },
}

pub(crate) enum Done {
    Frame {
        id: u64,
        shot: Shot,
    },
    /// Follows a frame that was taken, in Private mode.
    Table {
        id: u64,
        tree: Result<Vec<AxNode>, String>,
    },
    Tree {
        id: u64,
        tree: Result<Vec<AxNode>, String>,
    },
    Act {
        id: u64,
        /// Session clock when the action returned.
        at: f64,
        result: Result<Value, String>,
    },
}

/// What a job answers when it cannot run at all.
fn failed(job: &Job, why: &str) -> Done {
    let why = why.to_string();
    match job {
        Job::Frame { id, .. } => Done::Frame {
            id: *id,
            shot: Shot::Failed(why),
        },
        Job::Tree { id, .. } => Done::Tree {
            id: *id,
            tree: Err(why),
        },
        Job::Act { id, clock, .. } => Done::Act {
            id: *id,
            at: clock.elapsed().as_secs_f64(),
            result: Err(why),
        },
    }
}

/// The session's handle on the eyes thread.
pub struct Eyes {
    jobs: Sender<Job>,
    done: Receiver<Done>,
    /// Answers for jobs the thread could not take.
    lost: VecDeque<Done>,
    /// Cleared when the session lets go: the thread starts nothing new.
    wanted: Arc<AtomicBool>,
    /// Stops so far: an action sent before the last one never happens.
    halts: Arc<AtomicU64>,
    displays: Vec<DisplayInfo>,
    windows: Vec<WindowInfo>,
}

impl Eyes {
    /// Start the thread and wait, at most `timeout`, until it has built its
    /// backends. A thread that takes longer is left to finish by itself.
    pub fn spawn(build: BuildSight, timeout: Duration) -> Result<Eyes, String> {
        let (jobs, job_rx) = channel();
        let (done_tx, done) = channel();
        let (ready_tx, ready) = channel();
        let wanted = Arc::new(AtomicBool::new(true));
        let halts = Arc::new(AtomicU64::new(0));
        let (flag, stops) = (wanted.clone(), halts.clone());
        std::thread::Builder::new()
            .name("freefall-eyes".into())
            .spawn(move || work(build, job_rx, done_tx, ready_tx, flag, stops))
            .map_err(|e| format!("capture thread: {e}"))?;
        let (displays, windows) = match ready.recv_timeout(timeout) {
            Ok(r) => r?,
            Err(_) => {
                wanted.store(false, Ordering::Relaxed);
                return Err("capture did not start in time".into());
            }
        };
        Ok(Eyes {
            jobs,
            done,
            lost: VecDeque::new(),
            wanted,
            halts,
            displays,
            windows,
        })
    }

    /// The displays when the thread started (for `session.create`).
    pub fn displays(&self) -> &[DisplayInfo] {
        &self.displays
    }

    /// The top-level windows when the thread started (to pick the display
    /// that shows the shared app).
    pub fn windows(&self) -> &[WindowInfo] {
        &self.windows
    }

    /// Stops so far, for an [`Job::Act`] about to be sent.
    pub(crate) fn halts(&self) -> u64 {
        self.halts.load(Ordering::SeqCst)
    }

    /// Stop, takeover or the end of the task: an action already sent is not
    /// taken unless it has started.
    pub(crate) fn halt(&self) {
        self.halts.fetch_add(1, Ordering::SeqCst);
    }

    pub(crate) fn send(&mut self, job: Job) {
        if let Err(e) = self.jobs.send(job) {
            self.lost.push_back(failed(&e.0, "capture: the capture thread stopped"));
        }
    }

    pub(crate) fn poll(&mut self) -> Option<Done> {
        self.lost.pop_front().or_else(|| self.done.try_recv().ok())
    }
}

impl Drop for Eyes {
    /// The session is over (Stop, another mode or app, the brain lost, Quit):
    /// that counts as a halt, so an action still being prepared never happens.
    fn drop(&mut self) {
        self.wanted.store(false, Ordering::Relaxed);
        self.halt();
    }
}

/// A panicking backend answers with an error instead of ending the thread.
fn guarded<R>(f: impl FnOnce() -> R) -> Result<R, String> {
    catch_unwind(AssertUnwindSafe(f)).map_err(|_| "capture: a backend panicked".to_string())
}

type Ready = Sender<Result<(Vec<DisplayInfo>, Vec<WindowInfo>), String>>;

fn work(
    mut build: BuildSight,
    jobs: Receiver<Job>,
    done: Sender<Done>,
    ready: Ready,
    wanted: Arc<AtomicBool>,
    halts: Arc<AtomicU64>,
) {
    let first = guarded(&mut build).and_then(|r| r);
    let mut sight = match first {
        Ok((capture, ax)) => {
            let layout = guarded(|| (capture.displays(), capture.windows()));
            let ok = layout.is_ok();
            if ready.send(layout).is_err() || !ok {
                return;
            }
            Some((capture, ax))
        }
        Err(e) => {
            let _ = ready.send(Err(e));
            return;
        }
    };
    let mut failures = 0;
    while let Ok(job) = jobs.recv() {
        if !wanted.load(Ordering::Relaxed) {
            return;
        }
        if failures >= REBUILD_AFTER {
            // The old capture sessions close before the new device opens.
            sight = None;
            failures = 0;
        }
        if sight.is_none() {
            match guarded(&mut build).and_then(|r| r) {
                Ok(s) => sight = Some(s),
                Err(e) => {
                    if done.send(failed(&job, &e)).is_err() {
                        return;
                    }
                    continue;
                }
            }
        }
        let (capture, ax) = sight.as_mut().expect("built above");
        let mut broken = false;
        match job {
            Job::Frame { id, scope, clock } => {
                let shot = guarded(|| shoot(capture.as_mut(), &scope, clock)).unwrap_or_else(|e| {
                    broken = true;
                    Shot::Failed(e)
                });
                let table = match (&shot, scope.binding()) {
                    (Shot::Took { plan, frame, .. }, Some(target)) => Some((
                        target,
                        Mapping {
                            region: plan.region,
                            frame: [frame.width, frame.height],
                        },
                    )),
                    _ => None,
                };
                match shot {
                    Shot::Failed(_) => failures += 1,
                    Shot::Took { .. } => failures = 0,
                    Shot::Refused(_) => {}
                }
                if done.send(Done::Frame { id, shot }).is_err() {
                    return;
                }
                if let Some((target, map)) = table {
                    if !wanted.load(Ordering::Relaxed) {
                        return;
                    }
                    let tree = guarded(|| ax.tree(target, map.region, map.frame)).unwrap_or_else(|e| {
                        broken = true;
                        Err(e)
                    });
                    if done.send(Done::Table { id, tree }).is_err() {
                        return;
                    }
                }
            }
            Job::Tree { id, target, map } => {
                let tree = guarded(|| ax.tree(target, map.region, map.frame)).unwrap_or_else(|e| {
                    broken = true;
                    Err(e)
                });
                if done.send(Done::Tree { id, tree }).is_err() {
                    return;
                }
            }
            Job::Act {
                id,
                clock,
                halts: before,
                act: a,
            } => {
                let go = || halts.load(Ordering::SeqCst) == before;
                let result = guarded(|| act(ax.as_mut(), &a, &go)).unwrap_or_else(|e| {
                    broken = true;
                    Err(e)
                });
                let at = clock.elapsed().as_secs_f64();
                if done.send(Done::Act { id, at, result }).is_err() {
                    return;
                }
            }
        }
        if broken {
            sight = None;
        }
    }
}
