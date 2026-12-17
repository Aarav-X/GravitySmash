//! UI Automation elements to the core's normalized accessibility nodes. Pure:
//! the real backend reads these fields with IUIAutomation (cached properties,
//! a cache request scoped to the target's top-level windows) and hands them
//! here, so the mapping and the privacy rules are tested on any OS.

use std::time::{Duration, Instant};

use freefall_client_core::backend::AxAction;
use freefall_client_core::eyes::INTERRUPTED;
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::AxElement;

/// UIA_*ControlTypeId values.
pub mod control {
    pub const BUTTON: i32 = 50000;
    pub const CHECK_BOX: i32 = 50002;
    pub const COMBO_BOX: i32 = 50003;
    pub const EDIT: i32 = 50004;
    pub const HYPERLINK: i32 = 50005;
    pub const IMAGE: i32 = 50006;
    pub const LIST_ITEM: i32 = 50007;
    pub const MENU_ITEM: i32 = 50011;
    pub const RADIO_BUTTON: i32 = 50013;
    pub const SLIDER: i32 = 50015;
    pub const SPINNER: i32 = 50016;
    pub const TAB_ITEM: i32 = 50019;
    pub const TEXT: i32 = 50020;
    pub const TREE_ITEM: i32 = 50024;
    pub const DATA_ITEM: i32 = 50029;
    pub const DOCUMENT: i32 = 50030;
    pub const SPLIT_BUTTON: i32 = 50031;
    pub const WINDOW: i32 = 50032;
}

pub fn role(control_type: i32) -> &'static str {
    use control::*;
    match control_type {
        BUTTON | SPLIT_BUTTON => "button",
        EDIT => "field",
        DOCUMENT => "document", // a whole page or document: not a text field for the focus floor
        HYPERLINK => "link",
        TAB_ITEM => "tab",
        MENU_ITEM => "menuitem",
        DATA_ITEM => "cell",
        LIST_ITEM | TREE_ITEM => "row",
        CHECK_BOX => "checkbox",
        RADIO_BUTTON => "radio",
        COMBO_BOX => "combobox",
        SLIDER | SPINNER => "slider",
        TEXT => "text",
        IMAGE => "image",
        WINDOW => "window",
        _ => "group",
    }
}

/// UIA_*PropertyId values the backend's one cache request holds. The value
/// (ValuePattern.Value) is deliberately not cached: it is read afterwards for
/// text fields only, and never for a password field or anything under it.
pub mod property {
    pub const BOUNDING_RECTANGLE: i32 = 30001;
    pub const PROCESS_ID: i32 = 30002;
    pub const CONTROL_TYPE: i32 = 30003;
    pub const NAME: i32 = 30005;
    pub const IS_ENABLED: i32 = 30010;
    pub const AUTOMATION_ID: i32 = 30011;
    pub const HELP_TEXT: i32 = 30013;
    pub const IS_PASSWORD: i32 = 30019;

    pub const CACHED: [i32; 8] = [
        BOUNDING_RECTANGLE,
        PROCESS_ID,
        CONTROL_TYPE,
        NAME,
        IS_ENABLED,
        AUTOMATION_ID,
        HELP_TEXT,
        IS_PASSWORD,
    ];
}

/// Longest field value put in an element table.
pub const MAX_VALUE_CHARS: usize = 200;

/// Is the value of this element read for the table? Text fields and combo
/// boxes only, never a password field, never anything under one.
pub fn reads_value(control_type: i32, is_password: bool, under_password: bool) -> bool {
    !is_password && !under_password && matches!(control_type, control::EDIT | control::COMBO_BOX)
}

/// A field value as the table holds it: at most MAX_VALUE_CHARS characters.
pub fn clip_value(v: &str) -> String {
    v.chars().take(MAX_VALUE_CHARS).collect()
}

/// How long UI Automation waits for the app (IUIAutomation2) before a call
/// fails with UIA_E_TIMEOUT. Its own defaults are 2 s and 20 s, so a hung app
/// stalled each call for 20 s. The transaction timeout still leaves a large
/// app (a browser, an IDE) seconds to send its whole cached tree in one call.
pub const CONNECTION_TIMEOUT_MS: u32 = 2_000;
pub const TRANSACTION_TIMEOUT_MS: u32 = 3_000;

/// One whole `tree` read: every window's cached tree is asked for within it,
/// and then field values (a call to the app each) in the time left. A call
/// that starts in time can still take up to the transaction timeout.
pub const TREE_BUDGET: Duration = Duration::from_secs(3);

/// Bounds of one read, so a huge app cannot stall the session.
pub const MAX_NODES: usize = 3000;
pub const MAX_DEPTH: usize = 40;

