//! Fake OS backends: a fixture frame, a scripted accessibility tree, an input
//! recorder. They run on any OS and never touch the real screen, pointer or
//! keyboard, so the whole client is testable on a Mac.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::backend::{Accessibility, AxAction, Backends, Capture, Frame, Input};
use crate::eyes::BuildSight;
use crate::plan::{Held, PlannedEvent};
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// 1280x800 JPEG: white, a blue button-sized block in the middle.
pub const FIXTURE_JPEG: &[u8] = include_bytes!("../fixtures/frame.jpg");
pub const FIXTURE_SIZE: [u32; 2] = [1280, 800];

pub struct FakeCapture {
    pub display: DisplayInfo,
    pub windows: Vec<WindowInfo>,
    /// The owner the next frames report (Private mode). None = full screen.
    pub owner: Option<TargetBinding>,
    pub grabs: Rc<RefCell<u32>>,
}

impl FakeCapture {
    pub fn new() -> Self {
        FakeCapture {
            display: DisplayInfo {
                id: 1,
                width_pt: 1280.0,
                height_pt: 800.0,
                scale: 1.0,
                origin: [0.0, 0.0],
            },
            windows: Vec::new(),
            owner: None,
            grabs: Rc::new(RefCell::new(0)),
        }
    }
}

impl Default for FakeCapture {
    fn default() -> Self {
        Self::new()
    }
}

impl Capture for FakeCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        vec![self.display.clone()]
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == self.display.id).then_some([
            self.display.origin[0],
            self.display.origin[1],
            self.display.width_pt,
            self.display.height_pt,
        ])
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.windows.clone()
    }
    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        *self.grabs.borrow_mut() += 1;
        // The fixture stands in for whatever the plan allows; Private-mode
        // frames report the owner the test set.
        let owner = if plan.keep.is_some() { self.owner } else { None };
        Ok(Frame {
            jpeg: FIXTURE_JPEG.to_vec(),
            width: FIXTURE_SIZE[0],
            height: FIXTURE_SIZE[1],
            owner,
        })
    }
}

#[derive(Default)]
pub struct FakeAccessibility {
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub reads: Rc<RefCell<Vec<TargetBinding>>>,
}

impl Accessibility for FakeAccessibility {
    fn tree(&mut self, target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        Ok(self.tree.borrow().clone())
    }
    fn act(&mut self, _target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let name = element.title.clone().or(element.label.clone()).unwrap_or_default();
        self.acted.borrow_mut().push((name, action.clone()));
        Ok(match action {
            AxAction::Press => "ax-press",
            AxAction::Focus => "ax-focus",
            AxAction::Insert(_) => "ax-insert",
        })
    }
}

/// Records what would be posted and what the agent would hold. `fail_after`
/// makes the next post stop after that many events, like a SendInput call
/// that Windows cuts short; the fake then releases, as a real backend must.
#[derive(Default)]
pub struct FakeInput {
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    /// Every release, with what it let go of.
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
}

impl Input for FakeInput {
    fn name(&self) -> &'static str {
        "fake"
    }
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        assert!(
            !mode.posts_nothing(),
            "dry-run and guide must never reach an input backend"
        );
        let cut = self.fail_after.borrow_mut().take();
        for e in events.iter().take(cut.unwrap_or(usize::MAX)) {
            self.posted.borrow_mut().push((mode, e.clone()));
            self.held.borrow_mut().apply(e);
        }
        if cut.is_some_and(|n| n < events.len()) {
            self.release_all()?;
            return Err("input: blocked part way (fake)".into());
        }
        Ok(if mode == Mode::Background && target.is_some() {
            "pid-events"
        } else {
            "hid-events"
        })
    }
    fn held(&self) -> Vec<String> {
        self.held.borrow().names()
    }
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().release_events();
        self.release_with(ups)
    }
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().let_go_events();
        self.release_with(ups)
    }
}

impl FakeInput {
    fn release_with(&mut self, ups: Vec<PlannedEvent>) -> Result<Vec<String>, String> {
        let names = self.held.borrow().names();
        let mode = self.posted.borrow().last().map(|(m, _)| *m).unwrap_or(Mode::Drive);
        self.posted.borrow_mut().extend(ups.into_iter().map(|e| (mode, e)));
        self.held.borrow_mut().clear();
        self.released.borrow_mut().push(names.clone());
        Ok(names)
    }
}

