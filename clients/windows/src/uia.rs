//! UI Automation elements to the core's normalized accessibility nodes. Pure:
//! the real backend reads these fields with IUIAutomation (cached properties,
//! a cache request scoped to the target's top-level windows) and hands them
//! here, so the mapping and the privacy rules are tested on any OS.

use freefall_client_core::backend::AxAction;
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

    pub const NATIVE_WINDOW_HANDLE: i32 = 30020;
    pub const CACHED: [i32; 9] = [
        BOUNDING_RECTANGLE,
        PROCESS_ID,
        CONTROL_TYPE,
        NAME,
        IS_ENABLED,
        AUTOMATION_ID,
        HELP_TEXT,
        IS_PASSWORD,
        NATIVE_WINDOW_HANDLE,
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

/// Each top-level window of the target is read as its own root, and UI
/// Automation may list an owned window (a dialog) below its owner as well,
/// so its controls would be read twice. Take out the copy below another
/// root, and keep the root.
///
/// A copy is told by its window handle alone, never by text, frame or
/// process, and 0 (unknown) is never a copy. Roots are never taken out, and
/// a copy goes only when the root for its window read at least as many
/// nodes, so a root that was cut short never costs the fuller copy.
pub fn drop_nested_windows(roots: &mut [UiaElement]) {
    fn size(e: &UiaElement) -> usize {
        1 + e.children.iter().map(size).sum::<usize>()
    }
    fn prune(e: &mut UiaElement, own: isize, tops: &[(isize, usize)]) {
        e.children
            .retain(|c| c.window == 0 || c.window == own || !tops.iter().any(|(w, n)| *w == c.window && *n >= size(c)));
        for c in &mut e.children {
            prune(c, own, tops);
        }
    }
    // Sizes as read, before anything is taken out.
    let tops: Vec<(isize, usize)> = roots.iter().map(|r| (r.window, size(r))).collect();
    for r in roots.iter_mut() {
        let own = r.window;
        prune(r, own, &tops);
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
    /// UIA_NativeWindowHandlePropertyId: the window this node is, 0 when it
    /// is not a window of its own or the handle is unknown.
    pub window: isize,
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
/// role and names, rect within a pixel. None when it is gone, and None when
/// more than one control matches: twins cannot be told apart, so neither is
/// acted on.
pub fn locate<'a>(
    roots: &'a [UiaElement],
    el: &AxElement,
    start_time: &dyn Fn(u32) -> Option<u64>,
    target: TargetBinding,
) -> Option<&'a UiaElement> {
    /// Keeps the first match in `first` and returns the second, if any.
    fn walk<'a>(
        e: &'a UiaElement,
        el: &AxElement,
        start_time: &dyn Fn(u32) -> Option<u64>,
        target: TargetBinding,
        first: &mut Option<&'a UiaElement>,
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
            if first.is_some() {
                return Some(e);
            }
            *first = Some(e);
        }
        e.children.iter().find_map(|c| walk(c, el, start_time, target, first))
    }
    let mut first = None;
    let twin = roots.iter().find_map(|r| walk(r, el, start_time, target, &mut first));
    if twin.is_some() { None } else { first }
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
    fn locate_picks_neither_of_two_twins() {
        let (window, me) = fixture();
        let start = |pid: u32| (pid == 10).then_some(99);
        let (table, _) = element_table(&[to_ax(&window, &start)], me, [400, 300]);
        let button = table.iter().find(|e| e.role == "button").unwrap();
        let found = |roots: &[UiaElement]| locate(roots, button, &start, me).map(|e| e.handle);
        // A copy of the button with another handle, placed before or after it.
        let twin = |change: &dyn Fn(&mut UiaElement)| {
            let mut t = window.children[2].clone();
            t.handle = 7;
            change(&mut t);
            t
        };
        let with = |t: UiaElement, first: bool| {
            let mut w = window.clone();
            w.children.insert(if first { 0 } else { w.children.len() }, t);
            w
        };
        assert_eq!(found(std::slice::from_ref(&window)), Some(2));
        let same: [&dyn Fn(&mut UiaElement); 3] = [
            &|_| {},
            &|t| t.is_enabled = false,
            // One pixel apart is inside the tolerance.
            &|t| t.rect[0] += 1,
        ];
        for change in same {
            for first in [false, true] {
                assert_eq!(found(&[with(twin(change), first)]), None);
            }
        }
        // A twin inside the match, and one under another root.
        let mut nested = window.clone();
        nested.children[2].children.push(twin(&|_| {}));
        assert_eq!(found(&[nested]), None);
        assert_eq!(found(&[window.clone(), twin(&|_| {})]), None);
        assert_eq!(found(&[twin(&|_| {}), window.clone()]), None);
        // Controls: whatever tells the two apart, or keeps the copy out of
        // the walk, leaves the one button.
        let apart: [&dyn Fn(&mut UiaElement); 7] = [
            &|t| t.rect[0] += 2,
            &|t| t.automation_id = "other".into(),
            &|t| t.name = "Press me too".into(),
            &|t| t.help_text = "Help".into(),
            &|t| t.control_type = control::EDIT,
            &|t| t.is_password = true,
            &|t| t.process_id = 11,
        ];
        for change in apart {
            for first in [false, true] {
                assert_eq!(found(&[with(twin(change), first)]), Some(2));
            }
        }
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

    const ME: TargetBinding = TargetBinding {
        pid: 10,
        start_time: 99,
    };

    /// A window of the target: `window` is its handle, 0 when unknown.
    fn win(window: isize, name: &str, children: Vec<UiaElement>) -> UiaElement {
        UiaElement {
            window,
            control_type: control::WINDOW,
            name: name.into(),
            is_enabled: true,
            process_id: ME.pid,
            rect: [0, 0, 400, 300],
            children,
            ..Default::default()
        }
    }

    /// A "Save" button; `handle` tells one read of it from another.
    fn save(handle: usize) -> UiaElement {
        UiaElement {
            handle,
            control_type: control::BUTTON,
            name: "Save".into(),
            is_enabled: true,
            process_id: ME.pid,
            rect: [300, 250, 80, 30],
            ..Default::default()
        }
    }

    /// The handles of every "Save" read, in tree order.
    fn saves(roots: &[UiaElement]) -> Vec<usize> {
        fn walk(e: &UiaElement, out: &mut Vec<usize>) {
            if e.name == "Save" {
                out.push(e.handle);
            }
            e.children.iter().for_each(|c| walk(c, out));
        }
        let mut out = Vec::new();
        roots.iter().for_each(|r| walk(r, &mut out));
        out
    }

    /// The "Save" rows of the table, and the read that a lookup of the first one reaches.
    fn listed(roots: &[UiaElement]) -> (usize, Option<usize>) {
        let start = |_: u32| Some(ME.start_time);
        let nodes: Vec<_> = roots.iter().map(|r| to_ax(r, &start)).collect();
        let (table, _) = element_table(&nodes, ME, [400, 300]);
        let rows: Vec<_> = table.iter().filter(|e| e.title.as_deref() == Some("Save")).collect();
        (rows.len(), locate(roots, rows[0], &start, ME).map(|e| e.handle))
    }

    fn deduped(mut roots: Vec<UiaElement>) -> Vec<UiaElement> {
        drop_nested_windows(&mut roots);
        roots
    }

    #[test]
    fn a_dialog_listed_under_its_owner_is_read_once() {
        let dialog = |handle| win(0xD1, "Save As", vec![save(handle)]);
        let owner = || win(0xA0, "Notes", vec![save(5), dialog(11)]);
        for owner_first in [true, false] {
            let roots = if owner_first {
                vec![owner(), dialog(21)]
            } else {
                vec![dialog(21), owner()]
            };
            // As read: the dialog's button twice, so a lookup picks neither.
            assert_eq!(saves(&roots).len(), 3);
            let roots = deduped(roots);
            // The copy under the owner is gone; both roots and the owner's own button stay.
            assert_eq!(roots.len(), 2, "no root is taken out");
            let mut left = saves(&roots);
            left.sort();
            assert_eq!(left, [5, 21]);
            let names: Vec<_> = roots.iter().map(|r| r.name.as_str()).collect();
            assert_eq!(
                names,
                if owner_first {
                    ["Notes", "Save As"]
                } else {
                    ["Save As", "Notes"]
                }
            );
        }
        // With only the dialog's button, the table has one row and the lookup reaches the root's read.
        let roots = vec![win(0xA0, "Notes", vec![dialog(11)]), dialog(21)];
        assert_eq!(listed(&roots), (2, None), "as read: twins");
        assert_eq!(listed(&deduped(roots)), (1, Some(21)));
        // A dialog of the dialog, listed under both: each window once.
        let inner = |handle| win(0xD2, "Confirm", vec![save(handle)]);
        let roots = deduped(vec![
            win(0xA0, "Notes", vec![win(0xD1, "Save As", vec![inner(1)])]),
            win(0xD1, "Save As", vec![inner(2)]),
            inner(3),
        ]);
        assert_eq!((roots.len(), saves(&roots)), (3, vec![3]));
    }

    #[test]
    fn separate_windows_and_unknown_handles_are_never_merged() {
        let unchanged = |roots: Vec<UiaElement>| {
            let before = format!("{roots:?}");
            assert_eq!(format!("{:?}", deduped(roots)), before);
        };
        // One ordinary window, and a dialog read as its own root only.
        unchanged(vec![win(0xA0, "Notes", vec![save(1)])]);
        unchanged(vec![win(0xA0, "Notes", vec![]), win(0xD1, "Save As", vec![save(1)])]);
        // Two windows alike in title, role and frame are still two: twins, refused.
        let two = vec![win(0xA0, "Notes", vec![save(1)]), win(0xB0, "Notes", vec![save(2)])];
        assert_eq!(listed(&two), (2, None));
        unchanged(two);
        // The same text and frame under another handle is another window.
        unchanged(vec![
            win(0xA0, "Notes", vec![win(0xD2, "Save As", vec![save(1)])]),
            win(0xD1, "Save As", vec![save(2)]),
        ]);
        // Unknown handles (0) say nothing: on both roots, on the root, on the copy.
        for (root, copy) in [(0, 0), (0, 0xD1), (0xD1, 0)] {
            unchanged(vec![
                win(0, "Notes", vec![win(copy, "Save As", vec![save(1)])]),
                win(root, "Save As", vec![save(2)]),
            ]);
        }
        // A part of a window that reports its own window's handle stays.
        unchanged(vec![win(0xA0, "Notes", vec![win(0xA0, "Pane", vec![save(1)])])]);
    }

    #[test]
    fn the_only_readable_copy_is_never_taken_out() {
        let full = |handle| win(0xD1, "Save As", vec![save(handle), win(0, "Folders", vec![])]);
        let cut = || win(0xD1, "Save As", vec![]);
        // The dialog's own root is missing: what the owner lists is all there is.
        let roots = deduped(vec![win(0xA0, "Notes", vec![full(11)])]);
        assert_eq!(saves(&roots), [11]);
        // Its root was cut short: the fuller copy under the owner stays, and so does the root.
        for owner_first in [true, false] {
            let owner = win(0xA0, "Notes", vec![full(11)]);
            let roots = deduped(if owner_first {
                vec![owner, cut()]
            } else {
                vec![cut(), owner]
            });
            assert_eq!((roots.len(), saves(&roots)), (2, vec![11]));
            assert_eq!(listed(&roots), (1, Some(11)));
        }
        // The copy under the owner was the one cut short: the full root stays.
        let roots = deduped(vec![win(0xA0, "Notes", vec![cut()]), full(21)]);
        assert_eq!((roots.len(), saves(&roots)), (2, vec![21]));
        assert!(roots[0].children.is_empty());
    }
}
