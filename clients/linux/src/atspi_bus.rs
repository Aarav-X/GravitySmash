//! AT-SPI over D-Bus: the bound target's accessible tree, element actions and
//! Background-mode input. X11 and Wayland.
//!
//! Only the application whose D-Bus connection pid and /proc start time are
//! the bound target is walked. No other application's tree is read. Password
//! text is never read and nothing under it is walked. Nothing here moves the
//! user's pointer: clicks are hit tests plus Action.DoAction, text goes
//! through EditableText, and keys go through the DeviceEventController only
//! while the target holds the focus.
//!
//! Coordinates. On X11, Component.GetExtents(screen) gives global points. On
//! Wayland a client does not know where its window is, so GTK reports screen
//! extents relative to its window (the top-level is at 0,0). When a top-level
//! looks like that, the walk reads window coordinates instead and puts the
//! window's top-left at the captured region's top-left (the ScreenCast window
//! source shows that one window). See [`screen_extents_usable`].
//!
//! Seen under headless GNOME Shell 50 on Wayland with GTK 3: screen and
//! window extents are equal, the frame is at 0,0, and the frame's extents
//! include the client-side shadow (a 320x200 window reads 372x289, its header
//! bar at 26,23). A window stream that crops the shadow away shifts every
//! rect by the shadow width; the element match in `act` tolerates small
//! shifts, but rects in the table carry it.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Accessibility, AxAction, Input};
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{AxNode, ProcessProbe, TargetBinding};
use freefall_client_core::protocol::{AxElement, Mode};
use zbus::blocking::Connection;
use zbus::export::serde::Serialize;
use zbus::zvariant::{DynamicDeserialize, DynamicType, OwnedObjectPath, OwnedValue};

use crate::atspi::{self, Accessible};
use crate::proc::ProcProbe;

const REGISTRY: &str = "org.a11y.atspi.Registry";
const ROOT_PATH: &str = "/org/a11y/atspi/accessible/root";
const NULL_PATH: &str = "/org/a11y/atspi/null";
const DEC_PATH: &str = "/org/a11y/atspi/registry/deviceeventcontroller";
const I_ACC: &str = "org.a11y.atspi.Accessible";
const I_COMP: &str = "org.a11y.atspi.Component";
const I_TEXT: &str = "org.a11y.atspi.Text";
const I_EDIT: &str = "org.a11y.atspi.EditableText";
const I_ACTION: &str = "org.a11y.atspi.Action";
const I_DEC: &str = "org.a11y.atspi.DeviceEventController";

/// Walk limits, so a big application stays fast.
pub const MAX_NODES: usize = 1500;
pub const MAX_DEPTH: usize = 48;
pub const MAX_CHILDREN: i32 = 256;
pub const WALK_BUDGET: Duration = Duration::from_millis(300);
/// Longest text read from one field.
const MAX_TEXT: i32 = 500;

const COORD_SCREEN: u32 = 0;
const COORD_WINDOW: u32 = 1;

// AtspiStateType bits (GetState returns them as two u32 words).
const STATE_ACTIVE: u32 = 1;
const STATE_ENABLED: u32 = 8;
const STATE_FOCUSED: u32 = 12;
const STATE_SENSITIVE: u32 = 24;
const STATE_SHOWING: u32 = 25;

// DeviceEventController synth types.
const KEY_SYM: u32 = 3;
const LOCK_MODIFIERS: u32 = 5;
const UNLOCK_MODIFIERS: u32 = 6;

/// One accessible object: its owner's bus name and its path.
type Obj = (String, OwnedObjectPath);

// ---------------------------------------------------------------- pure logic

/// True when `state` (GetState words) holds `bit`.
pub fn has_state(state: &[u32], bit: u32) -> bool {
    state.get((bit / 32) as usize).is_some_and(|w| w & (1 << (bit % 32)) != 0)
}

/// Whether a top-level's screen extents are real global points. Empty
/// extents, or a top-level at exactly 0,0 on Wayland (GTK on Wayland reports
/// window-relative "screen" extents), are not.
pub fn screen_extents_usable(top: [i32; 4], wayland: bool) -> bool {
    top[2] > 0 && top[3] > 0 && !(wayland && top[0] == 0 && top[1] == 0)
}

/// A rect in global points to pixels of the frame that shows `region` at
/// `frame` size.
pub fn to_frame(global: [f64; 4], region: [f64; 4], frame: [u32; 2]) -> [i64; 4] {
    let sx = if region[2] > 0.0 { frame[0] as f64 / region[2] } else { 1.0 };
    let sy = if region[3] > 0.0 { frame[1] as f64 / region[3] } else { 1.0 };
    [
        ((global[0] - region[0]) * sx).round() as i64,
        ((global[1] - region[1]) * sy).round() as i64,
        (global[2] * sx).round() as i64,
        (global[3] * sy).round() as i64,
    ]
}

