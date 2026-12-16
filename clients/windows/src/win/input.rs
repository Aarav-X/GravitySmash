//! Input. Background mode: window messages posted to the bound target only
//! (the window under the point, or the target's focused window), checked
//! against the target's pid and start time; the pointer never moves.
//! Drive mode: SendInput records tagged with EVENT_TAG in dwExtraInfo,
//! refused while the user holds a modifier (keys the agent holds aside), kept
//! on the target's window in Private mode; what the agent holds is tracked
//! and released (`keys::drive`, `Input::release_all`).

use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use windows::Win32::Foundation::{HWND, LPARAM, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::ScreenToClient;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationTextPattern, IUIAutomationValuePattern,
    TextPatternRangeEndpoint_End, TextPatternRangeEndpoint_Start, UIA_TextPatternId, UIA_ValuePatternId,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, GetKeyboardLayout, HKL, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, IsWindowEnabled,
    KEYBD_EVENT_FLAGS, KEYBDINPUT, MAPVK_VK_TO_VSC, MOUSE_EVENT_FLAGS, MOUSEINPUT, MapVirtualKeyW, SendInput,
    VIRTUAL_KEY, VkKeyScanExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumChildWindows, GUITHREADINFO, GWL_STYLE, GetClassNameW, GetCursorPos, GetForegroundWindow, GetGUIThreadInfo,
    GetSystemMetrics, GetWindowLongPtrW, GetWindowRect, GetWindowThreadProcessId, IsChild, IsWindow, IsWindowVisible,
    PostMessageW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, WindowFromPoint,
};
use windows::core::{BOOL, BSTR};

use super::{monitor, probe};
use crate::background::{self, Msg};
use crate::keys::{self, EXTRA_INFO, Record};
use crate::winlist;

const MAX_ANCESTOR_DEPTH: usize = 40;

/// Holds what the agent holds down in drive mode (so the modifier guard skips
/// it and `release_all` lets go), plus lazy UIA and last-clicked state for
/// background typing (#1155).
#[derive(Default)]
pub struct WinInput {
    held: Held,
    uia: Option<IUIAutomation>,
    last_clicked: Option<(TargetBinding, isize)>,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("input: {what}: {e}")
}

/// The window is the bound instance's (same pid, same start time).
fn owned_by(h: HWND, target: TargetBinding) -> bool {
    !h.0.is_null() && probe::pid_of(h) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
}

