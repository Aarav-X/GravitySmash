//! UI Automation on the bound target only: ElementFromHandleBuildCache on each
//! of the target's top-level windows with one cache request (control view,
//! subtree), then `uia::to_ax`. Field values are read afterwards for plain
//! text fields only; a password field, and anything under one, is never read.
//!
//! A Store app is read from its CoreWindow (winlist::owner), never from the
//! frame host that draws every Store app.
//!
//! Acting never touches the pointer: InvokePattern, TogglePattern,
//! SelectionItemPattern, ExpandCollapsePattern, ValuePattern.SetValue and
//! SetFocus on the element the session picked from the table, and as the last
//! press choice LegacyIAccessible DoDefaultAction (classic Win32 controls with
//! none of those patterns). One action is chosen in `uia::plan_act`; never a
//! password field.

use std::time::{Duration, Instant};

use freefall_client_core::backend::{Accessibility, AxAction};
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::AxElement;
use windows::Win32::Foundation::RECT;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::System::Variant::{VARIANT, VT_BOOL, VariantClear};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomation2, IUIAutomationCacheRequest, IUIAutomationCondition,
    IUIAutomationElement, IUIAutomationExpandCollapsePattern, IUIAutomationInvokePattern,
    IUIAutomationLegacyIAccessiblePattern, IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern,
    IUIAutomationValuePattern, TreeScope_Subtree, UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId,
    UIA_ControlTypePropertyId, UIA_ExpandCollapsePatternId, UIA_HelpTextPropertyId, UIA_InvokePatternId,
    UIA_IsEnabledPropertyId, UIA_IsOffscreenPropertyId, UIA_IsPasswordPropertyId, UIA_LegacyIAccessiblePatternId,
    UIA_NamePropertyId, UIA_NativeWindowHandlePropertyId, UIA_PROPERTY_ID, UIA_ProcessIdPropertyId,
    UIA_SelectionItemPatternId, UIA_TogglePatternId, UIA_ValuePatternId, UIA_WindowIsModalPropertyId,
};
use windows::Win32::UI::WindowsAndMessaging::{GW_OWNER, GetForegroundWindow, GetWindow, GetWindowRect};
use windows::core::{BSTR, Interface};

use super::probe;
use crate::uia::{self, Patterns, UiaAct, UiaElement, property};
use crate::winlist;

// The pure module's ids are the SDK's: checked when this compiles for Windows.
const _: () = {
    assert!(UIA_BoundingRectanglePropertyId.0 == property::BOUNDING_RECTANGLE);
    assert!(UIA_ProcessIdPropertyId.0 == property::PROCESS_ID);
    assert!(UIA_ControlTypePropertyId.0 == property::CONTROL_TYPE);
    assert!(UIA_NamePropertyId.0 == property::NAME);
    assert!(UIA_IsEnabledPropertyId.0 == property::IS_ENABLED);
    assert!(UIA_AutomationIdPropertyId.0 == property::AUTOMATION_ID);
    assert!(UIA_HelpTextPropertyId.0 == property::HELP_TEXT);
    assert!(UIA_IsPasswordPropertyId.0 == property::IS_PASSWORD);
    assert!(UIA_NativeWindowHandlePropertyId.0 == property::NATIVE_WINDOW_HANDLE);
    assert!(UIA_IsOffscreenPropertyId.0 == property::IS_OFFSCREEN);
    assert!(UIA_WindowIsModalPropertyId.0 == property::WINDOW_IS_MODAL);
};

/// ES_MULTILINE: a classic Win32 edit that takes several lines.
const ES_MULTILINE: i32 = 0x0004;

/// Does the classic Win32 edit `hwnd` have ES_MULTILINE?
fn native_multiline(hwnd: isize) -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{GWL_STYLE, GetWindowLongW};
    // SAFETY: a plain style read; 0 for a window that is gone.
    hwnd != 0 && unsafe { GetWindowLongW(probe::hwnd(hwnd), GWL_STYLE) } & ES_MULTILINE != 0
}