/// The action to run for a press: "click", "press" or "activate" (in that
/// order), else the first one. None when there are no actions.
pub fn choose_action(names: &[String]) -> Option<usize> {
    for want in ["click", "press", "activate"] {
        if let Some(i) = names.iter().position(|n| n.eq_ignore_ascii_case(want)) {
            return Some(i);
        }
    }
    (!names.is_empty()).then_some(0)
}

/// Overlap of two rects as a share of their union (0 to 1).
pub fn overlap(a: [i64; 4], b: [i64; 4]) -> f64 {
    let w = (a[0] + a[2]).min(b[0] + b[2]) - a[0].max(b[0]);
    let h = (a[1] + a[3]).min(b[1] + b[3]) - a[1].max(b[1]);
    if w <= 0 || h <= 0 {
        return if a == b { 1.0 } else { 0.0 };
    }
    let inter = (w * h) as f64;
    let union = (a[2] * a[3] + b[2] * b[3]) as f64 - inter;
    if union <= 0.0 { 1.0 } else { inter / union }
}

/// The fields of a walked node that an element is matched on.
#[derive(Debug, Clone, PartialEq)]
pub struct Candidate {
    pub role: String,
    pub title: Option<String>,
    pub label: Option<String>,
    pub rect: [i64; 4],
}

/// The candidate that is the element: same role, title and label, and the
/// rect that overlaps most (at least half). None when nothing matches.
pub fn pick_match(el: &AxElement, cands: &[Candidate]) -> Option<usize> {
    let rect = [el.x, el.y, el.w, el.h];
    cands
        .iter()
        .enumerate()
        .filter(|(_, c)| c.role == el.role && c.title == el.title && c.label == el.label)
        .map(|(i, c)| (i, overlap(rect, c.rect)))
        .filter(|(_, o)| *o >= 0.5)
        .max_by(|a, b| a.1.total_cmp(&b.1))
        .map(|(i, _)| i)
}

/// X keysym for a key name (lower case, as `lines` gives it).
pub fn keysym(key: &str) -> Option<u32> {
    const NAMED: &[(&str, u32)] = &[
        ("delete", 0xff08), ("backspace", 0xff08), ("tab", 0xff09), ("return", 0xff0d), ("enter", 0xff0d),
        ("escape", 0xff1b), ("esc", 0xff1b), ("space", 0x20), ("home", 0xff50), ("left", 0xff51),
        ("up", 0xff52), ("right", 0xff53), ("down", 0xff54), ("pageup", 0xff55), ("pagedown", 0xff56),
        ("end", 0xff57), ("insert", 0xff63), ("forwarddelete", 0xffff), ("capslock", 0xffe5),
    ];
    let k = key.to_ascii_lowercase();
    if let Some((_, s)) = NAMED.iter().find(|(n, _)| *n == k) {
        return Some(*s);
    }
    if let Some(n) = k.strip_prefix('f').and_then(|n| n.parse::<u32>().ok())
        && (1..=24).contains(&n)
    {
        return Some(0xffbe + n - 1);
    }
    let mut chars = k.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) if c.is_ascii_graphic() => Some(c as u32),
        _ => None,
    }
}

/// X modifier mask for a modifier key name.
pub fn modifier_mask(key: &str) -> Option<u32> {
    match key {
        "shift" | "rightshift" => Some(1),
        "ctrl" | "control" | "rightcontrol" => Some(4),
        "alt" | "option" | "rightoption" => Some(8),
        "cmd" | "win" | "super" | "meta" | "rightcmd" => Some(64),
        _ => None,
    }
}

/// DeviceEventController calls (keycode, synth type) for key events:
/// modifiers lock and unlock, other keys press and release on key down.
pub fn key_calls(events: &[PlannedEvent]) -> Result<Vec<(i32, u32)>, String> {
    let mut out = Vec::new();
    for e in events {
        match e {
            PlannedEvent::KeyDown { key } => match modifier_mask(key) {
                Some(m) => out.push((m as i32, LOCK_MODIFIERS)),
                None => out.push((keysym(key).ok_or(format!("bad_command: unknown key {key}"))? as i32, KEY_SYM)),
            },
            PlannedEvent::KeyUp { key } => {
                if let Some(m) = modifier_mask(key) {
                    out.push((m as i32, UNLOCK_MODIFIERS));
                }
            }
            _ => {}
        }
    }
    Ok(out)
}

/// One step of Background-mode input.
#[derive(Debug, Clone, PartialEq)]
pub enum Step {
    /// Left click (press and release at one point) in global points.
    Click { x: f64, y: f64 },
    Text(String),
    /// A run of key events.
    Keys(Vec<PlannedEvent>),
    Sleep(u64),
}