fn class_name(h: HWND) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: valid out buffer; stale handles return 0.
    let n = unsafe { GetClassNameW(h, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

fn is_password_style(h: HWND) -> bool {
    let class = class_name(h);
    if !winlist::is_text_control_class(&class) {
        return false;
    }
    // SAFETY: plain style query on a valid window handle.
    let style = unsafe { GetWindowLongPtrW(h, GWL_STYLE) } as u32;
    (style & winlist::ES_PASSWORD) != 0
}

unsafe extern "system" fn collect_child(h: HWND, lparam: LPARAM) -> BOOL {
    // SAFETY: lparam is &mut Vec<HWND> passed by child_windows below.
    let out = unsafe { &mut *(lparam.0 as *mut Vec<HWND>) };
    out.push(h);
    BOOL(1)
}

fn child_windows(top: HWND, target: TargetBinding, clicked: Option<isize>) -> Vec<winlist::ChildWindow> {
    let mut hwnds: Vec<HWND> = Vec::new();
    // SAFETY: callback pushes into hwnds which outlives the call.
    let _ = unsafe {
        EnumChildWindows(
            Some(top),
            Some(collect_child),
            LPARAM(&mut hwnds as *mut Vec<HWND> as isize),
        )
    };
    let clicked_hwnd = clicked.map(probe::hwnd);
    hwnds
        .into_iter()
        .filter(|&c| owned_by(c, target))
        .map(|c| {
            let class = class_name(c);
            let text_class = winlist::is_text_control_class(&class);
            // SAFETY: plain read-only queries on an owned child window.
            let (visible, enabled, style, rect, under_clicked) = unsafe {
                let mut r = RECT::default();
                let has_rect = GetWindowRect(c, &mut r).is_ok();
                let under = clicked_hwnd.is_some_and(|ch| ch == c || IsChild(ch, c).as_bool());
                (
                    IsWindowVisible(c).as_bool(),
                    IsWindowEnabled(c).as_bool(),
                    GetWindowLongPtrW(c, GWL_STYLE) as u32,
                    if has_rect { r } else { RECT::default() },
                    under,
                )
            };
            winlist::ChildWindow {
                hwnd: c.0 as isize,
                class,
                visible,
                enabled,
                has_area: rect.right > rect.left && rect.bottom > rect.top,
                password: text_class && (style & winlist::ES_PASSWORD) != 0,
                read_only: text_class && (style & winlist::ES_READONLY) != 0,
                under_clicked,
            }
        })
        .collect()
}

/// Target window for background keys/chars: prefers thread focus/caret, then a
/// clicked text control, then a unique visible writable text child (`RichEditD2DPT`,
/// `Edit`) so outer shells like Windows 11 Notepad never swallow `WM_CHAR`.
fn focus_window(
    target: TargetBinding,
    last_clicked: Option<(TargetBinding, isize)>,
) -> Result<winlist::KeyTarget, String> {
    let windows = probe::windows();
    let top = winlist::paint_order(&windows, target)
        .last()
        .map(|(h, _)| probe::hwnd(*h))
        .ok_or("off_target_window")?;
    // A Store app's input thread is its CoreWindow's, not the frame host's.
    let top = probe::hwnd(probe::owner_of(top).1);
    // SAFETY: plain queries on a window of the target.
    unsafe {
        let thread = GetWindowThreadProcessId(top, None);
        let mut gui = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        let (focus_candidates, active) = if GetGUIThreadInfo(thread, &mut gui).is_ok() {
            let own = |h: HWND| if owned_by(h, target) { h.0 as isize } else { 0 };
            ([own(gui.hwndFocus), own(gui.hwndCaret)], own(gui.hwndActive))
        } else {
            ([0; 2], 0)
        };
        let clicked = last_clicked
            .filter(|(b, _)| *b == target)
            .map(|(_, raw)| probe::hwnd(raw))
            .filter(|&h| IsWindow(Some(h)).as_bool() && owned_by(h, target) && (h == top || IsChild(top, h).as_bool()))
            .map(|h| h.0 as isize);
        let children = if focus_candidates.iter().all(|&h| h == 0) {
            child_windows(top, target, clicked)
        } else {
            Vec::new()
        };
        let chosen = winlist::background_key_target(&focus_candidates, clicked, &children, active, top.0 as isize);
        if !owned_by(probe::hwnd(chosen.hwnd()), target) {
            return Err("off_target_window".into());
        }
        Ok(chosen)
    }
}

#[derive(Clone, Copy)]
enum TextSource {
    TextPattern,
    ValuePattern,
}

struct Readback {
    hwnd: HWND,
    element: IUIAutomationElement,
    source: TextSource,
    before: background::FieldSnapshot,
    caret_at_end: bool,
}

/// True when `el` or any same-process ancestor is a password field, or when
/// that cannot be determined (fail-closed: secrets are never read).
fn is_password_or_under(uia: &IUIAutomation, el: &IUIAutomationElement, pid: u32) -> bool {
    // SAFETY: read-only UIA queries on a live element from this thread's client.
    unsafe {
        if el.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true) {
            return true;
        }
        let Ok(walker) = uia.RawViewWalker() else {
            return true;
        };
        let mut cur = el.clone();
        for _ in 0..MAX_ANCESTOR_DEPTH {
            let Ok(parent) = walker.GetParentElement(&cur) else {
                return false;
            };
            let Ok(parent_pid) = parent.CurrentProcessId() else {
                return true;
            };
            if parent_pid as u32 != pid {
                return false;
            }
            if parent.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true) {
                return true;
            }
            cur = parent;
        }
        true
    }
}

fn read_text_pattern(tp: &IUIAutomationTextPattern) -> Option<(String, Option<String>, bool)> {
    let cap = (background::MAX_READBACK_CHARS + 1) as i32;
    // SAFETY: read-only UIA TextPattern queries on a verified non-password element.
    unsafe {
        let doc = tp.DocumentRange().ok()?;
        let doc_text = doc.GetText(cap).ok()?.to_string();
        if doc_text.chars().count() > background::MAX_READBACK_CHARS {
            return None;
        }
        let (selection, caret_at_end) = match tp.GetSelection() {
            Ok(arr) if arr.Length().ok() == Some(1) => {
                let sel_range = arr.GetElement(0).ok()?;
                let sel = sel_range.GetText(cap).ok()?.to_string();
                if sel.chars().count() > background::MAX_READBACK_CHARS {
                    return None;
                }
                let at_end = sel.is_empty()
                    && doc.Clone().is_ok_and(|tail| {
                        tail.MoveEndpointByRange(
                            TextPatternRangeEndpoint_Start,
                            &sel_range,
                            TextPatternRangeEndpoint_End,
                        )
                        .is_ok()
                            && tail.GetText(2).ok().is_some_and(|t| {
                                let s = t.to_string();
                                s.is_empty() || s == "\r"
                            })
                    });
                (Some(sel), at_end)
            }
            _ => (None, false),
        };
        Some((doc_text, selection, caret_at_end))
    }
}