/// UIA timeout so an unresponsive app fails closed promptly instead of
/// stalling the capture loop for Windows' default 20 s timeout.
const UIA_TIMEOUT_MS: u32 = 800;

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("uia: {what}: {e}")
}

/// A cached element of the target, as `uia::read_subtree` walks it (#1591),
/// skipping nested duplicate top-level roots already opened in `all_roots` (#1451).
struct CachedElement<'a> {
    el: IUIAutomationElement,
    current_root: isize,
    all_roots: &'a [isize],
}

impl<'a> uia::Cached for CachedElement<'a> {
    fn is_offscreen(&self) -> Option<bool> {
        // SAFETY: a cached read on an element from this thread's UIA client.
        unsafe { self.el.CachedIsOffscreen() }.ok().map(|b| b.as_bool())
    }

    fn is_password(&self) -> bool {
        // SAFETY: as above.
        unsafe { self.el.CachedIsPassword() }
            .map(|b| b.as_bool())
            .unwrap_or(true) // unknown: treat as secret
    }

    fn rect(&self) -> [i64; 4] {
        // SAFETY: as above.
        let r = unsafe { self.el.CachedBoundingRectangle() }.unwrap_or_default();
        [
            r.left as i64,
            r.top as i64,
            (r.right - r.left) as i64,
            (r.bottom - r.top) as i64,
        ]
    }

    fn children(&self) -> impl Iterator<Item = Self> {
        // SAFETY: as above; the list is the element's cached children.
        let list = unsafe { self.el.GetCachedChildren() }.ok();
        let n = list.as_ref().and_then(|l| unsafe { l.Length() }.ok()).unwrap_or(0);
        let current_root = self.current_root;
        let all_roots = self.all_roots;
        (0..n).filter_map(move |i| {
            let child = unsafe { list.as_ref()?.GetElement(i) }.ok()?;
            let native_hwnd = unsafe { child.CachedNativeWindowHandle() }
                .map(|h| h.0 as isize)
                .unwrap_or(0);
            if uia::is_duplicate_root(native_hwnd, current_root, all_roots) {
                return None;
            }
            Some(CachedElement {
                el: child,
                current_root,
                all_roots,
            })
        })
    }
}

pub struct WinAx {
    /// Background mode (#747): focus-stealing UIA actions are refused.
    background: bool,
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    secure_cache: IUIAutomationCacheRequest,
    secure_cond: IUIAutomationCondition,
    /// Live elements of the last read, indexed by `UiaElement::handle`.
    store: Vec<IUIAutomationElement>,
    last: Vec<UiaElement>,
    /// DPI of the window being read (for `uia::looks_multiline`).
    dpi: u32,
    /// Last successful password-field scan: when, of which root handles, their rects.
    secure_scan: Option<(Instant, Vec<isize>, Vec<[f64; 4]>)>,
}