/// Turn planned events into Background-mode steps, or say why they cannot
/// go without the pointer.
pub fn background_steps(events: &[PlannedEvent]) -> Result<Vec<Step>, String> {
    let mut steps = Vec::new();
    let mut at: Option<(f64, f64)> = None;
    let mut down: Option<(f64, f64)> = None;
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => {
                if down.is_some() {
                    return Err("bad_command: a drag needs drive mode; at-spi acts without the pointer".into());
                }
                at = Some((*x, *y));
            }
            PlannedEvent::MouseDown { button: Button::Left } => {
                down = Some(at.ok_or("bad_command: click without a point")?);
            }
            PlannedEvent::MouseUp { button: Button::Left } => {
                let (x, y) = down.take().ok_or("bad_command: mouse up without mouse down")?;
                steps.push(Step::Click { x, y });
            }
            PlannedEvent::MouseDown { .. } | PlannedEvent::MouseUp { .. } => {
                return Err("bad_command: only left clicks work in background mode on at-spi".into());
            }
            PlannedEvent::Scroll { .. } => {
                return Err("bad_command: scroll needs drive mode; at-spi has no pointer-free scroll".into());
            }
            PlannedEvent::Unicode { text } => steps.push(Step::Text(text.clone())),
            PlannedEvent::KeyDown { .. } | PlannedEvent::KeyUp { .. } => match steps.last_mut() {
                Some(Step::Keys(k)) => k.push(e.clone()),
                _ => steps.push(Step::Keys(vec![e.clone()])),
            },
            PlannedEvent::Sleep { ms } => steps.push(Step::Sleep(*ms)),
        }
    }
    if down.is_some() {
        return Err("bad_command: mouse down without mouse up needs drive mode".into());
    }
    Ok(steps)
}

// ---------------------------------------------------------------- D-Bus

/// A connection to the accessibility bus.
struct Bus {
    conn: Connection,
}

fn err(e: impl std::fmt::Display) -> String {
    format!("at-spi: {e}")
}

impl Bus {
    /// The a11y bus address from `org.a11y.Bus` on the session bus.
    fn open() -> Result<Bus, String> {
        let session = Connection::session().map_err(err)?;
        let reply = session
            .call_method(Some("org.a11y.Bus"), "/org/a11y/bus", Some("org.a11y.Bus"), "GetAddress", &())
            .map_err(err)?;
        let address: String = reply.body().deserialize().map_err(err)?;
        let conn = zbus::blocking::connection::Builder::address(address.as_str())
            .map_err(err)?
            .method_timeout(Duration::from_secs(2))
            .build()
            .map_err(err)?;
        Ok(Bus { conn })
    }

    fn call<B, R>(&self, dest: &str, path: &str, iface: &str, method: &str, body: &B) -> Result<R, String>
    where
        B: Serialize + DynamicType,
        R: for<'d> DynamicDeserialize<'d>,
    {
        let reply = self.conn.call_method(Some(dest), path, Some(iface), method, body).map_err(err)?;
        reply.body().deserialize::<R>().map_err(err)
    }

    fn on<B, R>(&self, obj: &Obj, iface: &str, method: &str, body: &B) -> Result<R, String>
    where
        B: Serialize + DynamicType,
        R: for<'d> DynamicDeserialize<'d>,
    {
        self.call(&obj.0, obj.1.as_str(), iface, method, body)
    }

    fn prop<R: TryFrom<OwnedValue>>(&self, obj: &Obj, iface: &str, name: &str) -> Result<R, String> {
        let v: OwnedValue = self.on(obj, "org.freedesktop.DBus.Properties", "Get", &(iface, name))?;
        R::try_from(v).map_err(|_| format!("at-spi: property {name} has another type"))
    }

    fn pid_of(&self, bus_name: &str) -> Option<u32> {
        self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixProcessID", &(bus_name,))
            .ok()
    }

    /// Applications under the registry root.
    fn apps(&self) -> Result<Vec<Obj>, String> {
        self.call(REGISTRY, ROOT_PATH, I_ACC, "GetChildren", &())
    }

    /// The application of the bound target: pid and start time both match.
    fn bound_app(&self, target: TargetBinding) -> Result<Obj, String> {
        if ProcProbe.start_time(target.pid) != Some(target.start_time) {
            return Err("no_target_app: the target exited or its pid was reused".into());
        }
        for app in self.apps()? {
            if self.pid_of(&app.0) == Some(target.pid) {
                return Ok(app);
            }
        }
        Err("no_target_app: the target has no AT-SPI application (accessibility off, or it exited)".into())
    }

    fn children(&self, obj: &Obj) -> Vec<Obj> {
        let count: i32 = self.prop(obj, I_ACC, "ChildCount").unwrap_or(0);
        if count <= 0 {
            return Vec::new();
        }
        if count <= MAX_CHILDREN {
            return self.on(obj, I_ACC, "GetChildren", &()).unwrap_or_default();
        }
        (0..MAX_CHILDREN).filter_map(|i| self.on(obj, I_ACC, "GetChildAtIndex", &(i,)).ok()).collect()
    }

    fn state(&self, obj: &Obj) -> Vec<u32> {
        self.on(obj, I_ACC, "GetState", &()).unwrap_or_default()
    }

    fn extents(&self, obj: &Obj, coord: u32) -> Option<[i32; 4]> {
        let (x, y, w, h): (i32, i32, i32, i32) = self.on(obj, I_COMP, "GetExtents", &(coord,)).ok()?;
        // GTK gives i32::MIN for an unallocated widget, and -1 for none.
        (x != i32::MIN && y != i32::MIN && w >= 0 && h >= 0).then_some([x, y, w, h])
    }