#[derive(Default, Clone)]
pub struct FakeProbe {
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
}

impl ProcessProbe for FakeProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        self.alive.borrow().get(&pid).copied()
    }
}

/// Handles to inspect the fakes after they are boxed into `Backends`.
pub struct FakeHandles {
    pub grabs: Rc<RefCell<u32>>,
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub ax_reads: Rc<RefCell<Vec<TargetBinding>>>,
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
}

/// Fake backends. `target` makes the fake capture report frames from that
/// app instance and lists one window for it; it is also alive in the probe.
pub fn backends(target: Option<TargetBinding>) -> (Backends, FakeHandles) {
    let mut capture = FakeCapture::new();
    let probe = FakeProbe::default();
    if let Some(t) = target {
        capture.owner = Some(t);
        capture.windows.push(WindowInfo {
            owner: t,
            rect: [100.0, 100.0, 800.0, 500.0],
            on_screen: true,
        });
        probe.alive.borrow_mut().insert(t.pid, t.start_time);
    }
    let ax = FakeAccessibility::default();
    let input = FakeInput::default();
    let handles = FakeHandles {
        grabs: capture.grabs.clone(),
        tree: ax.tree.clone(),
        acted: ax.acted.clone(),
        ax_reads: ax.reads.clone(),
        posted: input.posted.clone(),
        held: input.held.clone(),
        released: input.released.clone(),
        fail_after: input.fail_after.clone(),
        alive: probe.alive.clone(),
    };
    (
        Backends {
            capture: Box::new(capture),
            ax: Box::new(ax),
            input: Box::new(input),
            probe: Box::new(probe),
        },
        handles,
    )
}

/// What a [`SharedSight`] did and will do, shared between the eyes thread
/// that owns its backends and the test.
#[derive(Default)]
pub struct SightState {
    pub windows: Vec<WindowInfo>,
    /// The owner the next frames report (Private mode). None = full screen.
    pub owner: Option<TargetBinding>,
    pub tree: Vec<AxNode>,
    /// When each grab started.
    pub grabs: Vec<Instant>,
    pub reads: u32,
    pub acted: Vec<(String, AxAction)>,
    /// The next this many grabs fail.
    pub fail_grabs: u32,
    /// The next this many tree reads fail.
    pub fail_trees: u32,
    /// Backends built, and backends dropped (capture and accessibility each).
    pub builds: u32,
    pub dropped: u32,
    /// Closed: every grab, tree read and act waits until it opens.
    pub closed: bool,
    /// Calls waiting at the closed gate now.
    pub waiting: u32,
    /// Tree reads alone wait while this is set (an app with many controls).
    pub hold_trees: bool,
    pub trees_waiting: u32,
    /// Acts alone wait while this is set, as a backend's own calls before
    /// the app is told to act do for a slow app; `go` is asked after it.
    pub hold_act: bool,
    pub act_waiting: u32,
}

/// Fake capture and accessibility backends that are built on the eyes
/// thread ([`crate::eyes::Eyes`]), with the fixture frame and a scripted
/// tree, and a gate that holds every grab, tree read and act until the test
/// opens it: an app that does not answer.
#[derive(Clone, Default)]
pub struct SharedSight(Arc<(Mutex<SightState>, Condvar)>);

impl SharedSight {
    /// `target` is the app instance the frames come from, with one window.
    pub fn new(target: Option<TargetBinding>) -> Self {
        let sight = SharedSight::default();
        if let Some(t) = target {
            let mut s = sight.state();
            s.owner = Some(t);
            s.windows.push(WindowInfo {
                owner: t,
                rect: [100.0, 100.0, 800.0, 500.0],
                on_screen: true,
            });
        }
        sight
    }

    pub fn state(&self) -> MutexGuard<'_, SightState> {
        self.0.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// What the eyes thread calls to build (and rebuild) its backends.
    pub fn build(&self) -> BuildSight {
        let sight = self.clone();
        Box::new(move || {
            sight.state().builds += 1;
            let capture: Box<dyn Capture> = Box::new(SharedCapture(sight.clone()));
            let ax: Box<dyn Accessibility> = Box::new(SharedAx(sight.clone()));
            Ok((capture, ax))
        })
    }

    pub fn close(&self) {
        self.state().closed = true;
    }

