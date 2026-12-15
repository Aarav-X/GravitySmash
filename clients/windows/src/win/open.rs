//! `open "name"`: the Start menu's app list (`shell:AppsFolder`), known
//! folders, starting an app through the shell and bringing a window forward.
//! Which entry a name means is decided in [`crate::open`].

use std::os::windows::process::CommandExt;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Launcher, OpenTarget};
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::Foundation::{HWND, PROPERTYKEY};
use windows::Win32::Storage::EnhancedStorage::{PKEY_Link_Arguments, PKEY_Link_TargetParsingPath};
use windows::Win32::System::Com::{
    COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoInitializeEx, CoTaskMemFree, CoUninitialize,
};
use windows::Win32::UI::Shell::{
    BHID_EnumItems, FOLDERID_AppsFolder, FOLDERID_Desktop, FOLDERID_Documents, FOLDERID_Downloads, FOLDERID_Music,
    FOLDERID_Pictures, FOLDERID_Profile, FOLDERID_Videos, IEnumShellItems, IShellItem, IShellItem2, KF_FLAG_DEFAULT,
    SEE_MASK_FLAG_NO_UI, SEE_MASK_NOASYNC, SHELLEXECUTEINFOW, SHGetKnownFolderItem, SHGetKnownFolderPath, SIGDN,
    SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING, ShellExecuteExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GWL_EXSTYLE, GetForegroundWindow, GetWindowLongPtrW, GetWindowTextW, IsIconic, SW_RESTORE, SW_SHOWNORMAL,
    SetForegroundWindow, ShowWindowAsync, WS_EX_NOACTIVATE,
};
use windows::core::{HSTRING, Interface, PCWSTR, PWSTR};

use super::probe;
use crate::open::{self, Entry, Known, NOT_FOUND, System};
use crate::winlist;

/// How long the session waits for one call, and an app may take to show up.
const LIMIT: Duration = Duration::from_secs(5);
const SHOW_UP: Duration = Duration::from_secs(4);

/// Opens apps and folders on this machine.
pub struct WinLauncher;

impl Launcher for WinLauncher {
    fn resolve(&self, name: &str) -> Result<OpenTarget, String> {
        let name = name.to_string();
        on_shell_thread(move || open::resolve(&name, &Windows))?
    }
    fn open(&mut self, target: &OpenTarget) -> Result<(), String> {
        let target = target.clone();
        on_shell_thread(move || open_target(&target))?
    }
    fn is_named(&self, target: TargetBinding, name: &str) -> bool {
        let name = name.to_string();
        let alive = probe::start_time(target.pid) == Some(target.start_time);
        let path = probe::image_path(target.pid).filter(|_| alive);
        path.is_some_and(|p| on_shell_thread(move || open::names(&p, &name, &Windows)).unwrap_or(false))
    }
    fn bring_forward(&mut self, target: TargetBinding) -> Result<(), String> {
        on_shell_thread(move || bring_forward(&|owner| owner == target))?.unwrap_or(Err("no_target_app".into()))
    }
}

/// The shell wants its own apartment, and neither a stuck shell extension
/// nor a hung app may hold up the session (and with it Esc twice).
fn on_shell_thread<T: Send + 'static>(work: impl FnOnce() -> T + Send + 'static) -> Result<T, String> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        // SAFETY: this thread's own apartment, left again below when entered.
        let com = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) }.is_ok();
        let _ = tx.send(work());
        if com {
            // SAFETY: pairs with the successful CoInitializeEx above.
            unsafe { CoUninitialize() };
        }
    });
    // Like the Mac client. What was started may still open, for example once
    // the user has answered the question for administrator rights.
    rx.recv_timeout(LIMIT).map_err(|_| "open_timeout".into())
}

/// A string the shell allocated.
fn take(s: windows::core::Result<PWSTR>) -> Option<String> {
    let s = s.ok()?;
    // SAFETY: a NUL-terminated string the shell allocated, read once and freed once.
    let text = unsafe { s.to_string() }.ok();
    unsafe { CoTaskMemFree(Some(s.0 as *const _)) };
    text.filter(|t| !t.is_empty())
}

