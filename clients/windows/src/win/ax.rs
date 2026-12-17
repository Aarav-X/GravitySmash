//! UI Automation on the bound target only: ElementFromHandleBuildCache on each
//! of the target's top-level windows with one cache request (control view,
//! subtree), then `uia::to_ax`. Field values are read afterwards for plain
//! text fields only; a password field, and anything under one, is never read.
//!
//! Every call is bounded by IUIAutomation2's timeouts and one read by
//! `uia::TREE_BUDGET` (`uia::Read`): an app that does not answer fails the
//! read with `uia::NOT_RESPONDING` instead of stalling it, and an action
//! call it does not answer with `uia::MAY_HAVE_ACTED`.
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

use std::time::Instant;

use freefall_client_core::backend::{Accessibility, AxAction};
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::AxElement;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, CUIAutomation8, IUIAutomation, IUIAutomation2, IUIAutomationCacheRequest, IUIAutomationElement,
    IUIAutomationExpandCollapsePattern, IUIAutomationInvokePattern, IUIAutomationLegacyIAccessiblePattern,
    IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern, IUIAutomationValuePattern, TreeScope_Subtree,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ControlTypePropertyId, UIA_E_TIMEOUT,
    UIA_ExpandCollapsePatternId, UIA_HelpTextPropertyId, UIA_InvokePatternId, UIA_IsEnabledPropertyId,
    UIA_IsPasswordPropertyId, UIA_LegacyIAccessiblePatternId, UIA_NamePropertyId, UIA_PATTERN_ID, UIA_PROPERTY_ID,
    UIA_ProcessIdPropertyId, UIA_SelectionItemPatternId, UIA_TogglePatternId, UIA_ValuePatternId,
};
use windows::core::{BSTR, Interface};

use super::probe;
use crate::uia::{self, Patterns, TimedOut, UiaAct, UiaElement, property};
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
    assert!(UIA_E_TIMEOUT == uia::UIA_E_TIMEOUT);
};

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| {
        if uia::timed_out(e.code().0) {
            uia::NOT_RESPONDING.into()
        } else {
            format!("uia: {what}: {e}")
        }
    }
}

/// A call's result as a read or an action uses it: `Err(TimedOut)` when the
/// app did not answer in time, `Ok(None)` for any other failure (the element
/// is gone, the pattern is not supported).
fn answered<T>(result: windows::core::Result<T>) -> Result<Option<T>, TimedOut> {
    match result {
        Ok(v) => Ok(Some(v)),
        Err(e) if uia::timed_out(e.code().0) => Err(TimedOut),
        Err(_) => Ok(None),
    }
}

/// The UI Automation client: CUIAutomation8 with the timeouts of
/// `uia::CONNECTION_TIMEOUT_MS` and `uia::TRANSACTION_TIMEOUT_MS`, or, where
/// IUIAutomation2 is missing, CUIAutomation with UI Automation's own.
///
/// # Safety
/// COM is initialized on this thread.
unsafe fn automation() -> Result<IUIAutomation, String> {
    // SAFETY: COM is initialized; the timeouts are plain setters.
    unsafe {
        if let Ok(uia) = CoCreateInstance::<_, IUIAutomation2>(&CUIAutomation8, None, CLSCTX_INPROC_SERVER) {
            // A timeout that cannot be set leaves UI Automation's default.
            let _ = uia.SetConnectionTimeout(uia::CONNECTION_TIMEOUT_MS);
            let _ = uia.SetTransactionTimeout(uia::TRANSACTION_TIMEOUT_MS);
            if let Ok(uia) = uia.cast::<IUIAutomation>() {
                return Ok(uia);
            }
        }
        CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation"))
    }
}

/// A cached element of one read, walked by `uia::Read`.
struct Live(IUIAutomationElement);

