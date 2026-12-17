//! Windows tray icon, global open shortcut and hold-to-talk detection.
//!
//! One hidden Win32 window on its own thread owns a notification-area icon
//! (left click opens the app, right click has Open / Settings / Quit), the
//! `Ctrl+Alt+Space` open shortcut (`RegisterHotKey`), and a 25 ms timer that
//! watches the push-to-talk keys with `GetAsyncKeyState` so holding
//! `Ctrl+Space` records from any app and releasing sends.

use std::sync::atomic::{AtomicIsize, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Mutex, OnceLock};
use std::thread::JoinHandle;
use std::time::Duration;

use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, RegisterHotKey,
    UnregisterHotKey, VK_SPACE,
};
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW, Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreateIconFromResourceEx, CreatePopupMenu, CreateWindowExW,
    DefWindowProcW, DestroyIcon, DestroyWindow, DispatchMessageW, GetCursorPos, GetMessageW,
    KillTimer, LoadIconW, MF_SEPARATOR, MF_STRING, MSG, PostMessageW, PostQuitMessage,
    RegisterClassW, RegisterWindowMessageW, SetForegroundWindow, SetTimer, ShowWindow,
    TPM_BOTTOMALIGN, TPM_RETURNCMD, TPM_RIGHTBUTTON, TRACK_POPUP_MENU_FLAGS, TranslateMessage,
    WINDOW_EX_STYLE, WNDCLASSW, WNDCLASS_STYLES, WM_APP, WM_CONTEXTMENU, WM_HOTKEY,
    WM_LBUTTONDBLCLK, WM_LBUTTONUP, WM_NULL, WM_RBUTTONUP, WM_TIMER, WS_OVERLAPPED,
    IDI_APPLICATION, SW_SHOW,
};
use windows::core::{PCWSTR, w};

use crate::hotkey::{self, TalkKeys};
use crate::icon;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PlatformEvent {
    /// Show and focus the main window.
    Show,
    /// Show the main window on the Settings page.
    Settings,
    Quit,
    TalkPressed,
    TalkReleased,
    /// A hotkey could not be registered (another app holds it); the text
    /// names which one and what still works.
    Note(String),
}

enum ToPlatform {
    SetTalk(String),
    Quit,
}

/// The app's handle to the platform thread. Dropping it removes the tray
/// icon and stops the hotkeys.
pub struct Platform {
    tx: Sender<ToPlatform>,
    join: Option<JoinHandle<()>>,
}

impl Platform {
    pub fn start(
        ctx: egui::Context,
        talk: &str,
    ) -> Result<(Platform, Receiver<PlatformEvent>), String> {
        let (ev_tx, ev_rx) = channel();
        *EVENTS.lock().map_err(|_| "platform: poisoned")? = Some((ev_tx, ctx));
        let (to_tx, to_rx) = channel();
        *PLAT_RX.lock().map_err(|_| "platform: poisoned")? = Some(to_rx);
        *TALK.lock().map_err(|_| "platform: poisoned")? = (hotkey::parse_talk(talk), false);

        let (ready_tx, ready_rx) = channel::<Result<(), String>>();
        let join = std::thread::Builder::new()
            .name("freefall-platform".into())
            .spawn(move || {
                let (hwnd, hicon) = match setup_window() {
                    Ok((hwnd, hicon, hotkey_note)) => {
                        if let Some(note) = hotkey_note {
                            emit(PlatformEvent::Note(note));
                        }
                        let _ = ready_tx.send(Ok(()));
                        (hwnd, hicon)
                    }
                    Err(e) => {
                        let _ = ready_tx.send(Err(e));
                        return;
                    }
                };
                run_loop();
                cleanup_window(hwnd, hicon);
            })
            .map_err(|e| format!("platform: {e}"))?;
        match ready_rx.recv_timeout(Duration::from_secs(3)) {
            Ok(Ok(())) => {}
            Ok(Err(e)) => return Err(e),
            Err(_) => return Err("platform: the tray thread did not start".into()),
        }
        Ok((
            Platform {
                tx: to_tx,
                join: Some(join),
            },
            ev_rx,
        ))
    }

    pub fn set_talk(&self, talk: &str) {
        let _ = self.tx.send(ToPlatform::SetTalk(talk.to_string()));
    }
}

impl Drop for Platform {
    fn drop(&mut self) {
        let _ = self.tx.send(ToPlatform::Quit);
        if let Some(join) = self.join.take() {
            let _ = join.join();
        }
    }
}

const TRAY_CALLBACK: u32 = WM_APP + 1;
const TIMER_ID: usize = 1;
const HOTKEY_ID: i32 = 1;
const CMD_OPEN: usize = 1;
const CMD_SETTINGS: usize = 2;
const CMD_QUIT: usize = 3;