/// UIA_E_TIMEOUT: the app did not answer within the timeout.
pub const UIA_E_TIMEOUT: u32 = 0x8013_1505;

/// Why a read, or the queries before an action, failed when the app did not
/// answer in time: nothing was done.
pub const NOT_RESPONDING: &str = "uia: the app is not responding: its controls could not be read in time";

/// The action call itself got no answer in time. It may still have worked:
/// a press that opens a modal dialog returns only when the dialog closes.
pub const MAY_HAVE_ACTED: &str = "ax_unconfirmed: the app did not answer in time, so the action may have happened; check the screen before doing it again";

/// An action after the calls that prepare it (locating the element, asking
/// for its patterns and its text), which on a slow app take seconds: `go`
/// is asked before them and again right before `call`, the one call that
/// acts, so a stop that came meanwhile wins and nothing is done.
pub fn act_unless_stopped<P, R>(
    go: &dyn Fn() -> bool,
    prepare: impl FnOnce() -> Result<P, String>,
    call: impl FnOnce(P) -> Result<R, String>,
) -> Result<R, String> {
    if !go() {
        return Err(INTERRUPTED.into());
    }
    let ready = prepare()?;
    if !go() {
        return Err(INTERRUPTED.into());
    }
    call(ready)
}

/// The error for a failed action call (`detail` is the HRESULT's text).
pub fn act_failed(hresult: i32, detail: &str) -> String {
    if timed_out(hresult) {
        MAY_HAVE_ACTED.into()
    } else {
        format!("uia: act: {detail}")
    }
}

/// A UI Automation call the app did not answer in time.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TimedOut;

impl From<TimedOut> for String {
    fn from(_: TimedOut) -> String {
        NOT_RESPONDING.into()
    }
}

/// Whether a failed call's HRESULT says the app did not answer in time. Any
/// other failure (the element or window is gone, the pattern is not
/// supported) means only that there is no answer to use.
pub fn timed_out(hresult: i32) -> bool {
    hresult as u32 == UIA_E_TIMEOUT
}

/// One element of a cached tree, as [`Read`] walks it.
pub trait Node: Sized {
    /// Its cached properties (no call to the app); `handle`, `value` and
    /// `children` are filled by the walk.
    fn element(&self) -> UiaElement;
    /// Its cached children (no call to the app).
    fn children(&self) -> Vec<Self>;
    /// ValuePattern.Value: a call to the app. `Ok(None)` when there is none.
    fn value(&self) -> Result<Option<String>, TimedOut>;
}

/// One `tree` read of the target's windows, within [`TREE_BUDGET`]: every
/// window's cached tree first ([`Read::window`]), then the field values
/// ([`Read::values`]), so values never cost a later window its controls.
pub struct Read<'a, N> {
    /// The live elements, indexed by `UiaElement::handle`.
    pub store: Vec<N>,
    now: &'a dyn Fn() -> Instant,
    deadline: Instant,
    /// The handles of plain fields, whose values [`Read::values`] reads.
    fields: Vec<usize>,
}

impl<'a, N: Node> Read<'a, N> {
    pub fn new(now: &'a dyn Fn() -> Instant, budget: Duration) -> Self {
        Read {
            store: Vec::new(),
            deadline: now() + budget,
            now,
            fields: Vec::new(),
        }
    }

    /// One top-level window: `root` asks the app for its cached tree, and
    /// `Ok(None)` from it means the window closed between the list and the
    /// read (skipped). An app that does not answer, or no time left to ask
    /// it, fails the whole read rather than leave its controls out.
    pub fn window(&mut self, root: impl FnOnce() -> Result<Option<N>, TimedOut>) -> Result<Option<UiaElement>, String> {
        if (self.now)() >= self.deadline {
            return Err(NOT_RESPONDING.into());
        }
        Ok(root()?.map(|n| self.walk(n, false, 0)))
    }

    /// The values of the fields the windows listed, in the time left, into
    /// `roots`. A value read that times out ends them: the remaining fields
    /// are listed without their values, as when the time is spent.
    pub fn values(&mut self, roots: &mut [UiaElement]) {
        let mut values: Vec<Option<String>> = vec![None; self.store.len()];
        for &handle in &self.fields {
            if (self.now)() >= self.deadline {
                break;
            }
            match self.store[handle].value() {
                Ok(v) => values[handle] = v.map(|v| clip_value(&v)),
                Err(TimedOut) => break,
            }
        }
        fn fill(e: &mut UiaElement, values: &mut [Option<String>]) {
            e.value = values.get_mut(e.handle).and_then(Option::take);
            e.children.iter_mut().for_each(|c| fill(c, values));
        }
        roots.iter_mut().for_each(|r| fill(r, &mut values));
    }