    fn action_names(&self, obj: &Obj) -> Vec<String> {
        let actions: Vec<(String, String, String)> = self.on(obj, I_ACTION, "GetActions", &()).unwrap_or_default();
        actions.into_iter().map(|a| a.0).collect()
    }

    fn press(&self, obj: &Obj) -> Result<(), String> {
        let i = choose_action(&self.action_names(obj)).ok_or("element_not_actionable: no AT-SPI action")?;
        let done: bool = self.on(obj, I_ACTION, "DoAction", &(i as i32,))?;
        if done { Ok(()) } else { Err("element_not_actionable: DoAction refused".into()) }
    }

    /// Set the contents of an empty field, else insert at the caret when the
    /// field has the focus, or at the end when it does not (an unfocused
    /// GTK entry keeps its caret at 0 after its text is set).
    fn insert(&self, obj: &Obj, text: &str, at_caret: bool) -> Result<&'static str, String> {
        let count: i32 = self.prop(obj, I_TEXT, "CharacterCount").unwrap_or(0);
        if count == 0 {
            let done: bool = self.on(obj, I_EDIT, "SetTextContents", &(text,))?;
            return if done { Ok("ax-value") } else { Err("element_not_editable: SetTextContents refused".into()) };
        }
        let caret: i32 = if at_caret { self.prop(obj, I_TEXT, "CaretOffset").unwrap_or(count) } else { count };
        let at = if (0..=count).contains(&caret) { caret } else { count };
        // GTK reads the length as bytes of UTF-8.
        let done: bool = self.on(obj, I_EDIT, "InsertText", &(at, text, text.len() as i32))?;
        if done { Ok("ax-insert") } else { Err("element_not_editable: InsertText refused".into()) }
    }
}

/// How a walk maps extents to frame pixels.
#[derive(Debug, Clone, Copy)]
struct View {
    region: [f64; 4],
    frame: [u32; 2],
}

/// One walked accessible with what is needed to act on it.
struct Walked {
    obj: Obj,
    acc: Accessible,
    secure: bool,
    focused: bool,
    ifaces: Vec<String>,
    children: Vec<Walked>,
}

struct Walk<'a> {
    bus: &'a Bus,
    view: View,
    wayland: bool,
    nodes: usize,
    deadline: Instant,
}

impl Walk<'_> {
    fn out_of_budget(&self) -> bool {
        self.nodes >= MAX_NODES || Instant::now() >= self.deadline
    }

    /// The application's showing top-levels and everything showing under them.
    fn app(&mut self, app: &Obj) -> Vec<Walked> {
        let mut out = Vec::new();
        for top in self.bus.children(app) {
            if self.out_of_budget() {
                break;
            }
            let screen = self.bus.extents(&top, COORD_SCREEN).unwrap_or_default();
            let (coord, origin) = if screen_extents_usable(screen, self.wayland) {
                (COORD_SCREEN, [0.0, 0.0])
            } else {
                (COORD_WINDOW, [self.view.region[0], self.view.region[1]])
            };
            if let Some(w) = self.node(top, 0, coord, origin) {
                out.push(w);
            }
        }
        out
    }

    fn node(&mut self, obj: Obj, depth: usize, coord: u32, origin: [f64; 2]) -> Option<Walked> {
        if self.out_of_budget() {
            return None;
        }
        let state = self.bus.state(&obj);
        if !has_state(&state, STATE_SHOWING) {
            return None; // the whole subtree
        }
        self.nodes += 1;
        let bus = self.bus;
        let role_name: String = bus.on(&obj, I_ACC, "GetRoleName", &()).unwrap_or_default();
        let (role, secure) = atspi::role(&role_name);
        let ifaces: Vec<String> = bus.on(&obj, I_ACC, "GetInterfaces", &()).unwrap_or_default();
        let has = |i: &str| ifaces.iter().any(|x| x == i);
        let rect = if has(I_COMP) {
            bus.extents(&obj, coord).map_or([0; 4], |e| {
                let g = [origin[0] + e[0] as f64, origin[1] + e[1] as f64, e[2] as f64, e[3] as f64];
                to_frame(g, self.view.region, self.view.frame)
            })
        } else {
            [0; 4]
        };
        let name: String = bus.prop(&obj, I_ACC, "Name").unwrap_or_default();
        let description: String = bus.prop(&obj, I_ACC, "Description").unwrap_or_default();
        // Never read protected text. Read a field's text, and a text node's
        // only when it has no name.
        let wants_text =
            !secure && has(I_TEXT) && (role == "field" || role == "combobox" || (role == "text" && name.is_empty()));
        let text = wants_text
            .then(|| {
                let n: i32 = bus.prop(&obj, I_TEXT, "CharacterCount").ok()?;
                bus.on::<_, String>(&obj, I_TEXT, "GetText", &(0i32, n.min(MAX_TEXT))).ok()
            })
            .flatten();
        let mut children = Vec::new();
        if !secure && depth < MAX_DEPTH {
            for c in bus.children(&obj) {
                if let Some(w) = self.node(c, depth + 1, coord, origin) {
                    children.push(w);
                }
                if self.out_of_budget() {
                    break;
                }
            }
        }
        let acc = Accessible {
            role_name,
            name,
            description,
            text,
            enabled: has_state(&state, STATE_ENABLED) || has_state(&state, STATE_SENSITIVE),
            rect,
            children: Vec::new(),
        };
        Some(Walked { obj, acc, secure, focused: has_state(&state, STATE_FOCUSED), ifaces, children })
    }
}