impl WinAx {
    pub fn new(background: bool) -> Result<WinAx, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation"))?;
            if let Ok(uia2) = uia.cast::<IUIAutomation2>() {
                let _ = uia2.SetTransactionTimeout(UIA_TIMEOUT_MS);
                let _ = uia2.SetConnectionTimeout(UIA_TIMEOUT_MS);
            }
            let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
            for id in property::CACHED {
                cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(err("cache property"))?;
            }
            cache.SetTreeScope(TreeScope_Subtree).map_err(err("tree scope"))?;
            cache
                .SetTreeFilter(&uia.ControlViewCondition().map_err(err("control view"))?)
                .map_err(err("tree filter"))?;
            let secure_cache = uia.CreateCacheRequest().map_err(err("secure cache request"))?;
            secure_cache
                .AddProperty(UIA_BoundingRectanglePropertyId)
                .map_err(err("secure cache property"))?;
            let is_password = uia
                .CreatePropertyCondition(UIA_IsPasswordPropertyId, &VARIANT::from(true))
                .map_err(err("password condition"))?;
            let on_screen = uia
                .CreatePropertyCondition(UIA_IsOffscreenPropertyId, &VARIANT::from(false))
                .map_err(err("on-screen condition"))?;
            let secure_cond = uia
                .CreateAndCondition(&is_password, &on_screen)
                .map_err(err("secure condition"))?;
            Ok(WinAx {
                background,
                uia,
                cache,
                secure_cache,
                secure_cond,
                store: Vec::new(),
                last: Vec::new(),
                dpi: 96,
                secure_scan: None,
            })
        }
    }

    /// One cached element to the pure struct; its value read only when allowed.
    fn read(&mut self, cached: &CachedElement<'_>, under_password: bool) -> UiaElement {
        let (is_password, rect) = (uia::Cached::is_password(cached), uia::Cached::rect(cached));
        let e = &cached.el;
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let native_hwnd = e.CachedNativeWindowHandle().map(|h| h.0 as isize).unwrap_or(0);
            let control_type = e.CachedControlType().map(|c| c.0).unwrap_or(0); // unknown: "group", never listed as a control
            let multiline = control_type == uia::control::EDIT
                && uia::looks_multiline(native_multiline(native_hwnd), rect[3], self.dpi);
            // WindowPattern.IsModal: a window that is not modal, or anything
            // that is not a window, reads false (the property's default).
            let is_modal = control_type == uia::control::WINDOW
                && e.GetCachedPropertyValue(UIA_WindowIsModalPropertyId)
                    .is_ok_and(|mut v| {
                        let inner = &v.Anonymous.Anonymous;
                        let modal = inner.vt == VT_BOOL && inner.Anonymous.boolVal.0 != 0;
                        let _ = VariantClear(&mut v);
                        modal
                    });
            let mut out = UiaElement {
                handle: self.store.len(),
                control_type,
                name: e.CachedName().map(|s| s.to_string()).unwrap_or_default(),
                automation_id: e.CachedAutomationId().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CachedHelpText().map(|s| s.to_string()).unwrap_or_default(),
                is_enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(false),
                is_password,
                multiline,
                is_modal,
                process_id: e.CachedProcessId().unwrap_or(0) as u32,
                // Screen rect for now; mapped to frame pixels by `tree`.
                rect,
                ..Default::default()
            };
            self.store.push(e.clone());
            if uia::reads_value(control_type, is_password, under_password)
                && let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                && let Ok(v) = p.CurrentValue()
            {
                out.value = Some(uia::clip_value(&v.to_string()));
            }
            out
        }
    }

    fn patterns(e: &IUIAutomationElement) -> Patterns {
        // SAFETY: pattern queries on a live element; failures mean "not supported".
        unsafe {
            Patterns {
                invoke: e
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .is_ok(),
                toggle: e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .is_ok(),
                selection_item: e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .is_ok(),
                expand_collapse: e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .is_ok(),
                value: e
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .is_ok(),
                default_action: e
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.CurrentDefaultAction())
                    .is_ok_and(|a| !a.is_empty()),
            }
        }
    }
}

fn map_rects(e: &mut UiaElement, region: [f64; 4], frame: [u32; 2]) {
    let r = e.rect;
    e.rect = uia::frame_rect([r[0] as f64, r[1] as f64, r[2] as f64, r[3] as f64], region, frame);
    for c in &mut e.children {
        map_rects(c, region, frame);
    }
}