impl uia::Node for Live {
    fn element(&self) -> UiaElement {
        let e = &self.0;
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let r = e.CachedBoundingRectangle().unwrap_or_default();
            UiaElement {
                control_type: e.CachedControlType().map(|c| c.0).unwrap_or(0), // unknown: "group", never listed as a control
                is_password: e.CachedIsPassword().map(|b| b.as_bool()).unwrap_or(true), // unknown: treat as secret
                name: e.CachedName().map(|s| s.to_string()).unwrap_or_default(),
                automation_id: e.CachedAutomationId().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CachedHelpText().map(|s| s.to_string()).unwrap_or_default(),
                is_enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(false),
                process_id: e.CachedProcessId().unwrap_or(0) as u32,
                // Screen rect for now; mapped to frame pixels by `tree`.
                rect: [
                    r.left as i64,
                    r.top as i64,
                    (r.right - r.left) as i64,
                    (r.bottom - r.top) as i64,
                ],
                ..Default::default()
            }
        }
    }

    fn children(&self) -> Vec<Live> {
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let Ok(children) = self.0.GetCachedChildren() else {
                return Vec::new();
            };
            (0..children.Length().unwrap_or(0))
                .filter_map(|i| children.GetElement(i).ok().map(Live))
                .collect()
        }
    }

    fn value(&self) -> Result<Option<String>, TimedOut> {
        // SAFETY: ValuePattern on a live element; `uia::Read` asks only for
        // plain fields, never a password field or anything under one.
        unsafe {
            let Some(p) = answered(
                self.0
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId),
            )?
            else {
                return Ok(None);
            };
            Ok(answered(p.CurrentValue())?.map(|v| v.to_string()))
        }
    }
}

/// Whether a live element supports a pattern (`Some`); an app that does not
/// answer fails the action.
///
/// # Safety
/// `e` is a live element from this thread's UIA client.
unsafe fn pattern<T: Interface>(e: &IUIAutomationElement, id: UIA_PATTERN_ID) -> Result<Option<T>, String> {
    // SAFETY: as the caller promises.
    Ok(answered(unsafe { e.GetCurrentPatternAs::<T>(id) })?)
}

pub struct WinAx {
    /// Background mode (#747): focus-stealing UIA actions are refused.
    background: bool,
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    /// Live elements of the last read, indexed by `UiaElement::handle`.
    store: Vec<Live>,
    last: Vec<UiaElement>,
}

impl WinAx {
    pub fn new(background: bool) -> Result<WinAx, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia = automation()?;
            let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
            for id in property::CACHED {
                cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(err("cache property"))?;
            }
            cache.SetTreeScope(TreeScope_Subtree).map_err(err("tree scope"))?;
            cache
                .SetTreeFilter(&uia.ControlViewCondition().map_err(err("control view"))?)
                .map_err(err("tree filter"))?;
            Ok(WinAx {
                background,
                uia,
                cache,
                store: Vec::new(),
                last: Vec::new(),
            })
        }
    }

    /// The patterns `e` supports. The first query the app does not answer
    /// in time fails the action, so a hung app costs one timeout, not six.
    fn patterns(e: &IUIAutomationElement) -> Result<Patterns, String> {
        // SAFETY: pattern queries on a live element; any failure but a
        // timeout means "not supported".
        unsafe {
            Ok(Patterns {
                invoke: pattern::<IUIAutomationInvokePattern>(e, UIA_InvokePatternId)?.is_some(),
                toggle: pattern::<IUIAutomationTogglePattern>(e, UIA_TogglePatternId)?.is_some(),
                selection_item: pattern::<IUIAutomationSelectionItemPattern>(e, UIA_SelectionItemPatternId)?.is_some(),
                expand_collapse: pattern::<IUIAutomationExpandCollapsePattern>(e, UIA_ExpandCollapsePatternId)?
                    .is_some(),
                value: pattern::<IUIAutomationValuePattern>(e, UIA_ValuePatternId)?.is_some(),
                default_action: match pattern::<IUIAutomationLegacyIAccessiblePattern>(
                    e,
                    UIA_LegacyIAccessiblePatternId,
                )? {
                    Some(p) => answered(p.CurrentDefaultAction())?.is_some_and(|a| !a.is_empty()),
                    None => false,
                },
            })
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
        let windows = probe::windows();
        let mut read = uia::Read::new(&Instant::now, uia::TREE_BUDGET);
        let mut roots = Vec::new();
        for (hwnd, _) in winlist::paint_order(&windows, target).into_iter().rev() {
            // A Store app is read from its CoreWindow: the frame around it
            // belongs to the frame host, and to_ax drops other processes' nodes.
            let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid {
                continue; // changed owner between the list and the read
            }
            // A window that closed between the list and the read gives no root.
            // SAFETY: a window of the target, checked just above.
            let read_root =
                || answered(unsafe { self.uia.ElementFromHandleBuildCache(probe::hwnd(root), &self.cache) });
            if let Some(mut e) = read.window(|| Ok(read_root()?.map(Live)))? {
                map_rects(&mut e, region, frame);
                roots.push(e);
            }
        }
        read.values(&mut roots);
        self.store = read.store;
        self.last = roots;
        let start = probe::memo_start_time();
        Ok(self.last.iter().map(|e| uia::to_ax(e, &start)).collect())
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        self.act_if(target, element, action, &|| true)
    }

    fn act_if(
        &mut self,
        target: TargetBinding,
        element: &AxElement,
        action: &AxAction,
        go: &dyn Fn() -> bool,
    ) -> Result<&'static str, String> {
        uia::act_unless_stopped(
            go,
            || self.prepare(target, element, action),
            |(act, call)| {
                call().map_err(|e| uia::act_failed(e.code().0, &e.to_string()))?;
                Ok(act.via())
            },
        )
    }
}