fn entry(item: &IShellItem) -> Option<Entry> {
    // SAFETY: reads on a live shell item; every returned string goes to `take`.
    let shown = |form: SIGDN| take(unsafe { item.GetDisplayName(form) });
    let item2: IShellItem2 = item.cast().ok()?;
    let link = |key: &PROPERTYKEY| take(unsafe { item2.GetString(key) });
    Some(Entry {
        name: shown(SIGDN_NORMALDISPLAY)?,
        id: shown(SIGDN_PARENTRELATIVEPARSING)?,
        target: link(&PKEY_Link_TargetParsingPath),
        args: link(&PKEY_Link_Arguments).is_some(),
    })
}

struct Windows;

impl System for Windows {
    fn known_folder(&self, folder: Known) -> Option<String> {
        let id = match folder {
            Known::Home => FOLDERID_Profile,
            Known::Desktop => FOLDERID_Desktop,
            Known::Documents => FOLDERID_Documents,
            Known::Downloads => FOLDERID_Downloads,
            Known::Pictures => FOLDERID_Pictures,
            Known::Music => FOLDERID_Music,
            Known::Videos => FOLDERID_Videos,
        };
        // SAFETY: a constant folder id; the returned string goes to `take`.
        take(unsafe { SHGetKnownFolderPath(&id, KF_FLAG_DEFAULT, None) })
    }
    fn is_folder(&self, path: &str) -> bool {
        std::path::Path::new(path).is_dir()
    }
    fn entries(&self) -> Vec<Entry> {
        // SAFETY: COM calls on this thread's apartment; the enumerator is owned.
        let items = unsafe {
            SHGetKnownFolderItem::<IShellItem>(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None)
                .and_then(|apps| apps.BindToHandler::<_, IEnumShellItems>(None, &BHID_EnumItems))
        };
        let Ok(items) = items else { return Vec::new() };
        let next = || {
            let mut item = [None];
            // SAFETY: one valid out slot for one item.
            unsafe { items.Next(&mut item, None) }.ok()?;
            item[0].take()
        };
        std::iter::from_fn(next).filter_map(|i| entry(&i)).collect()
    }
    fn running(&self) -> Vec<String> {
        probe::windows()
            .iter()
            .filter_map(|(_, w)| probe::image_path(w.owner.pid))
            .collect()
    }
}

fn open_target(target: &OpenTarget) -> Result<(), String> {
    let before = Front::now();
    match target {
        OpenTarget::Folder { path } => {
            folder(path)?;
            wait_for(|_| {
                let now = Front::now();
                now.class == EXPLORER_WINDOW && (now.is_new(&before) || now.title != before.title) // a tab, too
            })
        }
        OpenTarget::App { id, exe } => {
            let exe = exe.as_ref().map(|e| e.to_lowercase());
            let runs =
                |owner: TargetBinding| exe.is_some() && exe == probe::image_path(owner.pid).map(|p| p.to_lowercase());
            if let Some(done) = bring_forward(&runs) {
                return done;
            }
            let id = id.as_deref().ok_or(NOT_FOUND)?;
            start(id)?;
            let mut asked = false;
            wait_for(|waited| {
                let now = Front::now();
                let same = exe.is_some() && exe == probe::image_path(now.pid).map(|p| p.to_lowercase());
                // Some shortcuts start another program, so any window that
                // was not there before counts as well.
                if same || probe::app_id(now.pid).is_some_and(|a| a == id) || now.is_new(&before) {
                    return true;
                }
                // It opened behind the window the user works in: ask once.
                if asked || waited < Duration::from_secs(1) {
                    return false;
                }
                let done = bring_forward(&runs);
                asked = done.is_some();
                done.is_some_and(|d| d.is_ok())
            })
        }
    }
}

/// Explorer's folder windows; the desktop and the taskbar have other classes.
const EXPLORER_WINDOW: &str = "CabinetWClass";

/// The window in front, and which windows there were.
struct Front {
    hwnd: isize,
    pid: u32,
    class: String,
    title: String,
    windows: Vec<isize>,
}