impl Walked {
    fn accessible(&self) -> Accessible {
        let mut a = self.acc.clone();
        a.children = self.children.iter().map(Walked::accessible).collect();
        a
    }

    fn flatten<'a>(&'a self, out: &mut Vec<&'a Walked>) {
        out.push(self);
        for c in &self.children {
            c.flatten(out);
        }
    }

    fn has(&self, iface: &str) -> bool {
        self.ifaces.iter().any(|i| i == iface)
    }
}

fn wayland_session() -> bool {
    std::env::var("XDG_SESSION_TYPE").is_ok_and(|s| s == "wayland") || std::env::var_os("WAYLAND_DISPLAY").is_some()
}

fn walk_app(bus: &Bus, app: &Obj, view: View) -> Vec<Walked> {
    let mut w = Walk { bus, view, wayland: wayland_session(), nodes: 0, deadline: Instant::now() + WALK_BUDGET };
    w.app(app)
}

/// The last frame mapping, shared by the tree reader and the input backend.
type Shared = Arc<Mutex<Option<View>>>;

fn last_view(shared: &Shared) -> Option<View> {
    *shared.lock().unwrap_or_else(|e| e.into_inner())
}

// ---------------------------------------------------------------- Accessibility

/// The bound target's accessibility over AT-SPI.
pub struct AtspiBackend {
    bus: Arc<Bus>,
    shared: Shared,
}

impl AtspiBackend {
    pub fn connect() -> Result<Self, String> {
        Ok(AtspiBackend { bus: Arc::new(Bus::open()?), shared: Shared::default() })
    }

    /// Background-mode input on the same bus, sharing the last frame mapping
    /// (Wayland hit tests need it).
    pub fn input(&self) -> AtspiInput {
        AtspiInput { bus: self.bus.clone(), shared: self.shared.clone() }
    }
}

impl Accessibility for AtspiBackend {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        let view = View { region, frame };
        *self.shared.lock().unwrap_or_else(|e| e.into_inner()) = Some(view);
        let app = self.bus.bound_app(target)?;
        Ok(walk_app(&self.bus, &app, view).iter().map(|w| atspi::to_ax(&w.accessible(), target)).collect())
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let view = last_view(&self.shared).ok_or("no_frame_mapping")?;
        let app = self.bus.bound_app(target)?;
        let roots = walk_app(&self.bus, &app, view);
        let mut flat = Vec::new();
        roots.iter().for_each(|r| r.flatten(&mut flat));
        let some = |s: &str| (!s.trim().is_empty()).then(|| s.to_string());
        let cands: Vec<Candidate> = flat
            .iter()
            .map(|w| Candidate {
                role: atspi::role(&w.acc.role_name).0.to_string(),
                title: some(&w.acc.name),
                label: some(&w.acc.description),
                rect: w.acc.rect,
            })
            .collect();
        let hit = flat[pick_match(element, &cands).ok_or("stale_target")?];
        if hit.secure {
            return Err("secure_field: protected text is never acted on".into());
        }
        match action {
            AxAction::Press => self.bus.press(&hit.obj).map(|_| "ax-press"),
            AxAction::Focus => {
                let done: bool = self.bus.on(&hit.obj, I_COMP, "GrabFocus", &())?;
                if done { Ok("ax-focus") } else { Err("element_not_focusable: GrabFocus refused".into()) }
            }
            AxAction::Insert(text) => {
                if !hit.has(I_EDIT) {
                    return Err("element_not_editable: no EditableText".into());
                }
                self.bus.insert(&hit.obj, text, hit.focused)
            }
        }
    }
}

// ---------------------------------------------------------------- Input

/// Background-mode input over AT-SPI: no pointer, and keys only while the
/// target holds the focus. Drive mode goes to another backend.
pub struct AtspiInput {
    bus: Arc<Bus>,
    shared: Shared,
}

impl AtspiInput {
    /// A connection of its own. Prefer [`AtspiBackend::input`], which shares
    /// the frame mapping that Wayland hit tests need.
    pub fn connect() -> Result<Self, String> {
        Ok(AtspiInput { bus: Arc::new(Bus::open()?), shared: Shared::default() })
    }