fn read_value_pattern(el: &IUIAutomationElement) -> Option<String> {
    // SAFETY: read-only UIA ValuePattern query on a verified non-password element.
    unsafe {
        let vp = el
            .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            .ok()?;
        let val = vp.CurrentValue().ok()?.to_string();
        (val.chars().count() <= background::MAX_READBACK_CHARS).then_some(val)
    }
}

impl Readback {
    fn read_after(&self, uia: &IUIAutomation, target: TargetBinding) -> Option<String> {
        // SAFETY: plain validity/ownership/privacy checks before reading.
        unsafe {
            if !IsWindow(Some(self.hwnd)).as_bool() || !owned_by(self.hwnd, target) || is_password_style(self.hwnd) {
                return None;
            }
            let pid = self.element.CurrentProcessId().ok()? as u32;
            if pid != target.pid || probe::start_time(pid) != Some(target.start_time) {
                return None;
            }
            if is_password_or_under(uia, &self.element, pid) {
                return None;
            }
        }
        match self.source {
            TextSource::TextPattern => {
                // SAFETY: read-only pattern query on the previously verified element.
                let tp = unsafe {
                    self.element
                        .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
                }
                .ok()?;
                read_text_pattern(&tp).map(|(text, _, _)| text)
            }
            TextSource::ValuePattern => read_value_pattern(&self.element),
        }
    }
}

fn post(h: HWND, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    // SAFETY: PostMessageW copies the values; the window was checked to be the target's.
    unsafe { PostMessageW(Some(h), msg, WPARAM(wparam), LPARAM(lparam)) }.map_err(err("post"))
}