    /// The element and its subtree. Its value is read later, and only when
    /// allowed ([`reads_value`]).
    fn walk(&mut self, n: N, under_password: bool, depth: usize) -> UiaElement {
        let mut out = n.element();
        out.handle = self.store.len();
        if reads_value(out.control_type, out.is_password, under_password) {
            self.fields.push(out.handle);
        }
        let children = if depth < MAX_DEPTH && self.store.len() < MAX_NODES {
            n.children()
        } else {
            Vec::new()
        };
        self.store.push(n);
        for c in children {
            if self.store.len() >= MAX_NODES {
                break;
            }
            let child = self.walk(c, under_password || out.is_password, depth + 1);
            out.children.push(child);
        }
        out
    }
}

/// The control patterns an element supports, asked at act time.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Patterns {
    pub invoke: bool,
    pub toggle: bool,
    pub selection_item: bool,
    pub expand_collapse: bool,
    pub value: bool,
    /// LegacyIAccessiblePattern: classic Win32 controls that offer none of
    /// the patterns above still have a default action (from public #75).
    pub default_action: bool,
}

/// The UIA properties the backend caches for each element.
#[derive(Debug, Clone, Default)]
pub struct UiaElement {
    /// Index of the live IUIAutomationElement in the backend's store.
    pub handle: usize,
    pub patterns: Patterns,
    pub control_type: i32,
    pub name: String,
    pub automation_id: String,
    pub help_text: String,
    /// ValuePattern.Value; never read for password fields.
    pub value: Option<String>,
    pub is_enabled: bool,
    /// UIA_IsPasswordPropertyId.
    pub is_password: bool,
    pub process_id: u32,
    /// BoundingRectangle mapped to frame pixels by the backend.
    pub rect: [i64; 4],
    pub children: Vec<UiaElement>,
}

fn non_empty(s: &str) -> Option<String> {
    (!s.trim().is_empty()).then(|| s.to_string())
}

/// `start_time` answers the start time of a pid (GetProcessTimes), so each
/// node carries the app instance it belongs to and the core can drop nodes
/// of any other process.
pub fn to_ax(e: &UiaElement, start_time: &dyn Fn(u32) -> Option<u64>) -> AxNode {
    AxNode {
        role: role(e.control_type).to_string(),
        title: non_empty(&e.name),
        label: non_empty(&e.help_text),
        placeholder: None,
        id: non_empty(&e.automation_id),
        value: if e.is_password { None } else { e.value.clone() },
        enabled: e.is_enabled,
        secure: e.is_password,
        owner: start_time(e.process_id).map(|start_time| TargetBinding {
            pid: e.process_id,
            start_time,
        }),
        rect: e.rect,
        children: if e.is_password {
            Vec::new()
        } else {
            e.children.iter().map(|c| to_ax(c, start_time)).collect()
        },
    }
}

/// A BoundingRectangle (`[left, top, width, height]` in screen pixels) to
/// pixels of the frame that shows `region` (global points; on Windows the
/// client is per-monitor DPI aware, so points are physical pixels) at `frame`.
pub fn frame_rect(screen: [f64; 4], region: [f64; 4], frame: [u32; 2]) -> [i64; 4] {
    let sx = frame[0] as f64 / region[2];
    let sy = frame[1] as f64 / region[3];
    [
        ((screen[0] - region[0]) * sx).round() as i64,
        ((screen[1] - region[1]) * sy).round() as i64,
        (screen[2] * sx).round() as i64,
        (screen[3] * sy).round() as i64,
    ]
}

/// The live element the session picked from the table: walked with the same
/// rules as the table (other processes and password subtrees skipped), same
/// role and names, rect within a pixel. None when it is gone.
pub fn locate<'a>(
    roots: &'a [UiaElement],
    el: &AxElement,
    start_time: &dyn Fn(u32) -> Option<u64>,
    target: TargetBinding,
) -> Option<&'a UiaElement> {
    fn walk<'a>(
        e: &'a UiaElement,
        el: &AxElement,
        start_time: &dyn Fn(u32) -> Option<u64>,
        target: TargetBinding,
    ) -> Option<&'a UiaElement> {
        if e.is_password || start_time(e.process_id) != Some(target.start_time) || e.process_id != target.pid {
            return None;
        }
        let n = to_ax(
            &UiaElement {
                children: Vec::new(),
                ..e.clone()
            },
            start_time,
        );
        let close = |a: i64, b: i64| (a - b).abs() <= 1;
        if n.role == el.role
            && (n.title.as_ref(), n.label.as_ref(), n.id.as_ref())
                == (el.title.as_ref(), el.label.as_ref(), el.id.as_ref())
            && close(n.rect[0], el.x)
            && close(n.rect[1], el.y)
            && close(n.rect[2], el.w)
            && close(n.rect[3], el.h)
        {
            return Some(e);
        }
        e.children.iter().find_map(|c| walk(c, el, start_time, target))
    }
    roots.iter().find_map(|r| walk(r, el, start_time, target))
}