static EVENTS: Mutex<Option<(Sender<PlatformEvent>, egui::Context)>> = Mutex::new(None);
static PLAT_RX: Mutex<Option<Receiver<ToPlatform>>> = Mutex::new(None);
static TALK: Mutex<(Option<TalkKeys>, bool)> = Mutex::new((None, false));
static TRAY_WINDOW: AtomicIsize = AtomicIsize::new(0);
static TRAY_ICON: AtomicUsize = AtomicUsize::new(0);
static TASKBAR_CREATED: OnceLock<u32> = OnceLock::new();

fn emit(ev: PlatformEvent) {
    if let Ok(g) = EVENTS.lock()
        && let Some((tx, ctx)) = g.as_ref()
    {
        let _ = tx.send(ev);
        ctx.request_repaint();
    }
}

fn setup_window() -> Result<(HWND, windows::Win32::UI::WindowsAndMessaging::HICON, Option<String>), String> {
    unsafe {
        let module = GetModuleHandleW(None).map_err(|e| format!("tray: {e}"))?;
        let hinstance = HINSTANCE(module.0);
        let cursor = LoadIconW(Some(hinstance), IDI_APPLICATION).ok();
        let class = WNDCLASSW {
            style: WNDCLASS_STYLES(0),
            lpfnWndProc: Some(wndproc),
            cbClsExtra: 0,
            cbWndExtra: 0,
            hInstance: hinstance,
            hIcon: cursor.unwrap_or_default(),
            hCursor: Default::default(),
            hbrBackground: Default::default(),
            lpszMenuName: PCWSTR::null(),
            lpszClassName: w!("FreefallTrayWindow"),
        };
        if RegisterClassW(&class) == 0 {
            return Err("tray: cannot register the hidden window class".into());
        }
        let hwnd = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            w!("FreefallTrayWindow"),
            w!("Freefall tray"),
            WS_OVERLAPPED,
            0,
            0,
            0,
            0,
            None,
            None,
            Some(hinstance),
            None,
        )
        .map_err(|e| format!("tray: {e}"))?;

        let bytes = icon::ico_resource(32);
        let hicon = CreateIconFromResourceEx(&bytes, true, 0x0003_0000, 32, 32, Default::default())
            .map_err(|e| format!("tray icon: {e}"))?;
        TRAY_WINDOW.store(hwnd.0 as isize, Ordering::SeqCst);
        TRAY_ICON.store(hicon.0 as usize, Ordering::SeqCst);
        add_tray(hwnd, hicon);

        // Ctrl+Alt+Space opens Freefall from anywhere. Another app may
        // already hold it (IMEs often take Ctrl+Space): report it so the
        // window can say so instead of the shortcut doing nothing.
        let mut hotkey_note = None;
        if RegisterHotKey(
            Some(hwnd),
            HOTKEY_ID,
            MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
            VK_SPACE.0 as u32,
        )
        .is_err()
        {
            hotkey_note = Some(
                "The Ctrl+Alt+Space open shortcut is held by another app. Freefall still opens from its tray icon (double-click it).".to_string(),
            );
        }
        SetTimer(Some(hwnd), TIMER_ID, 25, None);
        Ok((hwnd, hicon, hotkey_note))
    }
}

unsafe fn tray_data(hwnd: HWND, hicon: windows::Win32::UI::WindowsAndMessaging::HICON) -> NOTIFYICONDATAW {
    let mut nid = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: 1,
        uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP,
        uCallbackMessage: TRAY_CALLBACK,
        hIcon: hicon,
        ..Default::default()
    };
    let tip: Vec<u16> = "Freefall: ask, watch, stop".encode_utf16().chain(std::iter::once(0)).collect();
    let n = tip.len().min(nid.szTip.len());
    nid.szTip[..n].copy_from_slice(&tip[..n]);
    nid
}

unsafe fn add_tray(hwnd: HWND, hicon: windows::Win32::UI::WindowsAndMessaging::HICON) {
    let nid = unsafe { tray_data(hwnd, hicon) };
    let _ = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) };
}

unsafe fn remove_tray(hwnd: HWND, hicon: windows::Win32::UI::WindowsAndMessaging::HICON) {
    let nid = unsafe { tray_data(hwnd, hicon) };
    let _ = unsafe { Shell_NotifyIconW(NIM_DELETE, &nid) };
}