/// The one call that acts, its pattern already in hand.
type ActCall = Box<dyn FnOnce() -> windows::core::Result<()>>;

impl WinAx {
    /// Everything before the call that acts: the element, its patterns, its
    /// text for an insert, the plan, and the pattern the call goes through.
    fn prepare(
        &mut self,
        target: TargetBinding,
        element: &AxElement,
        action: &AxAction,
    ) -> Result<(UiaAct, ActCall), String> {
        let start = probe::memo_start_time();
        let found = uia::locate(&self.last, element, &start, target)
            .ok_or("stale_target")?
            .clone();
        let live = self.store.get(found.handle).ok_or("stale_target")?.0.clone();
        let mut e = found;
        e.patterns = Self::patterns(&live)?;
        // The current text, to append to (never read for a password field:
        // plan_act refuses those before anything is read or written).
        let current = if matches!(action, AxAction::Insert(_)) && !e.is_password {
            // SAFETY: ValuePattern on a live, non-password element of the target.
            unsafe {
                let p = pattern::<IUIAutomationValuePattern>(&live, UIA_ValuePatternId)?;
                if let Some(p) = &p
                    && answered(p.CurrentIsReadOnly())?.is_none_or(|b| b.as_bool())
                {
                    return Err("bad_command: the field is read-only".into());
                }
                match p {
                    Some(p) => answered(p.CurrentValue())?.map(|v| v.to_string()),
                    None => None,
                }
            }
        } else {
            None
        };
        let act = uia::plan_act(&e, action, current.as_deref(), self.background)?;
        /// The pattern a call acts through.
        ///
        /// # Safety
        /// `e` is a live element from this thread's UIA client.
        unsafe fn ready<T: Interface>(e: &IUIAutomationElement, id: UIA_PATTERN_ID) -> Result<T, String> {
            // SAFETY: as the caller promises.
            unsafe { pattern::<T>(e, id) }?.ok_or_else(|| "uia: act: the element no longer offers that action".into())
        }
        // SAFETY: pattern queries now, and the calls later on this thread,
        // on a live element of the bound target.
        let call: ActCall = unsafe {
            match &act {
                UiaAct::Invoke => {
                    let p = ready::<IUIAutomationInvokePattern>(&live, UIA_InvokePatternId)?;
                    Box::new(move || p.Invoke())
                }
                UiaAct::Toggle => {
                    let p = ready::<IUIAutomationTogglePattern>(&live, UIA_TogglePatternId)?;
                    Box::new(move || p.Toggle())
                }
                UiaAct::Select => {
                    let p = ready::<IUIAutomationSelectionItemPattern>(&live, UIA_SelectionItemPatternId)?;
                    Box::new(move || p.Select())
                }
                UiaAct::Expand => {
                    let p = ready::<IUIAutomationExpandCollapsePattern>(&live, UIA_ExpandCollapsePatternId)?;
                    Box::new(move || p.Expand())
                }
                UiaAct::DefaultAction => {
                    let p = ready::<IUIAutomationLegacyIAccessiblePattern>(&live, UIA_LegacyIAccessiblePatternId)?;
                    Box::new(move || p.DoDefaultAction())
                }
                UiaAct::Focus => Box::new(move || live.SetFocus()),
                UiaAct::SetValue(v) => {
                    let p = ready::<IUIAutomationValuePattern>(&live, UIA_ValuePatternId)?;
                    let v = BSTR::from(v.as_str());
                    Box::new(move || p.SetValue(&v))
                }
            }
        };
        Ok((act, call))
    }
}