    /// Hit test inside the target's top-levels, then press the deepest
    /// actionable accessible on the path.
    fn click(&self, app: &Obj, x: f64, y: f64) -> Result<(), String> {
        let bus = &self.bus;
        let wayland = wayland_session();
        for top in bus.children(app) {
            if !has_state(&bus.state(&top), STATE_SHOWING) {
                continue;
            }
            let screen = bus.extents(&top, COORD_SCREEN).unwrap_or_default();
            let (coord, px, py) = if screen_extents_usable(screen, wayland) {
                (COORD_SCREEN, x, y)
            } else {
                let r = last_view(&self.shared).ok_or("no_frame_mapping")?.region;
                (COORD_WINDOW, x - r[0], y - r[1])
            };
            let (px, py) = (px.floor() as i32, py.floor() as i32);
            let ext = bus.extents(&top, coord).unwrap_or_default();
            if !(px >= ext[0] && py >= ext[1] && px < ext[0] + ext[2] && py < ext[1] + ext[3]) {
                continue;
            }
            let mut cur = top.clone();
            let mut actionable: Option<Obj> = None;
            for _ in 0..MAX_DEPTH {
                let role: String = bus.on(&cur, I_ACC, "GetRoleName", &()).unwrap_or_default();
                if atspi::role(&role).1 {
                    return Err("secure_field: the point is on protected text".into());
                }
                let ifaces: Vec<String> = bus.on(&cur, I_ACC, "GetInterfaces", &()).unwrap_or_default();
                if ifaces.iter().any(|i| i == I_ACTION) && !bus.action_names(&cur).is_empty() {
                    actionable = Some(cur.clone());
                }
                if !ifaces.iter().any(|i| i == I_COMP) {
                    break;
                }
                let Ok(next) = bus.on::<_, Obj>(&cur, I_COMP, "GetAccessibleAtPoint", &(px, py, coord)) else { break };
                if next.1.as_str() == NULL_PATH || next.0.is_empty() || next == cur {
                    break;
                }
                cur = next;
            }
            let hit = actionable.ok_or("element_not_actionable: nothing to press at that point")?;
            return bus.press(&hit);
        }
        Err("bad_command: the point is not on the target's window".into())
    }

    /// The target's focused accessible, when one of its top-levels is active.
    fn focused(&self, app: &Obj) -> Option<Walked> {
        if !self.bus.children(app).iter().any(|t| has_state(&self.bus.state(t), STATE_ACTIVE)) {
            return None;
        }
        let view = last_view(&self.shared).unwrap_or(View { region: [0.0, 0.0, 1.0, 1.0], frame: [1, 1] });
        fn find(w: Walked) -> Option<Walked> {
            if w.focused {
                return Some(w);
            }
            w.children.into_iter().find_map(find)
        }
        walk_app(&self.bus, app, view).into_iter().find_map(find)
    }
}

impl Input for AtspiInput {
    fn name(&self) -> &'static str {
        "at-spi"
    }

    fn post(&mut self, events: &[PlannedEvent], mode: Mode, target: Option<TargetBinding>) -> Result<&'static str, String> {
        if mode != Mode::Background {
            return Err("bad_command: at-spi posts background-mode input only".into());
        }
        let target = target.ok_or("no_target_app")?;
        let steps = background_steps(events)?;
        let app = self.bus.bound_app(target)?;
        let mut via = "noop";
        for step in steps {
            match step {
                Step::Click { x, y } => {
                    self.click(&app, x, y)?;
                    via = "ax-press";
                }
                Step::Text(text) => {
                    let f = self.focused(&app).ok_or("no_focus: the target has no focused field")?;
                    if f.secure {
                        return Err("secure_field: at-spi never types into protected text".into());
                    }
                    if !f.has(I_EDIT) {
                        return Err("element_not_editable: the focused element takes no text".into());
                    }
                    via = self.bus.insert(&f.obj, &text, true)?;
                }
                Step::Keys(keys) => {
                    let calls = key_calls(&keys)?;
                    if self.focused(&app).is_none() {
                        return Err("no_focus: keys go to the focused window, and the target does not hold the focus".into());
                    }
                    for (code, synth) in calls {
                        self.bus.call::<_, ()>(REGISTRY, DEC_PATH, I_DEC, "GenerateKeyboardEvent", &(code, "", synth))?;
                    }
                    via = "at-spi-key";
                }
                Step::Sleep(ms) => std::thread::sleep(Duration::from_millis(ms.min(5000))),
            }
        }
        Ok(via)
    }
}

// ---------------------------------------------------------------- find_app

