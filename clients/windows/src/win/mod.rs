//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod ax;
pub mod capture;
pub mod gui;
pub mod input;
pub mod jpeg;
pub mod monitor;
pub mod probe;

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::Foundation::RPC_E_CHANGED_MODE;
use windows::Win32::System::Registry::{HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW};
use windows::Win32::System::WinRT::{RO_INIT_MULTITHREADED, RO_INIT_SINGLETHREADED, RoInitialize};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};
use windows::core::w;

use crate::frame::CaptureMode;
use crate::winlist;

/// Once per process, on worker threads: per-monitor DPI awareness and WinRT/COM
/// MTA (`RoInitialize` initializes both WinRT activation and the COM MTA,
/// avoiding `CO_E_NOTINITIALIZED` from WinRT APIs such as Windows.Graphics.Capture).
pub fn init() -> Result<(), String> {
    // SAFETY: process-wide settings, called before any window or WinRT/COM object.
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        if let Err(e) = RoInitialize(RO_INIT_MULTITHREADED)
            && e.code() != RPC_E_CHANGED_MODE
        {
            return Err(format!("WinRT/COM: {e}"));
        }
    }
    Ok(())
}

/// On the Win32 UI thread: per-monitor DPI awareness and WinRT/COM STA
/// (required by ShellExecuteW, OLE drag/clipboard, SAPI, and UI-thread WinRT).
pub fn init_sta() -> Result<(), String> {
    // SAFETY: called once on the UI thread before creating windows.
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        if let Err(e) = RoInitialize(RO_INIT_SINGLETHREADED)
            && e.code() != RPC_E_CHANGED_MODE
        {
            return Err(format!("WinRT/COM STA: {e}"));
        }
    }
    Ok(())
}

/// A Windows privacy switch under CapabilityAccessManager's ConsentStore: false
/// only where Windows explicitly records "Deny" for this user, for the whole PC,
/// or for desktop (non-packaged) apps.
pub fn consent_allows(capability: &str) -> bool {
    let base =
        format!("Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\{capability}");
    let read = |root: HKEY, key: &str| -> Option<String> {
        let key: Vec<u16> = key.encode_utf16().chain(std::iter::once(0)).collect();
        let mut buf = [0u16; 32];
        let mut len = (buf.len() * 2) as u32;
        // SAFETY: reads one string value into a buffer of `len` bytes.
        unsafe {
            RegGetValueW(
                root,
                windows::core::PCWSTR(key.as_ptr()),
                w!("Value"),
                RRF_RT_REG_SZ,
                None,
                Some(buf.as_mut_ptr() as *mut _),
                Some(&mut len),
            )
            .ok()
            .ok()?;
        }
        let n = (len as usize / 2).min(buf.len());
        let text = String::from_utf16_lossy(&buf[..n]);
        Some(text.trim_end_matches('\0').to_string())
    };
    let denied = |v: Option<String>| v.is_some_and(|v| v.eq_ignore_ascii_case("Deny"));
    !(denied(read(HKEY_LOCAL_MACHINE, &base))
        || denied(read(HKEY_CURRENT_USER, &base))
        || denied(read(HKEY_CURRENT_USER, &format!("{base}\\NonPackaged"))))
}

/// The app instance for `--private NAME` (the executable) or `--private
/// pid:N` (one process): the process of the topmost visible window, or of
/// the named pid.
pub fn find_target(spec: &str) -> Result<TargetBinding, String> {
    winlist::find_target(&probe::windows(), spec, &probe::image_path)
}

/// Capture, UI Automation, input and the process probe. `target` is the
/// bound instance in Private mode; None for full screen. Honors `FREEFALL_CAPTURE`
/// (default: WGC).
pub fn backends(target: Option<TargetBinding>, background: bool) -> Result<Backends, String> {
    backends_with_capture(target, background, CaptureMode::from_env())
}

/// Same as [`backends`], with an explicit [`CaptureMode`].
pub fn backends_with_capture(
    target: Option<TargetBinding>,
    background: bool,
    capture_mode: CaptureMode,
) -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCapture::new_with_mode(target, capture_mode)?),
        ax: Box::new(ax::WinAx::new(background)?),
        input: Box::new(input::WinInput::default()),
        probe: Box::new(probe::WinProbe),
    })
}