impl WinInput {
    fn uia(&mut self) -> Option<&IUIAutomation> {
        if self.uia.is_none() {
            // SAFETY: COM (MTA) is initialized by win::init; failure only skips readback.
            self.uia = unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER) }.ok();
        }
        self.uia.as_ref()
    }

    fn begin_readback(&mut self, h: HWND, target: TargetBinding) -> Option<Readback> {
        if is_password_style(h) {
            return None;
        }
        let uia = self.uia()?;
        // SAFETY: read-only UIA queries; password fields and other processes are refused.
        let el = unsafe { uia.ElementFromHandle(h) }.ok()?;
        let pid = unsafe { el.CurrentProcessId() }.ok()? as u32;
        if pid != target.pid || probe::start_time(pid) != Some(target.start_time) {
            return None;
        }
        let control_type = unsafe { el.CurrentControlType() }.ok()?.0;
        if !background::reads_back_control(control_type) || is_password_or_under(uia, &el, pid) {
            return None;
        }
        if let Ok(tp) = unsafe { el.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId) } {
            let (text, selection, caret_at_end) = read_text_pattern(&tp)?;
            return Some(Readback {
                hwnd: h,
                element: el,
                source: TextSource::TextPattern,
                before: background::FieldSnapshot { text, selection },
                caret_at_end,
            });
        }
        let text = read_value_pattern(&el)?;
        Some(Readback {
            hwnd: h,
            element: el,
            source: TextSource::ValuePattern,
            before: background::FieldSnapshot { text, selection: None },
            caret_at_end: false,
        })
    }

    fn try_value_fallback(&self, rb: &Readback, expected: &str, target: TargetBinding) -> bool {
        let Some(uia) = self.uia.as_ref() else {
            return false;
        };
        // SAFETY: ownership and fail-closed password checks precede any UIA write.
        unsafe {
            if !IsWindow(Some(rb.hwnd)).as_bool() || !owned_by(rb.hwnd, target) || is_password_style(rb.hwnd) {
                return false;
            }
            if is_password_or_under(uia, &rb.element, target.pid) {
                return false;
            }
            let Ok(vp) = rb
                .element
                .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            else {
                return false;
            };
            if vp.CurrentIsReadOnly().map(|b| b.as_bool()).unwrap_or(true) {
                return false;
            }
            let Ok(cur) = vp.CurrentValue() else {
                return false;
            };
            let strip_cr = matches!(rb.source, TextSource::TextPattern) && rb.before.text.ends_with('\r');
            let Some(next) = background::value_fallback_text(&cur.to_string(), expected, rb.caret_at_end, strip_cr)
            else {
                return false;
            };
            if vp.SetValue(&BSTR::from(next.as_str())).is_err() {
                return false;
            }
        }
        background::verify_typed(&rb.before, expected, &mut || rb.read_after(uia, target), &mut |ms| {
            std::thread::sleep(Duration::from_millis(ms))
        })
        .is_ok()
    }

    fn resolve_key_hwnd(
        focus: &mut Option<HWND>,
        target: TargetBinding,
        last_clicked: Option<(TargetBinding, isize)>,
        reject_ambiguous: bool,
    ) -> Result<HWND, String> {
        if let Some(h) = *focus {
            return Ok(h);
        }
        let chosen = focus_window(target, last_clicked)?;
        if reject_ambiguous && matches!(chosen, winlist::KeyTarget::AmbiguousText(_)) {
            return Err("type_not_delivered: target window has multiple text fields; click one first".into());
        }
        Ok(*focus.insert(probe::hwnd(chosen.hwnd())))
    }

    fn background(&mut self, events: &[PlannedEvent], target: TargetBinding) -> Result<&'static str, String> {
        let msgs = background::messages(events)?;
        let expected = background::readback_target(events);
        let has_unicode = background::has_unicode_text(events);
        let mut focus: Option<HWND> = None;
        let mut readback: Option<Readback> = None;

        if has_unicode && expected.is_some() {
            let h = Self::resolve_key_hwnd(&mut focus, target, self.last_clicked, true)?;
            readback = self.begin_readback(h, target);
        }

        for m in msgs {
            match m {
                Msg::Mouse { msg, x, y, wparam } => {
                    let screen = POINT {
                        x: x.floor() as i32,
                        y: y.floor() as i32,
                    };
                    // SAFETY: plain queries; the result is checked before use.
                    let h = unsafe { WindowFromPoint(screen) };
                    if !owned_by(h, target) {
                        return Err("off_target_window".into());
                    }
                    if matches!(
                        msg,
                        background::WM_LBUTTONDOWN | background::WM_RBUTTONDOWN | background::WM_MBUTTONDOWN
                    ) {
                        self.last_clicked = Some((target, h.0 as isize));
                        focus = None;
                    }
                    let mut client = screen;
                    // SAFETY: valid window and out pointer.
                    unsafe {
                        let _ = ScreenToClient(h, &mut client);
                    }
                    post(h, msg, wparam, background::point_lparam(client.x, client.y))?;
                }
                Msg::Wheel { msg, x, y, delta } => {
                    let screen = POINT {
                        x: x.floor() as i32,
                        y: y.floor() as i32,
                    };
                    // SAFETY: as above.
                    let h = unsafe { WindowFromPoint(screen) };
                    if !owned_by(h, target) {
                        return Err("off_target_window".into());
                    }
                    post(
                        h,
                        msg,
                        ((delta as u16) as usize) << 16,
                        background::point_lparam(screen.x, screen.y),
                    )?;
                }
                Msg::Key { msg, vk } => {
                    let h = Self::resolve_key_hwnd(&mut focus, target, self.last_clicked, has_unicode)?;
                    // SAFETY: a pure mapping call.
                    let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) };
                    let extended = keys::EXTENDED_VKS.contains(&vk);
                    post(h, msg, vk as usize, background::key_lparam(msg, scan, extended))?;
                }
                Msg::Char { unit } => {
                    let h = Self::resolve_key_hwnd(&mut focus, target, self.last_clicked, true)?;
                    post(h, background::WM_CHAR, unit as usize, 1)?;
                }
                Msg::Sleep { ms } => std::thread::sleep(Duration::from_millis(ms)),
            }
        }

        if let (Some(expected), Some(rb)) = (expected.as_deref(), readback) {
            let verify_res = {
                let Some(uia) = self.uia.as_ref() else {
                    return Ok("pid-events");
                };
                background::verify_typed(&rb.before, expected, &mut || rb.read_after(uia, target), &mut |ms| {
                    std::thread::sleep(Duration::from_millis(ms))
                })
            };
            if let Err(err) = verify_res {
                let unchanged = self
                    .uia
                    .as_ref()
                    .and_then(|uia| rb.read_after(uia, target))
                    .is_some_and(|after| background::is_unchanged(&rb.before.text, &after));
                if unchanged && self.try_value_fallback(&rb, expected, target) {
                    return Ok("ax-value");
                }
                return Err(err);
            }
        }
        Ok("pid-events")
    }
}