    pub fn open(&self) {
        self.state().closed = false;
        self.0.1.notify_all();
    }

    /// Wait until `f` holds, at most `timeout`. Returns whether it did.
    pub fn wait_for(&self, timeout: Duration, f: impl Fn(&SightState) -> bool) -> bool {
        let deadline = Instant::now() + timeout;
        let mut s = self.state();
        while !f(&s) {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            s = self.0.1.wait_timeout(s, left).unwrap_or_else(|e| e.into_inner()).0;
        }
        true
    }

    /// Hold tree reads, acts, both or neither (see [`SightState::hold_trees`]).
    pub fn hold(&self, trees: bool, act: bool) {
        let mut s = self.state();
        (s.hold_trees, s.hold_act) = (trees, act);
        drop(s);
        self.changed();
    }

    fn wait_while<'a>(
        &self,
        mut s: MutexGuard<'a, SightState>,
        held: impl Fn(&SightState) -> bool,
    ) -> MutexGuard<'a, SightState> {
        self.0.1.notify_all();
        while held(&s) {
            s = self.0.1.wait(s).unwrap_or_else(|e| e.into_inner());
        }
        self.0.1.notify_all();
        s
    }

    fn gate(&self) -> MutexGuard<'_, SightState> {
        let mut s = self.state();
        s.waiting += 1;
        self.0.1.notify_all();
        while s.closed {
            s = self.0.1.wait(s).unwrap_or_else(|e| e.into_inner());
        }
        s.waiting -= 1;
        self.0.1.notify_all();
        s
    }

    fn changed(&self) {
        self.0.1.notify_all();
    }
}

struct SharedCapture(SharedSight);

impl Capture for SharedCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        FakeCapture::new().displays()
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        FakeCapture::new().display_bounds(display)
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.0.state().windows.clone()
    }
    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let mut s = self.0.gate();
        s.grabs.push(Instant::now());
        let failed = s.fail_grabs > 0;
        s.fail_grabs = s.fail_grabs.saturating_sub(1);
        let owner = if plan.keep.is_some() { s.owner } else { None };
        drop(s);
        self.0.changed();
        if failed {
            return Err("capture: no frame (fake)".into());
        }
        Ok(Frame {
            jpeg: FIXTURE_JPEG.to_vec(),
            width: FIXTURE_SIZE[0],
            height: FIXTURE_SIZE[1],
            owner,
        })
    }
}

impl Drop for SharedCapture {
    fn drop(&mut self) {
        self.0.state().dropped += 1;
        self.0.changed();
    }
}

struct SharedAx(SharedSight);

impl Accessibility for SharedAx {
    fn tree(&mut self, _target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        let mut s = self.0.gate();
        s.trees_waiting += 1;
        s = self.0.wait_while(s, |s| s.hold_trees);
        s.trees_waiting -= 1;
        s.reads += 1;
        let failed = s.fail_trees > 0;
        s.fail_trees = s.fail_trees.saturating_sub(1);
        let tree = s.tree.clone();
        drop(s);
        self.0.changed();
        if failed {
            Err("uia: timed out (fake)".into())
        } else {
            Ok(tree)
        }
    }
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        self.act_if(target, element, action, &|| true)
    }
    /// As a real backend must: its own preparation first (`hold_act`), then
    /// a last look at `go` right before the app is told to act.
    fn act_if(
        &mut self,
        _target: TargetBinding,
        element: &AxElement,
        action: &AxAction,
        go: &dyn Fn() -> bool,
    ) -> Result<&'static str, String> {
        let mut s = self.0.gate();
        s.act_waiting += 1;
        s = self.0.wait_while(s, |s| s.hold_act);
        s.act_waiting -= 1;
        if !go() {
            drop(s);
            self.0.changed();
            return Err(crate::eyes::INTERRUPTED.into());
        }
        let name = element.title.clone().or(element.label.clone()).unwrap_or_default();
        s.acted.push((name, action.clone()));
        drop(s);
        self.0.changed();
        Ok(match action {
            AxAction::Press => "ax-press",
            AxAction::Focus => "ax-focus",
            AxAction::Insert(_) => "ax-insert",
        })
    }
}

impl Drop for SharedAx {
    fn drop(&mut self) {
        self.0.state().dropped += 1;
        self.0.changed();
    }
}