impl Front {
    fn now() -> Front {
        // SAFETY: no arguments; may be null.
        let h = unsafe { GetForegroundWindow() };
        let mut title = [0u16; 256];
        // SAFETY: a valid out buffer; a stale or null handle yields 0 characters.
        let n = unsafe { GetWindowTextW(h, &mut title) };
        Front {
            hwnd: h.0 as isize,
            pid: probe::owner_of(h).0,
            class: probe::class_name(h),
            title: String::from_utf16_lossy(&title[..n.max(0) as usize]),
            windows: probe::windows().iter().map(|(h, _)| *h).collect(),
        }
    }
    fn is_new(&self, before: &Front) -> bool {
        self.windows.contains(&self.hwnd) && !before.windows.contains(&self.hwnd)
    }
}

/// Wait until what was opened is in front: what is typed next goes there.
fn wait_for(mut in_front: impl FnMut(Duration) -> bool) -> Result<(), String> {
    let start = Instant::now();
    while start.elapsed() < SHOW_UP {
        if in_front(start.elapsed()) {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Err("open_timeout".into())
}

/// Bring the frontmost window of such an app forward. None when it has none.
fn bring_forward(wanted: &dyn Fn(TargetBinding) -> bool) -> Option<Result<(), String>> {
    // Tool windows float above the app's real one, even while that is
    // minimized; a cloaked one is a suspended Store app, or on another desktop.
    let raws: Vec<_> = probe::raw_windows()
        .into_iter()
        .filter(|w| !w.cloaked && !w.tool)
        .collect();
    let windows = winlist::window_infos(&raws, &probe::start_time);
    // SAFETY: a read-only query; a stale handle yields 0.
    let takes_focus = |h: HWND| unsafe { GetWindowLongPtrW(h, GWL_EXSTYLE) } as u32 & WS_EX_NOACTIVATE.0 == 0;
    let (hwnd, pid) = windows
        .iter()
        .filter(|(_, w)| wanted(w.owner))
        .map(|(h, w)| (probe::hwnd(*h), w.owner.pid))
        .find(|(h, _)| takes_focus(*h))?;
    // SAFETY: calls on a window handle; a stale handle fails harmlessly.
    // Nothing here waits for the app's own thread, which may hang.
    unsafe {
        if IsIconic(hwnd).as_bool() {
            let _ = ShowWindowAsync(hwnd, SW_RESTORE);
        }
        let _ = SetForegroundWindow(hwnd);
    }
    // Windows refuses this to a process the user is not working in. Say so:
    // what is typed next would go to another app.
    let in_front = || {
        // SAFETY: read-only queries.
        let (front, iconic) = unsafe { (GetForegroundWindow(), IsIconic(hwnd).as_bool()) };
        !iconic && probe::owner_of(front).0 == pid // a dialog of the app will do
    };
    for _ in 0..20 {
        if in_front() {
            return Some(Ok(()));
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Some(Err("open_failed".into()))
}

fn start(id: &str) -> Result<(), String> {
    let file = HSTRING::from(format!("shell:AppsFolder\\{id}"));
    let mut info = SHELLEXECUTEINFOW {
        cbSize: size_of::<SHELLEXECUTEINFOW>() as u32,
        fMask: SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI,
        lpFile: PCWSTR(file.as_ptr()),
        nShow: SW_SHOWNORMAL.0,
        ..Default::default()
    };
    // SAFETY: cbSize is set and `file` outlives the call.
    unsafe { ShellExecuteExW(&mut info) }.map_err(|_| "open_failed".to_string())
}

/// Explorer by its full path, never whatever program claims to open folders.
fn folder(path: &str) -> Result<(), String> {
    let windir = std::env::var("SystemRoot").map_err(|_| "open_failed")?;
    std::process::Command::new(format!("{windir}\\explorer.exe"))
        .raw_arg(format!("\"{path}\"")) // a comma in a bare path would split it
        .spawn()
        .map(drop)
        .map_err(|_| "open_failed".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Reads the real app list and folders, opens nothing.
    #[test]
    fn looks_names_up_on_this_machine() {
        assert!(on_shell_thread(|| !Windows.entries().is_empty()).unwrap());
        assert!(matches!(WinLauncher.resolve("~"), Ok(OpenTarget::Folder { .. })));
        assert_eq!(WinLauncher.resolve("no such app 4242"), Err(NOT_FOUND.into()));
        let file = format!("{}\\explorer.exe", std::env::var("SystemRoot").unwrap());
        assert_eq!(
            WinLauncher.resolve(&file),
            Err(NOT_FOUND.into()),
            "a file, not a folder"
        );
    }
}