fn input(r: &Record) -> Option<INPUT> {
    Some(match *r {
        Record::Mouse { dx, dy, data, flags } => INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data as u32,
                    dwFlags: MOUSE_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Key { vk, scan, flags } => INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: scan,
                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Sleep { .. } => return None,
    })
}

/// One SendInput call; returns how many records Windows accepted.
fn send(records: &[Record]) -> usize {
    let inputs: Vec<INPUT> = records.iter().filter_map(input).collect();
    if inputs.is_empty() {
        return records.len();
    }
    // SAFETY: a slice of fully initialized INPUT records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) as usize }
}

/// The virtual screen and the foreground thread's keyboard layout.
fn screen_and_layout() -> (keys::VirtualScreen, HKL) {
    // SAFETY: system metrics and the foreground thread's layout are plain reads.
    unsafe {
        let screen = [
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        ];
        let thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        (screen, GetKeyboardLayout(thread))
    }
}

fn layout_fn(layout: HKL) -> impl Fn(char) -> Option<i16> {
    move |c| {
        let mut units = [0u16; 2];
        // SAFETY: VkKeyScanExW is a pure lookup in the layout.
        (c.encode_utf16(&mut units).len() == 1).then(|| unsafe { VkKeyScanExW(units[0], layout) })
    }
}

impl WinInput {
    fn drive(&mut self, events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<&'static str, String> {
        // SAFETY: GetAsyncKeyState only reads key state.
        keys::modifier_guard(
            &|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0,
            &keys::held_vks(&self.held),
        )?;
        if let Some(target) = target {
            // Private mode: the pointer and the keys stay on the bound app,
            // as in background mode. Checked before anything is sent.
            let mut cursor = POINT::default();
            // SAFETY: plain reads; results are checked before use.
            let (cursor, front) = unsafe {
                let _ = GetCursorPos(&mut cursor);
                (cursor, GetForegroundWindow())
            };
            let on_target = |x: f64, y: f64| {
                // SAFETY: a plain query; the window is checked against the target.
                owned_by(
                    unsafe {
                        WindowFromPoint(POINT {
                            x: x.floor() as i32,
                            y: y.floor() as i32,
                        })
                    },
                    target,
                )
            };
            keys::require_on_target(
                events,
                (cursor.x as f64, cursor.y as f64),
                &on_target,
                owned_by(front, target),
            )?;
        }
        let (screen, layout) = screen_and_layout();
        // Checked again before each typed character after the first (#939
        // review): Esc, a takeover, a held modifier or another window in
        // front stops the line within one pause.
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // SAFETY: a plain read.
        let front = || unsafe { GetForegroundWindow() }.0 as isize;
        let on_target = |w: isize| target.is_none_or(|t| owned_by(HWND(w as *mut _), t));
        let mut watch = keys::TypingWatch::new(&user_input, &modifiers, &front, &on_target);
        keys::drive(
            events,
            screen,
            &layout_fn(layout),
            &mut self.held,
            &mut send,
            &mut |ms| std::thread::sleep(Duration::from_millis(ms)),
            &mut |ms, held| {
                std::thread::sleep(Duration::from_millis(ms));
                watch.check(held)
            },
        )?;
        Ok("hid-events")
    }
}

impl Input for WinInput {
    fn name(&self) -> &'static str {
        "win32"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => self.background(events, target.ok_or("no_target_app")?),
            Mode::Drive => self.drive(events, target),
            Mode::DryRun | Mode::Guide => Err("bad_command: nothing is posted in this mode".into()),
        }
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::release_records)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::let_go_records)
    }
}

type Records = fn(&Held, keys::VirtualScreen, &dyn Fn(char) -> Option<i16>) -> Vec<keys::Record>;

impl WinInput {
    fn release_with(&mut self, records_for: Records) -> Result<Vec<String>, String> {
        if self.held.is_empty() {
            return Ok(Vec::new());
        }
        let names = self.held.names();
        let (screen, layout) = screen_and_layout();
        let records = records_for(&self.held, screen, &layout_fn(layout));
        // Forget them either way: retrying a blocked release would only repeat.
        self.held.clear();
        if send(&records) < records.len() {
            return Err(format!("input: Windows blocked releasing {}", names.join(", ")));
        }
        Ok(names)
    }
}