fn run_loop() {
    let mut msg = MSG::default();
    loop {
        // SAFETY: standard Win32 message loop on the thread that owns the window.
        let r = unsafe { GetMessageW(&mut msg, None, 0, 0) }.0;
        if r <= 0 {
            break;
        }
        unsafe {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

fn cleanup_window(hwnd: HWND, hicon: windows::Win32::UI::WindowsAndMessaging::HICON) {
    unsafe {
        let _ = KillTimer(Some(hwnd), TIMER_ID);
        let _ = UnregisterHotKey(Some(hwnd), HOTKEY_ID);
        remove_tray(hwnd, hicon);
        let _ = DestroyIcon(hicon);
        let _ = DestroyWindow(hwnd);
    }
    TRAY_WINDOW.store(0, Ordering::SeqCst);
    TRAY_ICON.store(0, Ordering::SeqCst);
}

unsafe fn show_menu(hwnd: HWND) {
    unsafe {
        let Ok(menu) = CreatePopupMenu() else {
            return;
        };
        let _ = AppendMenuW(menu, MF_STRING, CMD_OPEN, w!("Open Freefall"));
        let _ = AppendMenuW(menu, MF_STRING, CMD_SETTINGS, w!("Settings..."));
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        let _ = AppendMenuW(menu, MF_STRING, CMD_QUIT, w!("Quit Freefall"));
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        let _ = SetForegroundWindow(hwnd);
        let flags = TRACK_POPUP_MENU_FLAGS(TPM_RETURNCMD.0 | TPM_RIGHTBUTTON.0 | TPM_BOTTOMALIGN.0);
        let cmd = windows::Win32::UI::WindowsAndMessaging::TrackPopupMenu(
            menu,
            flags,
            pt.x,
            pt.y,
            Some(0),
            hwnd,
            None,
        );
        let _ = PostMessageW(Some(hwnd), WM_NULL, WPARAM(0), LPARAM(0));
        let _ = windows::Win32::UI::WindowsAndMessaging::DestroyMenu(menu);
        match cmd.0 as usize {
            CMD_OPEN => emit(PlatformEvent::Show),
            CMD_SETTINGS => emit(PlatformEvent::Settings),
            CMD_QUIT => emit(PlatformEvent::Quit),
            _ => {}
        }
    }
}

fn key_down(vk: i32) -> bool {
    // SAFETY: GetAsyncKeyState reads the global key state, no pointers.
    (unsafe { GetAsyncKeyState(vk) } as u16 & 0x8000) != 0
}

fn talk_down(keys: TalkKeys) -> bool {
    if !key_down(keys.vk as i32) {
        return false;
    }
    if keys.ctrl && !key_down(0x11) {
        return false;
    }
    if keys.alt && !key_down(0x12) {
        return false;
    }
    if keys.shift && !key_down(0x10) {
        return false;
    }
    if keys.win && !(key_down(0x5B) || key_down(0x5C)) {
        return false;
    }
    true
}

fn on_tick() {
    // Commands from the app: change the talk shortcut, or quit.
    if let Ok(g) = PLAT_RX.lock()
        && let Some(rx) = g.as_ref()
    {
        while let Ok(msg) = rx.try_recv() {
            match msg {
                ToPlatform::SetTalk(s) => {
                    if let Ok(mut t) = TALK.lock() {
                        *t = (hotkey::parse_talk(&s), false);
                    }
                }
                ToPlatform::Quit => {
                    // SAFETY: ends this thread's message loop.
                    unsafe { PostQuitMessage(0) };
                    return;
                }
            }
        }
    }
    let (spec, was) = match TALK.lock() {
        Ok(g) => *g,
        Err(_) => return,
    };
    let Some(keys) = spec else {
        return;
    };
    let down = talk_down(keys);
    if down == was {
        return;
    }
    if let Ok(mut t) = TALK.lock() {
        t.1 = down;
    }
    emit(if down {
        PlatformEvent::TalkPressed
    } else {
        PlatformEvent::TalkReleased
    });
}

unsafe extern "system" fn wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let taskbar = *TASKBAR_CREATED
        .get_or_init(|| unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) });
    match msg {
        TRAY_CALLBACK => {
            let what = (lparam.0 & 0xFFFF) as u32;
            match what {
                WM_LBUTTONUP | WM_LBUTTONDBLCLK => emit(PlatformEvent::Show),
                WM_RBUTTONUP | WM_CONTEXTMENU => unsafe { show_menu(hwnd) },
                _ => {}
            }
            LRESULT(0)
        }
        WM_HOTKEY => {
            if wparam.0 as i32 == HOTKEY_ID {
                emit(PlatformEvent::Show);
            }
            LRESULT(0)
        }
        WM_TIMER => {
            if wparam.0 == TIMER_ID {
                on_tick();
                LRESULT(0)
            } else {
                unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
            }
        }
        m if m == taskbar => {
            let icon = TRAY_ICON.load(Ordering::SeqCst);
            if icon != 0 {
                let hicon = windows::Win32::UI::WindowsAndMessaging::HICON(icon as *mut _);
                unsafe { add_tray(hwnd, hicon) };
            }
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

/// Bring the running instance's main window to the front (second launch).
pub fn show_existing() -> bool {
    use windows::Win32::UI::WindowsAndMessaging::{FindWindowW, IsWindowVisible};
    unsafe {
        let Ok(hwnd) = FindWindowW(None, w!("Freefall")) else {
            return false;
        };
        if !IsWindowVisible(hwnd).as_bool() {
            let _ = ShowWindow(hwnd, SW_SHOW);
        }
        let _ = ShowWindow(hwnd, windows::Win32::UI::WindowsAndMessaging::SW_RESTORE);
        let _ = SetForegroundWindow(hwnd);
        true
    }
}