/// What the backend does through UI Automation for one action.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UiaAct {
    Invoke,
    Toggle,
    Select,
    Expand,
    /// LegacyIAccessiblePattern.DoDefaultAction: the last press fallback.
    DefaultAction,
    Focus,
    /// ValuePattern.SetValue with the whole new value.
    SetValue(String),
}

impl UiaAct {
    /// `observed.via` for the result.
    pub fn via(&self) -> &'static str {
        match self {
            UiaAct::Invoke | UiaAct::Toggle | UiaAct::Select | UiaAct::Expand | UiaAct::DefaultAction => "ax-press",
            UiaAct::Focus => "ax-focus",
            UiaAct::SetValue(_) => "ax-value",
        }
    }
}

/// Pick the pattern for an action, without the pointer. `current` is the
/// field's ValuePattern.Value read just before (never for a password field);
/// typed text is appended to it. `background` is the session mode: in
/// Background mode the client must not steal foreground focus (#747), so
/// actions whose whole point is focusing are refused with a recoverable
/// `background_focus` error the planner can work around (invoke by
/// coordinate, or switch modes). Invoke/SetValue still run: refusing
/// them would break background element work entirely, and whether the
/// target window incidentally activates is the app's doing, reported
/// honestly in the issue thread for the maintainer's call.
pub fn plan_act(e: &UiaElement, action: &AxAction, current: Option<&str>, background: bool) -> Result<UiaAct, String> {
    if e.is_password {
        return Err("bad_command: secure text fields are never read or typed by element".into());
    }
    if background {
        let wants_focus = match action {
            AxAction::Focus => true,
            // Press on a field plans to Focus (below): same refusal.
            AxAction::Press => matches!(role(e.control_type), "field" | "combobox" | "document"),
            AxAction::Insert(_) => false,
        };
        if wants_focus {
            return Err("background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode".into());
        }
    }
    let p = e.patterns;
    let field = matches!(role(e.control_type), "field" | "combobox" | "document");
    Ok(match action {
        AxAction::Focus => UiaAct::Focus,
        AxAction::Press if p.invoke => UiaAct::Invoke,
        AxAction::Press if p.toggle => UiaAct::Toggle,
        AxAction::Press if p.selection_item => UiaAct::Select,
        AxAction::Press if p.expand_collapse => UiaAct::Expand,
        // "press #N" on a text field focuses it (the planner prompt says so).
        AxAction::Press if field => UiaAct::Focus,
        // Only when no modern pattern is there: one action, chosen here, never a try-and-fall-through.
        AxAction::Press if p.default_action => UiaAct::DefaultAction,
        AxAction::Press => return Err("bad_command: element has no press action".into()),
        AxAction::Insert(text) if p.value => {
            let current = current.ok_or("bad_command: could not read the current field value")?;
            UiaAct::SetValue(format!("{current}{text}"))
        }
        AxAction::Insert(_) => return Err("bad_command: element takes no text".into()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::privacy::element_table;
    use std::cell::{Cell, RefCell};

    #[test]
    fn a_document_is_not_a_text_field() {
        // The brain treats "field" as a text field that keeps focus; a
        // Document is a whole web page or document.
        assert_eq!(role(control::DOCUMENT), "document");
        assert_eq!(role(control::EDIT), "field");
    }

    #[test]
    fn maps_controls_and_never_lists_password_fields_or_other_processes() {
        let me = TargetBinding {
            pid: 10,
            start_time: 99,
        };
        let el = |control_type, name: &str, pid, rect| UiaElement {
            control_type,
            name: name.into(),
            is_enabled: true,
            process_id: pid,
            rect,
            ..Default::default()
        };
        let mut pw = el(control::EDIT, "Password", 10, [0, 40, 100, 20]);
        pw.is_password = true;
        pw.value = Some("hunter2".into());
        let mut window = el(control::WINDOW, "Sign in", 10, [0, 0, 400, 300]);
        window.children = vec![
            el(control::EDIT, "User", 10, [0, 10, 100, 20]),
            pw,
            el(control::BUTTON, "OK", 10, [0, 80, 50, 20]),
            el(control::BUTTON, "Injected", 11, [0, 120, 50, 20]),
        ];
        let start = |pid: u32| Some(if pid == 10 { 99 } else { 1 });
        let node = to_ax(&window, &start);
        assert_eq!(node.children[1].value, None);
        let (table, _) = element_table(&[node], me, [400, 300]);
        let names: Vec<_> = table
            .iter()
            .map(|e| (e.role.as_str(), e.title.clone().unwrap()))
            .collect();
        assert_eq!(names, vec![("field", "User".to_string()), ("button", "OK".to_string())]);
        assert_eq!(role(control::SPLIT_BUTTON), "button");
        assert_eq!(role(12345), "group");
    }

    #[test]
    fn rects_map_into_the_frame() {
        // A 2560-wide region shown in a 1280-wide frame, offset by its origin.
        assert_eq!(
            frame_rect([300.0, 200.0, 100.0, 40.0], [100.0, 100.0, 2560.0, 1600.0], [1280, 800]),
            [100, 50, 50, 20]
        );
        assert_eq!(
            frame_rect([0.0, 0.0, 10.0, 10.0], [0.0, 0.0, 100.0, 100.0], [100, 100]),
            [0, 0, 10, 10]
        );
    }

    fn fixture() -> (UiaElement, TargetBinding) {
        let me = TargetBinding {
            pid: 10,
            start_time: 99,
        };
        let mut field = UiaElement {
            handle: 1,
            control_type: control::EDIT,
            name: "Name".into(),
            is_enabled: true,
            process_id: 10,
            rect: [10, 20, 200, 24],
            ..Default::default()
        };
        field.patterns.value = true;
        let mut button = UiaElement {
            handle: 2,
            control_type: control::BUTTON,
            name: "Press me".into(),
            is_enabled: true,
            process_id: 10,
            rect: [10, 100, 90, 30],
            ..Default::default()
        };
        button.patterns.invoke = true;
        let mut pw = UiaElement {
            handle: 3,
            control_type: control::EDIT,
            name: "Press me".into(),
            is_password: true,
            is_enabled: true,
            process_id: 10,
            rect: [10, 100, 90, 30],
            ..Default::default()
        };
        pw.patterns = Patterns {
            invoke: true,
            value: true,
            ..Default::default()
        };
        let window = UiaElement {
            handle: 0,
            control_type: control::WINDOW,
            name: "Fixture".into(),
            is_enabled: true,
            process_id: 10,
            rect: [0, 0, 400, 300],
            children: vec![pw, field, button],
            ..Default::default()
        };
        (window, me)
    }

    #[test]
    fn locate_finds_the_table_element_and_never_a_password_field() {
        let (window, me) = fixture();
        let start = |pid: u32| (pid == 10).then_some(99);
        let (table, _) = element_table(&[to_ax(&window, &start)], me, [400, 300]);
        let button = table.iter().find(|e| e.role == "button").unwrap();
        // The password field has the same name and rect; it is skipped, the button found.
        assert_eq!(
            locate(std::slice::from_ref(&window), button, &start, me)
                .unwrap()
                .handle,
            2
        );
        let mut moved = button.clone();
        moved.y += 5;
        assert!(locate(std::slice::from_ref(&window), &moved, &start, me).is_none());
        let reused = TargetBinding { pid: 10, start_time: 1 };
        assert!(
            locate(std::slice::from_ref(&window), button, &start, reused).is_none(),
            "pid reused"
        );
    }

    #[test]
    fn actions_pick_a_pattern_without_the_pointer() {
        let (window, _) = fixture();
        let [pw, field, button] = [&window.children[0], &window.children[1], &window.children[2]];
        assert_eq!(plan_act(button, &AxAction::Press, None, false).unwrap(), UiaAct::Invoke);
        assert_eq!(
            plan_act(button, &AxAction::Focus, None, false).unwrap().via(),
            "ax-focus"
        );
        assert!(plan_act(button, &AxAction::Insert("x".into()), None, false).is_err());
        assert_eq!(plan_act(field, &AxAction::Press, None, false).unwrap(), UiaAct::Focus);
        let insert = AxAction::Insert("lo".into());
        let set = plan_act(field, &insert, Some("hel"), false).unwrap();
        assert_eq!((set.via(), set), ("ax-value", UiaAct::SetValue("hello".into())));
        let empty = plan_act(field, &insert, Some(""), false).unwrap();
        assert_eq!(empty, UiaAct::SetValue("lo".into()));
        assert!(plan_act(field, &insert, None, false).is_err());
        assert!(plan_act(pw, &AxAction::Insert("secret".into()), None, false).is_err());
        assert!(plan_act(pw, &AxAction::Press, None, false).is_err());
        let mut check = UiaElement {
            control_type: control::CHECK_BOX,
            ..Default::default()
        };
        check.patterns.toggle = true;
        assert_eq!(plan_act(&check, &AxAction::Press, None, false).unwrap(), UiaAct::Toggle);
        let text = UiaElement {
            control_type: control::TEXT,
            ..Default::default()
        };
        assert!(plan_act(&text, &AxAction::Press, None, false).is_err());
    }

    #[test]
    fn default_action_is_the_last_press_fallback_and_never_for_passwords() {
        // A classic Win32 control with only LegacyIAccessible: pressable without the pointer.
        let mut legacy = UiaElement {
            control_type: control::BUTTON,
            ..Default::default()
        };
        legacy.patterns.default_action = true;
        let act = plan_act(&legacy, &AxAction::Press, None, false).unwrap();
        assert_eq!((act.via(), act), ("ax-press", UiaAct::DefaultAction));
        // A modern pattern always wins; a text field is still focused, not "pressed".
        legacy.patterns.invoke = true;
        assert_eq!(
            plan_act(&legacy, &AxAction::Press, None, false).unwrap(),
            UiaAct::Invoke
        );
        let mut field = UiaElement {
            control_type: control::EDIT,
            ..Default::default()
        };
        field.patterns.default_action = true;
        assert_eq!(plan_act(&field, &AxAction::Press, None, false).unwrap(), UiaAct::Focus);
        // Never on a password field, and never for typing.
        let mut pw = UiaElement {
            control_type: control::EDIT,
            is_password: true,
            ..Default::default()
        };
        pw.patterns.default_action = true;
        assert!(plan_act(&pw, &AxAction::Press, None, false).is_err());
        let mut other = UiaElement {
            control_type: control::BUTTON,
            ..Default::default()
        };
        other.patterns.default_action = true;
        assert!(plan_act(&other, &AxAction::Insert("x".into()), None, false).is_err());
    }

    #[test]
    fn values_are_read_for_plain_fields_only() {
        assert!(reads_value(control::EDIT, false, false));
        assert!(!reads_value(control::EDIT, true, false), "password field");
        assert!(!reads_value(control::EDIT, false, true), "under a password field");
        assert!(!reads_value(control::BUTTON, false, false));
        assert!(!reads_value(control::DOCUMENT, false, false), "documents can be huge");
        assert_eq!(clip_value(&"x".repeat(500)).len(), MAX_VALUE_CHARS);
        assert!(
            !property::CACHED.contains(&30045),
            "the value is never in the cache request"
        );
    }

    /// The app as the read tests see it: a clock that each value read moves
    /// on, the names whose values were read, and one field whose read times out.
    struct App {
        clock: Cell<Instant>,
        per_read: Duration,
        times_out: &'static str,
        reads: RefCell<Vec<String>>,
    }

    #[derive(Clone)]
    struct Fake<'a> {
        app: &'a App,
        e: UiaElement,
        kids: Vec<Fake<'a>>,
    }

    impl Node for Fake<'_> {
        fn element(&self) -> UiaElement {
            self.e.clone()
        }
        fn children(&self) -> Vec<Self> {
            self.kids.clone()
        }
        fn value(&self) -> Result<Option<String>, TimedOut> {
            let app = self.app;
            app.reads.borrow_mut().push(self.e.name.clone());
            app.clock.set(app.clock.get() + app.per_read);
            if self.e.name == app.times_out {
                return Err(TimedOut);
            }
            Ok(Some(format!("{} text", self.e.name)))
        }
    }

    fn app(per_read: Duration, times_out: &'static str) -> App {
        App {
            clock: Cell::new(Instant::now()),
            per_read,
            times_out,
            reads: RefCell::new(Vec::new()),
        }
    }

    fn node<'a>(app: &'a App, control_type: i32, name: &str, kids: Vec<Fake<'a>>) -> Fake<'a> {
        Fake {
            app,
            e: UiaElement {
                control_type,
                name: name.into(),
                is_password: name.starts_with("pw"),
                ..Default::default()
            },
            kids,
        }
    }

    /// A window of fields f1..f5, a combo box, and a password field with a
    /// field inside it (as some sign-in controls nest their edit box).
    fn sign_in(app: &App) -> Fake<'_> {
        let mut kids: Vec<Fake> = (1..=5)
            .map(|i| node(app, control::EDIT, &format!("f{i}"), vec![]))
            .collect();
        kids.insert(
            2,
            node(
                app,
                control::EDIT,
                "pw",
                vec![node(app, control::EDIT, "inner", vec![])],
            ),
        );
        kids.push(node(app, control::COMBO_BOX, "combo", vec![]));
        node(app, control::WINDOW, "window", kids)
    }

    fn read_one<'a>(app: &'a App, now: &'a dyn Fn() -> Instant) -> (Read<'a, Fake<'a>>, UiaElement) {
        let mut read = Read::new(now, TREE_BUDGET);
        let mut window = read.window(|| Ok(Some(sign_in(app)))).unwrap().unwrap();
        read.values(std::slice::from_mut(&mut window));
        (read, window)
    }

    fn values(window: &UiaElement) -> Vec<(String, Option<String>)> {
        fn walk(e: &UiaElement, out: &mut Vec<(String, Option<String>)>) {
            out.push((e.name.clone(), e.value.clone()));
            e.children.iter().for_each(|c| walk(c, out));
        }
        let mut out = Vec::new();
        walk(window, &mut out);
        out
    }

    #[test]
    fn a_read_lists_every_control_and_values_only_of_plain_fields() {
        let app = app(Duration::from_millis(1), "");
        let now = || app.clock.get();
        let (read, window) = read_one(&app, &now);
        let text = |n: &str| Some(format!("{n} text"));
        assert_eq!(
            values(&window),
            [
                ("window".into(), None),
                ("f1".into(), text("f1")),
                ("f2".into(), text("f2")),
                ("pw".into(), None),
                ("inner".into(), None),
                ("f3".into(), text("f3")),
                ("f4".into(), text("f4")),
                ("f5".into(), text("f5")),
                ("combo".into(), text("combo")),
            ]
        );
        // Handles index the live elements in the order they were listed.
        assert_eq!(read.store.len(), 9);
        assert_eq!(read.store[window.children[2].children[0].handle].e.name, "inner");
    }

    #[test]
    fn a_spent_budget_leaves_out_values_but_never_controls() {
        // A second a value: three fit in the budget.
        let app = app(Duration::from_secs(1), "");
        let now = || app.clock.get();
        let (_, window) = read_one(&app, &now);
        assert_eq!(*app.reads.borrow(), ["f1", "f2", "f3"]);
        let listed = values(&window);
        assert_eq!(listed.len(), 9, "every control is still listed");
        assert!(listed[6..].iter().all(|(_, v)| v.is_none()), "{listed:?}");
    }

    #[test]
    fn a_value_that_times_out_ends_the_value_reads() {
        let app = app(Duration::from_millis(1), "f2");
        let now = || app.clock.get();
        let (_, window) = read_one(&app, &now);
        assert_eq!(
            *app.reads.borrow(),
            ["f1", "f2"],
            "no call after the app stopped answering"
        );
        assert_eq!(values(&window).len(), 9);
        assert!(values(&window)[2..].iter().all(|(_, v)| v.is_none()));
    }

    #[test]
    fn field_values_never_cost_a_later_window_its_controls() {
        // A healthy but slow app: a second for each of the first window's values.
        let app = app(Duration::from_secs(1), "");
        let now = || app.clock.get();
        let mut read = Read::new(&now, TREE_BUDGET);
        let mut windows = vec![read.window(|| Ok(Some(sign_in(&app)))).unwrap().unwrap()];
        let dialog = node(
            &app,
            control::WINDOW,
            "dialog",
            vec![node(&app, control::BUTTON, "OK", vec![])],
        );
        windows.push(
            read.window(|| Ok(Some(dialog)))
                .unwrap()
                .expect("the second window is read"),
        );
        read.values(&mut windows);
        assert_eq!(windows[1].children[0].name, "OK");
        assert_eq!(*app.reads.borrow(), ["f1", "f2", "f3"], "values in the time left");
        assert_eq!(values(&windows[0])[1].1.as_deref(), Some("f1 text"));
    }

    #[test]
    fn a_password_field_is_never_read_on_any_path() {
        for per_read in [0, 1, 400, 1_000, 2_999, 3_000, 5_000] {
            for times_out in ["", "f1", "f2", "f3", "combo"] {
                let app = app(Duration::from_millis(per_read), times_out);
                let now = || app.clock.get();
                let (_, window) = read_one(&app, &now);
                let reads = app.reads.borrow();
                assert!(
                    !reads.iter().any(|n| n == "pw" || n == "inner"),
                    "{per_read} ms, {times_out}: {reads:?}"
                );
                let listed = values(&window);
                assert!(listed[3].1.is_none() && listed[4].1.is_none());
            }
        }
    }

    #[test]
    fn an_app_that_does_not_answer_fails_the_read_and_a_closed_window_is_skipped() {
        let app = app(Duration::from_secs(1), "");
        let now = || app.clock.get();
        let mut read: Read<Fake> = Read::new(&now, TREE_BUDGET);
        assert_eq!(read.window(|| Ok(None)).unwrap().map(|e| e.name), None, "closed");
        assert_eq!(read.window(|| Err(TimedOut)).unwrap_err(), NOT_RESPONDING);
        // A window that took the whole budget to answer, then no time left
        // to ask for the next one.
        let slow = || {
            app.clock.set(app.clock.get() + TREE_BUDGET);
            Ok(Some(sign_in(&app)))
        };
        assert!(read.window(slow).unwrap().is_some());
        let mut asked = false;
        let late = read.window(|| {
            asked = true;
            Ok(None)
        });
        assert_eq!(late.unwrap_err(), NOT_RESPONDING);
        assert!(!asked, "the app is not asked once the budget is spent");
        assert!(timed_out(UIA_E_TIMEOUT as i32));
        assert!(
            !timed_out(0x8004_0201u32 as i32),
            "UIA_E_ELEMENTNOTAVAILABLE: gone, not hung"
        );
        assert!(!timed_out(0));
        assert_eq!(String::from(TimedOut), NOT_RESPONDING);
    }

    #[test]
    fn a_stop_while_an_action_is_prepared_wins() {
        let stopped = Cell::new(false);
        let pressed = Cell::new(false);
        let go = || !stopped.get();
        let press = |()| {
            pressed.set(true);
            Ok("ax-press")
        };
        // The user stops while the slow app answers the queries before the press.
        let slow_queries = || {
            stopped.set(true);
            Ok(())
        };
        assert_eq!(act_unless_stopped(&go, slow_queries, press).unwrap_err(), INTERRUPTED);
        assert!(!pressed.get(), "nothing is pressed after a stop");
        // Stopped before: the app is not even asked.
        let asked = Cell::new(false);
        let ask = || {
            asked.set(true);
            Ok(())
        };
        assert_eq!(act_unless_stopped(&go, ask, press).unwrap_err(), INTERRUPTED);
        assert!(!asked.get() && !pressed.get());
        // No stop: prepared, then pressed; a failed query presses nothing.
        stopped.set(false);
        assert_eq!(act_unless_stopped(&go, || Ok(()), press), Ok("ax-press"));
        pressed.set(false);
        let refused = act_unless_stopped(&go, || Err::<(), _>("stale_target".to_string()), press);
        assert_eq!(refused.unwrap_err(), "stale_target");
        assert!(!pressed.get());
    }

    #[test]
    fn an_action_that_times_out_may_have_happened() {
        // A press that opens a modal dialog returns only when it closes: no
        // answer in time is not "it failed", or the planner presses again.
        let timeout = act_failed(UIA_E_TIMEOUT as i32, "Operation timed out");
        assert_eq!(timeout, MAY_HAVE_ACTED);
        assert_ne!(timeout, NOT_RESPONDING);
        assert!(timeout.contains("may have happened") && timeout.contains("check the screen"));
        let refused = act_failed(0x8004_0200u32 as i32, "Element not enabled");
        assert_eq!(refused, "uia: act: Element not enabled");
    }

    #[test]
    fn a_read_stops_at_the_node_and_depth_limits() {
        let app = app(Duration::ZERO, "");
        let now = || app.clock.get();
        let wide = node(
            &app,
            control::WINDOW,
            "wide",
            (0..MAX_NODES + 10)
                .map(|_| node(&app, control::BUTTON, "b", vec![]))
                .collect(),
        );
        let mut read = Read::new(&now, TREE_BUDGET);
        let e = read.window(|| Ok(Some(wide))).unwrap().unwrap();
        assert_eq!((read.store.len(), e.children.len()), (MAX_NODES, MAX_NODES - 1));
        let mut deep = node(&app, control::BUTTON, "leaf", vec![]);
        for _ in 0..MAX_DEPTH + 5 {
            deep = node(&app, 0, "g", vec![deep]);
        }
        let mut read = Read::new(&now, TREE_BUDGET);
        read.window(|| Ok(Some(deep))).unwrap();
        assert_eq!(read.store.len(), MAX_DEPTH + 1);
    }

    #[test]
    fn background_refuses_focus_stealing_actions() {
        // #747: in Background mode, Focus and Press-on-a-field (which plans
        // to Focus) would steal the foreground window. Refuse recoverably.
        let button = UiaElement {
            control_type: control::BUTTON,
            patterns: Patterns {
                invoke: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let field = UiaElement {
            control_type: control::EDIT,
            patterns: Patterns {
                value: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let err = plan_act(&button, &AxAction::Focus, None, true).unwrap_err();
        assert!(err.starts_with("background_focus"), "{err}");
        let err = plan_act(&field, &AxAction::Press, None, true).unwrap_err();
        assert!(err.starts_with("background_focus"), "{err}");
        // Invoke and SetValue still run in Background.
        assert_eq!(plan_act(&button, &AxAction::Press, None, true).unwrap(), UiaAct::Invoke);
        assert!(matches!(
            plan_act(&field, &AxAction::Insert("x".into()), Some(""), true).unwrap(),
            UiaAct::SetValue(_)
        ));
        // Drive mode (background=false) keeps Focus.
        assert_eq!(plan_act(&button, &AxAction::Focus, None, false).unwrap(), UiaAct::Focus);
    }
}