impl Accessibility for WinAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.store.clear();
        self.last.clear();
        if probe::start_time(target.pid) != Some(target.start_time) {
            return Err("uia: the target app exited".into());
        }
        // Only the target's own top-level windows: no other process is read.
        // File Explorer's desktop and taskbars are left out (winlist::ax_windows).
        let windows = probe::windows();
        let classes: Vec<(isize, String)> = winlist::paint_order(&windows, target)
            .into_iter()
            .rev()
            .map(|(hwnd, _)| (hwnd, probe::class_name(probe::hwnd(hwnd))))
            .collect();
        let classes: Vec<(isize, &str)> = classes.iter().map(|(h, c)| (*h, c.as_str())).collect();
        let mut opened: Vec<(isize, isize, IUIAutomationElement)> = Vec::new();
        for hwnd in winlist::ax_windows(&classes) {
            // A Store app is read from its CoreWindow: the frame around it
            // belongs to the frame host, and to_ax drops other processes' nodes.
            let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid {
                continue; // changed owner between the list and the read
            }
            // SAFETY: a window of the target, checked just above.
            let el = match unsafe { self.uia.ElementFromHandleBuildCache(probe::hwnd(root), &self.cache) } {
                Ok(r) => r,
                Err(_) => continue, // closed between the list and the read
            };
            opened.push((hwnd, root, el));
        }
        let mut all_roots: Vec<isize> = Vec::with_capacity(opened.len() * 2);
        for &(hwnd, root, _) in &opened {
            all_roots.push(root);
            if hwnd != root {
                all_roots.push(hwnd);
            }
        }
        let mut budget = uia::Budget::default();
        for (hwnd, root, el) in opened {
            // SAFETY: a plain DPI read of a live window (0 if it is gone).
            self.dpi = unsafe { windows::Win32::UI::HiDpi::GetDpiForWindow(probe::hwnd(hwnd)) };
            let root_el = CachedElement {
                el,
                current_root: root,
                all_roots: &all_roots,
            };
            let mut read = |e: &CachedElement<'_>, under_password| self.read(e, under_password);
            let Some(mut e) = uia::read_subtree(&root_el, false, 0, None, &mut budget, &mut read) else {
                continue;
            };
            // For uia::layer: a popup menu is a top-level window of its own,
            // and a dialog of another window has that window as its owner.
            e.top_level = true;
            // SAFETY: a window handle of the target; GetWindow only reads it.
            e.owned = unsafe { GetWindow(probe::hwnd(hwnd), GW_OWNER) }.is_ok_and(|o| !o.is_invalid());
            map_rects(&mut e, region, frame);
            self.last.push(e);
        }
        let start = probe::memo_start_time();
        Ok(self.last.iter().map(|e| uia::to_ax(e, &start)).collect())
    }

    fn secure_fields(&mut self, target: Option<TargetBinding>) -> Result<Vec<[f64; 4]>, String> {
        self.secure(target)
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let start = probe::memo_start_time();
        let found = uia::locate(&self.last, element, &start, target)
            .ok_or("stale_target")?
            .clone();
        let live = self.store.get(found.handle).ok_or("stale_target")?.clone();
        let mut e = found;
        e.patterns = Self::patterns(&live);
        // The current text, to append to (never read for a password field:
        // plan_act refuses those before anything is read or written).
        let current = if matches!(action, AxAction::Insert(_)) && !e.is_password {
            // SAFETY: ValuePattern on a live, non-password element of the target.
            unsafe {
                let p = live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .ok();
                if let Some(p) = &p
                    && p.CurrentIsReadOnly().map(|b| b.as_bool()).unwrap_or(true)
                {
                    return Err("bad_command: the field is read-only".into());
                }
                p.and_then(|p| p.CurrentValue().ok()).map(|v| v.to_string())
            }
        } else {
            None
        };
        let act = uia::plan_act(&e, action, current.as_deref(), self.background)?;
        // SAFETY: pattern calls on a live element of the bound target.
        unsafe {
            match &act {
                UiaAct::Invoke => live
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .and_then(|p| p.Invoke()),
                UiaAct::Toggle => live
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .and_then(|p| p.Toggle()),
                UiaAct::Select => live
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .and_then(|p| p.Select()),
                UiaAct::Expand => live
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .and_then(|p| p.Expand()),
                UiaAct::DefaultAction => live
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.DoDefaultAction()),
                UiaAct::Focus => live.SetFocus(),
                UiaAct::SetValue(v) => live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .and_then(|p| p.SetValue(&BSTR::from(v.as_str()))),
            }
        }
        .map_err(err("act"))?;
        Ok(act.via())
    }
}

fn rect_to_array(r: RECT) -> [f64; 4] {
    [
        r.left as f64,
        r.top as f64,
        (r.right - r.left) as f64,
        (r.bottom - r.top) as f64,
    ]
}

fn screen_rect(e: &IUIAutomationElement) -> Option<[f64; 4]> {
    // SAFETY: live read of an element's bounds only (never a value).
    unsafe { e.CurrentBoundingRectangle() }.ok().map(rect_to_array)
}