/// The running application whose AT-SPI name or /proc comm matches `name`
/// (case ignored), as pid plus start time. Two different processes that
/// match is an error: the caller must not bind to the wrong one.
pub fn find_app(name: &str) -> Result<TargetBinding, String> {
    let bus = Bus::open()?;
    let want = name.trim().to_lowercase();
    let mut found: Vec<u32> = Vec::new();
    for app in bus.apps()? {
        let Some(pid) = bus.pid_of(&app.0) else { continue };
        let app_name: String = bus.prop(&app, I_ACC, "Name").unwrap_or_default();
        let comm = std::fs::read_to_string(format!("/proc/{pid}/comm")).unwrap_or_default();
        if (app_name.trim().to_lowercase() == want || comm.trim().to_lowercase() == want) && !found.contains(&pid) {
            found.push(pid);
        }
    }
    match found[..] {
        [pid] => {
            let start_time = ProcProbe.start_time(pid).ok_or("no_target_app: the process exited")?;
            Ok(TargetBinding { pid, start_time })
        }
        [] => Err(format!("no_target_app: no AT-SPI application named {name}")),
        _ => Err(format!("no_target_app: {} processes match {name}; name one by pid", found.len())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn states_and_screen_extents() {
        let st = [(1 << STATE_SHOWING) | (1 << STATE_FOCUSED), 0];
        assert!(has_state(&st, STATE_SHOWING) && has_state(&st, STATE_FOCUSED) && !has_state(&st, STATE_ACTIVE));
        assert!(!has_state(&[], STATE_SHOWING));
        assert!(has_state(&[0, 1], 32));
        assert!(screen_extents_usable([100, 50, 300, 200], true));
        assert!(screen_extents_usable([0, 0, 300, 200], false));
        assert!(!screen_extents_usable([0, 0, 300, 200], true), "Wayland: window-relative");
        assert!(!screen_extents_usable([0, 0, 0, 0], false));
    }

    #[test]
    fn maps_global_points_to_frame_pixels() {
        // Region 100,50 640x400 shown at 1280x800: scale 2.
        assert_eq!(to_frame([110.0, 60.0, 50.0, 20.0], [100.0, 50.0, 640.0, 400.0], [1280, 800]), [20, 20, 100, 40]);
        assert_eq!(to_frame([0.0, 0.0, 10.0, 10.0], [0.0, 0.0, 1920.0, 1080.0], [1920, 1080]), [0, 0, 10, 10]);
    }

    #[test]
    fn chooses_the_press_action() {
        let n = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(choose_action(&n(&["activate", "click"])), Some(1));
        assert_eq!(choose_action(&n(&["toggle", "Press"])), Some(1));
        assert_eq!(choose_action(&n(&["expand or contract"])), Some(0));
        assert_eq!(choose_action(&[]), None);
    }

    #[test]
    fn matches_role_name_and_rect() {
        let el = AxElement {
            n: Some(1),
            role: "button".into(),
            title: Some("OK".into()),
            label: None,
            placeholder: None,
            id: None,
            value: None,
            enabled: None,
            x: 10,
            y: 10,
            w: 80,
            h: 20,
        };
        let c = |role: &str, title: &str, rect| Candidate { role: role.into(), title: Some(title.into()), label: None, rect };
        let cands = [
            c("field", "OK", [10, 10, 80, 20]),
            c("button", "OK", [500, 500, 80, 20]),
            c("button", "OK", [11, 10, 80, 20]),
            c("button", "Cancel", [10, 10, 80, 20]),
        ];
        assert_eq!(pick_match(&el, &cands), Some(2));
        assert_eq!(pick_match(&el, &cands[..2]), None);
        assert_eq!(overlap([0, 0, 10, 10], [0, 0, 10, 10]), 1.0);
        assert_eq!(overlap([0, 0, 0, 0], [0, 0, 0, 0]), 1.0);
        assert_eq!(overlap([0, 0, 10, 10], [20, 0, 10, 10]), 0.0);
    }

    #[test]
    fn keys_lock_modifiers_and_press_others() {
        use PlannedEvent::*;
        let ev = |down: bool, k: &str| if down { KeyDown { key: k.into() } } else { KeyUp { key: k.into() } };
        let calls = key_calls(&[ev(true, "ctrl"), ev(true, "a"), ev(false, "a"), ev(false, "ctrl")]).unwrap();
        assert_eq!(calls, [(4, LOCK_MODIFIERS), ('a' as i32, KEY_SYM), (4, UNLOCK_MODIFIERS)]);
        assert_eq!(keysym("enter"), Some(0xff0d));
        assert_eq!(keysym("f12"), Some(0xffc9));
        assert_eq!(keysym("nonsense"), None);
        assert!(key_calls(&[ev(true, "nonsense")]).is_err());
    }

    #[test]
    fn background_steps_refuse_what_needs_the_pointer() {
        use PlannedEvent::*;
        let l = Button::Left;
        let click = [MouseMove { x: 5.0, y: 6.0 }, MouseDown { button: l }, MouseUp { button: l }];
        assert_eq!(background_steps(&click).unwrap(), [Step::Click { x: 5.0, y: 6.0 }]);
        let drag =
            [MouseMove { x: 1.0, y: 1.0 }, MouseDown { button: l }, MouseMove { x: 9.0, y: 9.0 }, MouseUp { button: l }];
        assert!(background_steps(&drag).is_err());
        assert!(background_steps(&[MouseMove { x: 1.0, y: 1.0 }, Scroll { dx: 0, dy: 3 }]).is_err());
        let right = [MouseMove { x: 1.0, y: 1.0 }, MouseDown { button: Button::Right }];
        assert!(background_steps(&right).is_err());
        let keys =
            [KeyDown { key: "ctrl".into() }, KeyDown { key: "a".into() }, KeyUp { key: "a".into() }, KeyUp { key: "ctrl".into() }];
        assert!(matches!(&background_steps(&keys).unwrap()[..], [Step::Keys(k)] if k.len() == 4));
        assert_eq!(background_steps(&[Unicode { text: "hi".into() }]).unwrap(), [Step::Text("hi".into())]);
    }

    /// End to end against the GTK fixture. Needs an X server, the a11y bus
    /// and python3-gi; run it under `dbus-run-session` with Xvfb and the a11y
    /// bus launcher, with `GDK_BACKEND=x11` (else GTK may open the desktop's
    /// own Wayland socket), for example:
    /// `GDK_BACKEND=x11 xvfb-run -a dbus-run-session -- sh -c '/usr/libexec/at-spi-bus-launcher --launch-immediately & sleep 1; cargo test -p freefall-linux e2e -- --ignored --nocapture'`.
    #[test]
    #[ignore = "needs X, the AT-SPI bus and python3-gi"]
    fn e2e_gtk_fixture() {
        use freefall_client_core::privacy::element_table;
        use std::io::{BufRead, BufReader};
        use std::process::{Command, Stdio};
        use std::sync::mpsc;

        let fixture = concat!(env!("CARGO_MANIFEST_DIR"), "/fixtures/gtk_fixture.py");
        /// Stops the fixture even when an assert fails.
        struct Fixture(std::process::Child);
        impl Drop for Fixture {
            fn drop(&mut self) {
                self.0.kill().ok();
                self.0.wait().ok();
            }
        }
        let mut child = Fixture(Command::new("python3").args([fixture, "60"]).stdout(Stdio::piped()).spawn().unwrap());
        let (tx, rx) = mpsc::channel();
        let out = child.0.stdout.take().unwrap();
        std::thread::spawn(move || BufReader::new(out).lines().map_while(Result::ok).for_each(|l| drop(tx.send(l))));
        let expect = |want: &str| {
            let deadline = Instant::now() + Duration::from_secs(10);
            while let Ok(line) = rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
                if line == want {
                    return;
                }
            }
            panic!("fixture never printed {want:?}");
        };
        expect("ready");
        let pid = child.0.id();
        let target = TargetBinding { pid, start_time: ProcProbe.start_time(pid).unwrap() };
        assert_eq!(find_app("python3").unwrap(), target);
        let mut ax = AtspiBackend::connect().unwrap();
        let other = TargetBinding { pid, start_time: target.start_time + 1 };
        assert!(ax.tree(other, [0.0; 4], [1, 1]).is_err(), "a reused pid is not the target");

        // The frame shows the 1280x800 screen at half size.
        let (region, frame) = ([0.0, 0.0, 1280.0, 800.0], [640, 400]);
        let t0 = Instant::now();
        let tree = ax.tree(target, region, frame).unwrap();
        println!("walk: {:?}", t0.elapsed());
        assert!(!format!("{tree:?}").contains("hunter2"), "password text is never read");
        let (table, _) = element_table(&tree, target, frame);
        for e in &table {
            println!("#{} {} title={:?} label={:?} value={:?} rect=[{},{},{},{}]", e.n.unwrap(), e.role, e.title, e.label, e.value, e.x, e.y, e.w, e.h);
        }
        assert!(table.iter().all(|e| e.title.as_deref() != Some("Password")));
        let button = table.iter().find(|e| e.title.as_deref() == Some("Say hello")).expect("button").clone();
        let field = table.iter().find(|e| e.role == "field" && e.title.as_deref() == Some("Name")).expect("field").clone();

        assert_eq!(ax.act(target, &button, &AxAction::Press).unwrap(), "ax-press");
        expect("clicked");
        assert_eq!(ax.act(target, &field, &AxAction::Insert("hello".into())).unwrap(), "ax-value");
        expect("entry=hello");
        assert_eq!(ax.act(target, &field, &AxAction::Insert(" world".into())).unwrap(), "ax-insert");
        expect("entry=hello world");
        let via = ax.act(target, &field, &AxAction::Focus).unwrap();
        println!("focus via {via}");

        // Background input: a click at the button's centre in global points.
        let mut input = ax.input();
        let (cx, cy) = ((button.x + button.w / 2) as f64 * 2.0, (button.y + button.h / 2) as f64 * 2.0);
        let l = Button::Left;
        let click = [PlannedEvent::MouseMove { x: cx, y: cy }, PlannedEvent::MouseDown { button: l }, PlannedEvent::MouseUp { button: l }];
        assert_eq!(input.post(&click, Mode::Background, Some(target)).unwrap(), "ax-press");
        expect("clicked");
        assert!(input.post(&click, Mode::Drive, Some(target)).is_err());
        let typed = input.post(&[PlannedEvent::Unicode { text: "!".into() }], Mode::Background, Some(target));
        println!("unicode: {typed:?}");
        let keys = [PlannedEvent::KeyDown { key: "b".into() }, PlannedEvent::KeyUp { key: "b".into() }];
        println!("keys: {:?}", input.post(&keys, Mode::Background, Some(target)));
        std::thread::sleep(Duration::from_millis(300));
        while let Ok(l) = rx.try_recv() {
            println!("fixture: {l}");
        }
    }
}
