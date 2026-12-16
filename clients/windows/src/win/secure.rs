//! Password fields are blacked out of every frame before it is encoded, so
//! what is typed into one never leaves the PC (the Mac app's
//! SecureFieldMask, upstream df37774). Windows' "show password" button and
//! apps that draw a password field's text make the pixels the secret, not
//! the dots.
//!
//! The fields come from UI Automation: every on-screen element with
//! IsPassword in the windows the frame shows (the foreground window on a full
//! screen frame, the bound app's windows in Private mode), and the focused
//! element when it is one. A window whose fields cannot be read in time is
//! blacked out whole: the frame fails closed, never open.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomation2, IUIAutomationCacheRequest, IUIAutomationCondition,
    TreeScope_Descendants, UIA_BoundingRectanglePropertyId, UIA_IsOffscreenPropertyId, UIA_IsPasswordPropertyId,
};
use windows::core::Interface;

use super::probe;

/// How long one window's read may take (UI Automation's transaction timeout).
const READ_TIMEOUT_MS: u32 = 800;
/// A window's fields are read again after this (the focused element is
/// checked on every frame, so a field that just got focus is never missed).
const FRESH_FOR: Duration = Duration::from_millis(700);

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("uia: {what}: {e}")
}

pub struct SecureFields {
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    condition: IUIAutomationCondition,
    /// hwnd -> (when read, password rects in global pixels).
    seen: HashMap<isize, (Instant, Vec<[f64; 4]>)>,
}

impl SecureFields {
    pub fn new() -> Result<SecureFields, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation"))?;
            if let Ok(uia2) = uia.cast::<IUIAutomation2>() {
                let _ = uia2.SetTransactionTimeout(READ_TIMEOUT_MS);
                let _ = uia2.SetConnectionTimeout(READ_TIMEOUT_MS);
            }
            let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
            cache
                .AddProperty(UIA_BoundingRectanglePropertyId)
                .map_err(err("cache property"))?;
            let password = uia
                .CreatePropertyCondition(UIA_IsPasswordPropertyId, &VARIANT::from(true))
                .map_err(err("password condition"))?;
            let on_screen = uia
                .CreatePropertyCondition(UIA_IsOffscreenPropertyId, &VARIANT::from(false))
                .map_err(err("on-screen condition"))?;
            let condition = uia
                .CreateAndCondition(&password, &on_screen)
                .map_err(err("and condition"))?;
            Ok(SecureFields {
                uia,
                cache,
                condition,
                seen: HashMap::new(),
            })
        }
    }

    /// Rects (global pixels) to black out of a frame showing `windows`
    /// (top-level hwnds with their rects).
    pub fn rects(&mut self, windows: &[(isize, [f64; 4])]) -> Vec<[f64; 4]> {
        let now = Instant::now();
        self.seen
            .retain(|h, (t, _)| windows.iter().any(|(w, _)| w == h) && now.duration_since(*t) < FRESH_FOR);
        let mut out = Vec::new();
        for &(hwnd, rect) in windows {
            if let Some((_, rects)) = self.seen.get(&hwnd) {
                out.extend_from_slice(rects);
                continue;
            }
            match self.read(hwnd) {
                Ok(rects) => {
                    out.extend_from_slice(&rects);
                    self.seen.insert(hwnd, (now, rects));
                }
                // Unreadable (hung, or too slow): the whole window, this frame only.
                Err(_) => out.push(rect),
            }
        }
        // SAFETY: plain UIA calls; a focused password field anywhere is hidden.
        unsafe {
            if let Ok(focused) = self.uia.GetFocusedElement()
                && focused.CurrentIsPassword().is_ok_and(|b| b.as_bool())
                && let Ok(r) = focused.CurrentBoundingRectangle()
            {
                out.push([
                    r.left as f64,
                    r.top as f64,
                    (r.right - r.left) as f64,
                    (r.bottom - r.top) as f64,
                ]);
            }
        }
        out
    }

    fn read(&self, hwnd: isize) -> Result<Vec<[f64; 4]>, String> {
        // A Store app's fields are in its CoreWindow, not the frame host.
        let (_, root) = probe::owner_of(probe::hwnd(hwnd));
        // SAFETY: UIA calls on a live top-level window; failures are errors.
        unsafe {
            let element = self
                .uia
                .ElementFromHandle(probe::hwnd(root))
                .map_err(err("element from window"))?;
            let found = element
                .FindAllBuildCache(TreeScope_Descendants, &self.condition, &self.cache)
                .map_err(err("find password fields"))?;
            let n = found.Length().map_err(err("length"))?;
            let mut rects = Vec::with_capacity(n.max(0) as usize);
            for i in 0..n {
                let r = found
                    .GetElement(i)
                    .and_then(|e| e.CachedBoundingRectangle())
                    .map_err(err("field rect"))?;
                if r.right > r.left && r.bottom > r.top {
                    rects.push([
                        r.left as f64,
                        r.top as f64,
                        (r.right - r.left) as f64,
                        (r.bottom - r.top) as f64,
                    ]);
                }
            }
            Ok(rects)
        }
    }
}