impl WinAx {
    /// On-screen password field bounds under one root window handle in a single
    /// cached UIA round-trip. Any UIA error returns `Err(())` so the caller can
    /// fail closed for that window.
    fn read_window_secure(&self, root: isize) -> Result<Vec<[f64; 4]>, ()> {
        // SAFETY: UIA queries on this thread's client; only IsPassword,
        // IsOffscreen, and BoundingRectangle are read.
        unsafe {
            let element = self.uia.ElementFromHandle(probe::hwnd(root)).map_err(|_| ())?;
            let found = element
                .FindAllBuildCache(TreeScope_Subtree, &self.secure_cond, &self.secure_cache)
                .map_err(|_| ())?;
            let n = found.Length().map_err(|_| ())?.max(0) as usize;
            let mut out = Vec::with_capacity(n.min(uia::SECURE_SCAN_LIMIT));
            for i in 0..n {
                if out.len() >= uia::SECURE_SCAN_LIMIT {
                    break;
                }
                let r = found
                    .GetElement(i as i32)
                    .and_then(|e| e.CachedBoundingRectangle())
                    .map(rect_to_array)
                    .map_err(|_| ())?;
                if uia::maskable(r) {
                    out.push(r);
                }
            }
            Ok(out)
        }
    }

    /// Password fields under `targets` (`(root_hwnd, fallback_window_rect)`):
    /// bounds only, at most `SECURE_SCAN_LIMIT`, reused for `SECURE_SCAN_TTL_MS`
    /// when every window scanned cleanly. An unreadable or timed-out window
    /// blacks out its whole rect for this frame and skips caching.
    fn scan_secure(&mut self, targets: Vec<(isize, Option<[f64; 4]>)>) -> Vec<[f64; 4]> {
        let roots: Vec<isize> = targets.iter().map(|(root, _)| *root).collect();
        if let Some((at, of, rects)) = &self.secure_scan
            && *of == roots
            && at.elapsed() < Duration::from_millis(uia::SECURE_SCAN_TTL_MS)
        {
            return rects.clone();
        }
        let scans: Vec<uia::WindowSecureScan> = targets
            .into_iter()
            .map(|(root, window_rect)| uia::WindowSecureScan {
                window_rect,
                fields: self.read_window_secure(root),
            })
            .collect();
        let (rects, cacheable) = uia::collect_secure_rects(&scans);
        self.secure_scan = cacheable.then(|| (Instant::now(), roots, rects.clone()));
        rects
    }

    /// See `Accessibility::secure_fields`.
    fn secure(&mut self, target: Option<TargetBinding>) -> Result<Vec<[f64; 4]>, String> {
        // The focused element, whatever process it is in: fails closed.
        // SAFETY: live reads of IsPassword and the bounds, never a value.
        let focused = unsafe { self.uia.GetFocusedElement() }.ok().map(|e| uia::FocusedRead {
            is_password: unsafe { e.CurrentIsPassword() }.ok().map(|b| b.as_bool()),
            rect: screen_rect(&e),
        });
        let mut rects: Vec<[f64; 4]> = uia::focused_secure(focused.as_ref())?.into_iter().collect();
        // Other password fields: of the target's windows in Private mode, or
        // of the window in front on the full screen (resolving Store apps to
        // their CoreWindow in both modes).
        let targets: Vec<(isize, Option<[f64; 4]>)> = match target {
            Some(t) => winlist::paint_order(&probe::windows(), t)
                .into_iter()
                .filter_map(|(hwnd, rect)| {
                    let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
                    (pid == t.pid && probe::start_time(pid) == Some(t.start_time)).then_some((root, Some(rect)))
                })
                .collect(),
            None => {
                // SAFETY: plain window queries; null handle means no window in front.
                let front = unsafe { GetForegroundWindow() };
                if front.0.is_null() {
                    Vec::new()
                } else {
                    let (_, root) = probe::owner_of(front);
                    let mut r = RECT::default();
                    let window_rect = unsafe { GetWindowRect(front, &mut r) }.ok().map(|()| rect_to_array(r));
                    vec![(root, window_rect)]
                }
            }
        };
        rects.extend(self.scan_secure(targets));
        Ok(rects)
    }
}
