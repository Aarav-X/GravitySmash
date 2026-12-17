//! The Windows app: the window (Mica, rounded, dark or light with the
//! system), the floating Live pill, the tray icon, and the session worker on
//! its own thread with the WASAPI microphone and speaker. Layout, look and
//! behaviour are decided in `crate::app`; this module paints the scenes and
//! turns Win32 input into the model's calls.
//!
//! Neither window is ever in a screen frame: both are excluded from capture
//! (`WDA_EXCLUDEFROMCAPTURE`), so the brain never sees the conversation.

pub mod audio;
pub mod d2d;

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use freefall_client_core::Client;
use freefall_client_core::ClientConfig;
use freefall_client_core::protocol::{BrainEvent, Mode};
use freefall_client_core::runner;
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::WsTransport;
use windows::Win32::Foundation::{
    COLORREF, ERROR_ALREADY_EXISTS, GetLastError, HANDLE, HGLOBAL, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, SIZE,
    WPARAM,
};
use windows::Win32::Graphics::Dwm::{
    DWMSBT_MAINWINDOW, DWMWA_SYSTEMBACKDROP_TYPE, DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_WINDOW_CORNER_PREFERENCE,
    DWMWCP_ROUND, DwmExtendFrameIntoClientArea, DwmSetWindowAttribute,
};
use windows::Win32::Graphics::Gdi::{
    AC_SRC_ALPHA, AC_SRC_OVER, BLENDFUNCTION, BeginPaint, BitBlt, CreateBitmap, DeleteObject, EndPaint, GetDC,
    GetMonitorInfoW, InvalidateRect, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow, PAINTSTRUCT, ReleaseDC,
    SRCCOPY,
};
use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};
use windows::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, GetClipboardData, OpenClipboard, SetClipboardData,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalUnlock};
use windows::Win32::System::Ole::CF_UNICODETEXT;
use windows::Win32::System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_DWORD, RegGetValueW};
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::Controls::{MARGINS, WM_MOUSELEAVE};
use windows::Win32::UI::HiDpi::{
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, GetDpiForWindow, SetProcessDpiAwarenessContext,
};
use windows::Win32::UI::Input::Ime::{
    CFS_POINT, COMPOSITIONFORM, ImmGetContext, ImmReleaseContext, ImmSetCompositionWindow,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, ReleaseCapture, SetCapture, SetFocus, TME_LEAVE, TRACKMOUSEEVENT, TrackMouseEvent, VK_BACK,
    VK_CONTROL, VK_DELETE, VK_END, VK_ESCAPE, VK_HOME, VK_LEFT, VK_MENU, VK_RETURN, VK_RIGHT, VK_SHIFT,
};
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_SETVERSION, NOTIFYICON_VERSION_4,
    NOTIFYICONDATAW, Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CS_HREDRAW, CS_VREDRAW, CreateIconIndirect, CreatePopupMenu, CreateWindowExW, DefWindowProcW,
    DestroyMenu, DestroyWindow, DispatchMessageW, FindWindowW, GWL_EXSTYLE, GetCursorPos, GetForegroundWindow,
    GetMessageExtraInfo, GetMessageW, GetWindowLongPtrW, HCURSOR, HICON, HTCAPTION, HTCLIENT, ICONINFO, IDC_ARROW,
    IDC_HAND, IDC_IBEAM, IsIconic, IsWindowVisible, KillTimer, LoadCursorW, MA_NOACTIVATE, MF_CHECKED, MF_GRAYED,
    MF_SEPARATOR, MF_STRING, MINMAXINFO, MSG, PostMessageW, PostQuitMessage, RegisterClassExW, RegisterWindowMessageW,
    SW_HIDE, SW_MINIMIZE, SW_RESTORE, SW_SHOWNOACTIVATE, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOZORDER, SetCursor,
    SetForegroundWindow, SetTimer, SetWindowDisplayAffinity, SetWindowLongPtrW, SetWindowPos, ShowWindow,
    TPM_BOTTOMALIGN, TPM_RETURNCMD, TPM_RIGHTBUTTON, TrackPopupMenuEx, TranslateMessage, ULW_ALPHA,
    UPDATELAYEREDWINDOWINFO, UpdateLayeredWindowIndirect, WA_INACTIVE, WDA_EXCLUDEFROMCAPTURE, WM_ACTIVATE, WM_APP,
    WM_CHAR, WM_CLOSE, WM_CONTEXTMENU, WM_DESTROY, WM_DPICHANGED, WM_ERASEBKGND, WM_GETMINMAXINFO,
    WM_IME_STARTCOMPOSITION, WM_KEYDOWN, WM_KILLFOCUS, WM_LBUTTONDBLCLK, WM_LBUTTONDOWN, WM_LBUTTONUP,
    WM_MOUSEACTIVATE, WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_NCCALCSIZE, WM_NCHITTEST, WM_NULL, WM_PAINT, WM_SETCURSOR,
    WM_SETFOCUS, WM_SETTINGCHANGE, WM_SIZE, WM_TIMER, WNDCLASSEXW, WS_EX_APPWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_MINIMIZEBOX, WS_POPUP, WS_SYSMENU, WS_THICKFRAME,
};
use windows::core::{BOOL, HSTRING, PCWSTR, w};

use self::audio::{Endpoint, Levels, WinMic, WinSpeaker};
use self::d2d::{Gfx, Surface};
use crate::app::model::{Command, Live, Model, Update};
use crate::app::scene::{self, Damage, Hit, Measure, Op, Rect, Scene, View};
use crate::app::settings::{Settings, app_choices};
use crate::app::theme::{Palette, Text, size};
use crate::app::ui::{self, Listing, Release, Shortcut};
use crate::app::worker::{Problem, Worker};
use crate::{CLIENT_NAME, brain};

const CLASS: PCWSTR = w!("FreefallWindowsApp");
const PILL_CLASS: PCWSTR = w!("FreefallLivePill");
const WM_APP_UPDATE: u32 = WM_APP + 1;
const WM_APP_TRAY: u32 = WM_APP + 2;
/// The device list for a menu is ready (`App::devices`).
const WM_APP_DEVICES: u32 = WM_APP + 3;
/// Frame after frame while something moves ([`Model::animating`]).
const TIMER_FRAME: usize = 1;
const TIMER_CARET: usize = 2;
/// Once, when a countdown or a notice changes (`ui::next_change`).
const TIMER_WAKE: usize = 3;
/// Checks whether an approval held back for Drive may go ([`Release`]).
const TIMER_RELEASE: usize = 4;
const FRAME_MS: u32 = 16;

thread_local! {
    static APP: RefCell<Option<App>> = const { RefCell::new(None) };
    static TASKBAR_CREATED: std::cell::Cell<u32> = const { std::cell::Cell::new(0) };
    /// A popup menu's own message loop is running.
    static IN_MENU: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// A line of a popup menu.
enum Item {
    Pick { id: usize, label: String, checked: bool },
    Note(String),
    Line,
}

/// What a menu's choice goes to.
enum Then {
    /// The shared app; Background or Drive to turn on with it.
    Apps(Option<Mode>, Vec<(String, bool)>),
    /// A microphone (`true`) or a speaker.
    Device(bool, Vec<Endpoint>),
    Tray,
}

/// A popup menu, shown once the app is no longer borrowed: the menu runs a
/// message loop of its own, and the window has to keep taking updates and
/// painting meanwhile ([`run_menus`]).
struct Menu {
    items: Vec<Item>,
    /// Screen pixels, the menu's bottom left.
    at: POINT,
    /// The tray's menu: the window comes in front first, or a click
    /// elsewhere does not close the menu.
    front: bool,
    then: Then,
}

struct App {
    hwnd: HWND,
    pill: HWND,
    gfx: Gfx,
    surface: Option<Surface>,
    pill_surface: Option<Surface>,
    scale: f32,
    model: Model,
    view: View,
    pill_view: View,
    scene: Scene,
    pill_scene: Scene,
    backdrop: bool,
    dark: bool,
    tx: Sender<Command>,
    rx: Receiver<Update>,
    levels: Arc<Levels>,
    started: Instant,
    settings_path: Option<PathBuf>,
    dragging_field: bool,
    tracking: bool,
    /// TIMER_FRAME runs.
    animating: bool,
    /// When TIMER_WAKE is due, seconds on the model's clock.
    wake_at: Option<f64>,
    /// The surfaces' pixels are not the last scenes': paint all of them.
    repaint: bool,
    pill_repaint: bool,
    pill_at: POINT,
    /// When the orb's levels last followed the sound.
    levels_at: f64,
    icon: HICON,
    high_surrogate: Option<u16>,
    worker: Option<std::thread::JoinHandle<()>>,
    /// Approvals waiting for the app Drive acts in to be in front.
    release: Vec<Release>,
    menu: Option<Menu>,
    listing: Listing,
    /// Counts what makes a device menu that arrives late wrong (`Listing`).
    epoch: u64,
    /// Device lists by their number (`Listing::start`).
    devices_tx: Sender<(u64, Vec<Endpoint>)>,
    devices: Receiver<(u64, Vec<Endpoint>)>,
    /// When the window last stopped being the one in front.
    front_lost: Option<f64>,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("{what}: {e}")
}

/// The app's local log, `%LOCALAPPDATA%\Freefall\freefall-app.log`: what
/// happened and when (connects, Live, the microphone's level), never what
/// was said (`model::describe`). Kept under 1 MB.
pub fn log(line: &str) {
    use std::io::Write;
    static LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
    static START: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();
    let Some(dir) = std::env::var_os("LOCALAPPDATA").map(|d| PathBuf::from(d).join("Freefall")) else {
        return;
    };
    let _g = LOCK.lock();
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.join("freefall-app.log");
    if std::fs::metadata(&path).is_ok_and(|m| m.len() > 1 << 20) {
        let _ = std::fs::rename(&path, dir.join("freefall-app.old.log"));
    }
    let t = START.get_or_init(Instant::now).elapsed().as_secs_f64();
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{t:9.3} {line}");
    }
}

/// `--mic-test FILE`: open the microphone for 3 s and write what came in.
fn mic_test(path: &str) -> i32 {
    use crate::app::worker::Mic;
    // Check only: a prompt for this copy's path would not carry to the app's.
    let (_, access) = audio::microphone_access(false);
    let access = format!("Windows access: {access}\n");
    let (tx, rx) = channel::<Command>();
    let levels = Arc::new(Levels::default());
    let mut mic = WinMic::without_asking(tx, levels);
    let report = match mic.open() {
        Err(e) => format!("mic did not open: {e}"),
        Ok(()) => {
            std::thread::sleep(Duration::from_secs(3));
            mic.close();
            let chunks: Vec<Vec<u8>> = rx
                .try_iter()
                .filter_map(|c| if let Command::Audio(p) = c { Some(p) } else { None })
                .collect();
            let peak = chunks
                .iter()
                .map(|p| crate::app::model::loudness(p.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]))))
                .fold(0f32, f32::max);
            let zero = chunks.iter().filter(|p| p.iter().all(|b| *b == 0)).count();
            format!(
                "mic open: {} chunks of 40 ms, {zero} all zero, peak level {peak:.2}",
                chunks.len()
            )
        }
    };
    let report = format!("{access}{report}\n{}\n", audio::survey().join("\n"));
    let _ = std::fs::write(path, &report);
    0
}

fn lo(l: LPARAM) -> i32 {
    (l.0 & 0xFFFF) as i16 as i32
}

fn hi(l: LPARAM) -> i32 {
    ((l.0 >> 16) & 0xFFFF) as i16 as i32
}

fn settings_path() -> Option<PathBuf> {
    std::env::var_os("APPDATA").map(|d| PathBuf::from(d).join("Freefall").join("windows-app.txt"))
}

fn load_settings(path: &Option<PathBuf>) -> Settings {
    path.as_ref()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .map(|t| Settings::parse(&t))
        .unwrap_or_default()
}

/// The system's app theme: Settings > Personalization > Colors.
fn system_dark() -> bool {
    let mut value: u32 = 1;
    let mut size = size_of::<u32>() as u32;
    // SAFETY: a DWORD read into a local of that size.
    let r = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            w!(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"),
            w!("AppsUseLightTheme"),
            RRF_RT_REG_DWORD,
            None,
            Some(&mut value as *mut u32 as *mut core::ffi::c_void),
            Some(&mut size),
        )
    };
    r.is_ok() && value == 0
}

/// Dark title bar, rounded corners and Mica. False when this Windows has no
/// Mica (Windows 10): the window paints a solid background instead.
fn style_window(hwnd: HWND, dark: bool) -> bool {
    // SAFETY: DWM attributes of our own window, each value the documented size.
    unsafe {
        let dark = BOOL::from(dark);
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            &dark as *const BOOL as *const _,
            size_of::<BOOL>() as u32,
        );
        let corner = DWMWCP_ROUND;
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            &corner as *const _ as *const _,
            size_of_val(&corner) as u32,
        );
        let backdrop = DWMSBT_MAINWINDOW;
        let mica = DwmSetWindowAttribute(
            hwnd,
            DWMWA_SYSTEMBACKDROP_TYPE,
            &backdrop as *const _ as *const _,
            size_of_val(&backdrop) as u32,
        )
        .is_ok();
        if mica {
            let m = MARGINS {
                cxLeftWidth: -1,
                cxRightWidth: -1,
                cyTopHeight: -1,
                cyBottomHeight: -1,
            };
            let _ = DwmExtendFrameIntoClientArea(hwnd, &m);
        }
        mica
    }
}

/// The drop as an icon (window, taskbar, tray).
fn drop_icon(gfx: &Gfx, px: i32) -> Option<HICON> {
    let surface = Surface::new(px, px).ok()?;
    let p = Palette::new(false);
    let pad = px as f32 * 0.06;
    let ops = [Op::Drop {
        r: Rect::new(pad, pad, px as f32 - 2.0 * pad, px as f32 - 2.0 * pad),
        from: p.canopy_hi,
        to: p.canopy_deep,
    }];
    gfx.draw(&surface, 1.0, &ops, None).ok()?;
    // SAFETY: icon creation copies both bitmaps; the mask is all zeros so
    // the colour bitmap's alpha is used.
    unsafe {
        let mask = CreateBitmap(px, px, 1, 1, None);
        let info = ICONINFO {
            fIcon: true.into(),
            xHotspot: 0,
            yHotspot: 0,
            hbmMask: mask,
            hbmColor: surface.bitmap(),
        };
        let icon = CreateIconIndirect(&info).ok();
        let _ = DeleteObject(mask.into());
        icon
    }
}

fn work_area(hwnd: HWND) -> RECT {
    // SAFETY: monitor info for the window's monitor.
    unsafe {
        let mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        let _ = GetMonitorInfoW(mon, &mut info);
        info.rcWork
    }
}

fn clipboard_text(hwnd: HWND) -> Option<String> {
    // SAFETY: the clipboard is opened, read and closed here; the handle is
    // locked only while copied.
    unsafe {
        OpenClipboard(Some(hwnd)).ok()?;
        let out = (|| {
            let h = GetClipboardData(CF_UNICODETEXT.0 as u32).ok()?;
            let g = HGLOBAL(h.0);
            let p = GlobalLock(g) as *const u16;
            if p.is_null() {
                return None;
            }
            let mut n = 0;
            while *p.add(n) != 0 && n < 1 << 20 {
                n += 1;
            }
            let s = String::from_utf16_lossy(std::slice::from_raw_parts(p, n));
            let _ = GlobalUnlock(g);
            Some(s)
        })();
        let _ = CloseClipboard();
        out
    }
}

fn set_clipboard(hwnd: HWND, s: &str) {
    let wide: Vec<u16> = s.encode_utf16().chain(std::iter::once(0)).collect();
    // SAFETY: the clipboard owns the global memory once SetClipboardData succeeds.
    unsafe {
        if OpenClipboard(Some(hwnd)).is_err() {
            return;
        }
        let _ = EmptyClipboard();
        if let Ok(g) = GlobalAlloc(GMEM_MOVEABLE, wide.len() * 2) {
            let p = GlobalLock(g) as *mut u16;
            if !p.is_null() {
                std::ptr::copy_nonoverlapping(wide.as_ptr(), p, wide.len());
                let _ = GlobalUnlock(g);
                let _ = SetClipboardData(CF_UNICODETEXT.0 as u32, Some(HANDLE(g.0)));
            }
        }
        let _ = CloseClipboard();
    }
}

/// The apps with a visible window, by executable name.
fn running_apps() -> Vec<(String, bool)> {
    let windows: Vec<(String, bool)> = crate::win::probe::windows()
        .iter()
        .filter_map(|(_, w)| crate::win::probe::image_path(w.owner.pid).map(|p| (p, w.on_screen)))
        .collect();
    app_choices(&windows, "freefall-app")
}

/// The app Drive acts in, to bring to the front: the shared app's topmost
/// window, or with the whole screen shared the app the user was working in
/// (`ui::app_in_use`). Its window and its process.
fn app_in_use(shared: Option<&str>) -> Option<(isize, u32)> {
    match shared {
        Some(name) => {
            let binding = crate::win::find_target(name).ok()?;
            let windows = crate::win::probe::windows();
            let top = crate::winlist::paint_order(&windows, binding).last().map(|(h, _)| *h)?;
            Some((top, binding.pid))
        }
        None => ui::app_in_use(&crate::win::probe::raw_windows(), std::process::id()),
    }
}

/// The process of the window in front (a Store app's, not its frame's).
fn front_app() -> u32 {
    // SAFETY: a plain query.
    let front = unsafe { GetForegroundWindow() };
    crate::win::probe::owner_of(front).0
}

/// Where the pointer is, in screen pixels.
fn cursor() -> (i32, i32) {
    let mut pt = POINT::default();
    // SAFETY: a plain query into a local.
    unsafe {
        let _ = GetCursorPos(&mut pt);
    }
    (pt.x, pt.y)
}

/// Show a popup menu and wait for the choice: 0 for none.
fn track_menu(hwnd: HWND, m: &Menu) -> usize {
    // SAFETY: a popup menu created, tracked and destroyed here.
    unsafe {
        let Ok(menu) = CreatePopupMenu() else { return 0 };
        for item in &m.items {
            let _ = match item {
                Item::Pick { id, label, checked } => {
                    let flags = if *checked { MF_STRING | MF_CHECKED } else { MF_STRING };
                    AppendMenuW(menu, flags, *id, &HSTRING::from(label.as_str()))
                }
                Item::Note(label) => AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, &HSTRING::from(label.as_str())),
                Item::Line => AppendMenuW(menu, MF_SEPARATOR, 0, None),
            };
        }
        if m.front {
            let _ = SetForegroundWindow(hwnd);
        }
        let id = TrackPopupMenuEx(
            menu,
            (TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN).0,
            m.at.x,
            m.at.y,
            hwnd,
            None,
        );
        let _ = DestroyMenu(menu);
        if m.front {
            // Switches to this app for real, or the next tray menu closes
            // as soon as it opens (TrackPopupMenu's documented caveat).
            let _ = PostMessageW(Some(hwnd), WM_NULL, WPARAM(0), LPARAM(0));
        }
        id.0 as usize
    }
}

/// Show the menu the app asked for, outside its borrow: the menu's own
/// message loop dispatches the worker's updates, timers and paint to the
/// window procedures, which need the app. One menu at a time.
fn run_menus() {
    if IN_MENU.with(|m| m.get()) {
        return;
    }
    while let Some((hwnd, m)) = with_app(|a| a.menu.take().map(|m| (a.hwnd, m))).flatten() {
        IN_MENU.with(|f| f.set(true));
        let id = track_menu(hwnd, &m);
        IN_MENU.with(|f| f.set(false));
        with_app(|a| a.chosen(m.then, id));
    }
}

/// The pointer and the front app instance, for Drive's `client.state`.
fn front_state() -> (
    freefall_client_core::protocol::Point,
    Option<freefall_client_core::privacy::TargetBinding>,
) {
    let mut pt = POINT::default();
    // SAFETY: plain queries of the cursor and the foreground window.
    let front = unsafe {
        let _ = GetCursorPos(&mut pt);
        windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow()
    };
    // A Store app's own process, not the frame host that draws every one.
    let (pid, _) = crate::win::probe::owner_of(front);
    let binding = (pid != 0)
        .then(|| crate::win::probe::start_time(pid))
        .flatten()
        .map(|start_time| freefall_client_core::privacy::TargetBinding { pid, start_time });
    (
        freefall_client_core::protocol::Point {
            x: pt.x as f64,
            y: pt.y as f64,
        },
        binding,
    )
}

impl App {
    fn palette(&self) -> Palette {
        Palette::new(self.dark)
    }

    fn save(&self) {
        if let Some(p) = &self.settings_path {
            if let Some(dir) = p.parent() {
                let _ = std::fs::create_dir_all(dir);
            }
            let _ = std::fs::write(p, self.model.settings.render());
        }
    }

    fn configure(&mut self) {
        self.model.settings.fix();
        self.save();
        let _ = self.tx.send(Command::Configure(self.model.settings.clone()));
    }

    /// The window is the one in front (not just open under other apps).
    fn window_front(&self) -> bool {
        // SAFETY: a plain query.
        unsafe { GetForegroundWindow() == self.hwnd }
    }

    fn window_shown(&self) -> bool {
        // SAFETY: queries on our own window.
        unsafe { IsWindowVisible(self.hwnd).as_bool() && !IsIconic(self.hwnd).as_bool() }
    }

    /// Seconds since the app started: the model's clock.
    fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    /// The worker's updates and the device lists that came in. Every frame
    /// reads them, so a wake-up that went missing loses nothing.
    fn drain(&mut self) {
        while let Ok(u) = self.rx.try_recv() {
            // A request heard in Drive: get out of the shared app's way before
            // the planner's clicks and keys arrive (they go only to the app in front).
            let heard = matches!(&u, Update::Event(BrainEvent::LiveTranscript(t)) if t.role == "user" && t.r#final);
            // An approval held back for an action that is gone stays unsent.
            match &u {
                Update::ConfirmGone(id) => self.release.retain(|r| r.id != *id),
                Update::Stopped | Update::Unreachable(_) | Update::NoApp(_) => self.release.clear(),
                _ => {}
            }
            self.model.apply(u);
            if heard {
                self.step_aside();
            }
        }
        while let Ok((n, list)) = self.devices.try_recv() {
            if let Some(capture) = self.listing.arrived(n, self.epoch, self.window_shown()) {
                self.device_menu(capture, list);
            }
        }
    }

    /// In Drive, with our window in front: bring the app Drive acts in
    /// forward and hide the window. Drive acts with the real pointer and
    /// keys: they go to the app in front, and with one app shared Drive
    /// refuses them anywhere else. Our window is left out of the frames, so
    /// the agent cannot see it, and a click meant for what lies under it
    /// would land on it. Returns the app's process.
    fn step_aside(&mut self) -> Option<u32> {
        if self.model.settings.mode != Mode::Drive || !self.window_shown() {
            return None;
        }
        log("ui: Drive steps aside");
        let app = app_in_use(self.model.settings.private.as_deref());
        // While our window is still in front, so Windows lets it.
        if let Some((hwnd, _)) = app {
            // SAFETY: a top-level window of another app.
            unsafe {
                let _ = SetForegroundWindow(crate::win::probe::hwnd(hwnd));
            }
        }
        self.hide_window();
        app.map(|(_, pid)| pid)
    }

    /// Send the held-back approvals whose app is in front; check the
    /// others again shortly.
    fn release_if_due(&mut self) {
        let (now, front, pointer) = (self.now(), front_app(), cursor());
        let mut due = Vec::new();
        self.release.retain_mut(|r| {
            let go = r.due(now, front, pointer);
            if go {
                due.push(r.id.clone());
            }
            !go
        });
        for id in due {
            log("ui: approval sent");
            let _ = self.tx.send(Command::Confirm(id, true));
        }
        // SAFETY: a timer on our own window.
        unsafe {
            if self.release.is_empty() {
                let _ = KillTimer(Some(self.hwnd), TIMER_RELEASE);
            } else {
                SetTimer(Some(self.hwnd), TIMER_RELEASE, 20, None);
            }
        }
    }

    /// Lay out and paint what changed, then wait for the next change.
    /// Called for every change, frame after frame while something moves,
    /// and once when a countdown or a notice changes.
    fn frame(&mut self) {
        let now = self.now();
        // The clock first: updates are stamped with it (a notice's end, a
        // countdown's deadline).
        self.model.tick(now);
        self.drain();
        let dt = now - self.levels_at;
        self.levels_at = now;
        self.model.mic_level = ui::smooth(self.model.mic_level, self.levels.mic(), dt);
        self.model.out_level = ui::smooth(self.model.out_level, self.levels.out(), dt);
        self.model.speaking = self.levels.playing();
        let p = self.palette();
        let shown = self.window_shown();
        if shown {
            self.window_frame(&p);
        }
        let pill = self.pill_frame(&p);
        self.schedule(shown || pill);
    }

    /// Paint the window where its scene changed.
    fn window_frame(&mut self, p: &Palette) {
        let scene = scene::window(&self.model, &self.view, p, &self.gfx, self.backdrop);
        let (w, h) = (
            (size::WIDTH * self.scale).round() as i32,
            (size::HEIGHT * self.scale).round() as i32,
        );
        let mut full = self.repaint;
        if self.surface.as_ref().is_none_or(|s| s.w != w || s.h != h) {
            self.surface = Surface::new(w, h).ok();
            full = true;
        }
        let damage = if full {
            Damage::Full
        } else {
            scene::damage(
                &self.scene.ops,
                &scene.ops,
                Rect::new(0.0, 0.0, size::WIDTH, size::HEIGHT),
            )
        };
        self.scene = scene;
        let Some(s) = &self.surface else { return };
        let clear = if self.backdrop { None } else { Some(p.window) };
        let drawn = match &damage {
            Damage::None => return,
            Damage::Full => self.gfx.draw(s, self.scale, &self.scene.ops, clear),
            Damage::Rects(rs) => self.gfx.draw_rects(s, self.scale, &self.scene.ops, clear, rs),
        };
        self.repaint = drawn.is_err();
        // SAFETY: repaint our own window.
        unsafe {
            match &damage {
                Damage::Rects(rs) if !self.repaint => {
                    for r in rs {
                        let [left, top, right, bottom] = r.pixels(self.scale, s.w, s.h);
                        let px = RECT {
                            left,
                            top,
                            right,
                            bottom,
                        };
                        let _ = InvalidateRect(Some(self.hwnd), Some(&px), false);
                    }
                }
                _ => {
                    let _ = InvalidateRect(Some(self.hwnd), None, false);
                }
            }
        }
    }

    /// Frame after frame while something moves where it shows; otherwise
    /// one wake-up when the countdown or a notice changes, or none.
    fn schedule(&mut self, visible: bool) {
        let animate = visible && self.model.animating();
        let wake = if visible && !animate {
            ui::next_change(&self.model)
        } else {
            None
        };
        // SAFETY: timers on our own window.
        unsafe {
            if animate != self.animating {
                self.animating = animate;
                if animate {
                    SetTimer(Some(self.hwnd), TIMER_FRAME, FRAME_MS, None);
                } else {
                    let _ = KillTimer(Some(self.hwnd), TIMER_FRAME);
                }
            }
            if wake != self.wake_at {
                self.wake_at = wake;
                match wake {
                    Some(t) => {
                        let ms = ((t - self.model.now) * 1000.0).ceil().clamp(0.0, 3.6e6) as u32 + 1;
                        SetTimer(Some(self.hwnd), TIMER_WAKE, ms, None);
                    }
                    None => {
                        let _ = KillTimer(Some(self.hwnd), TIMER_WAKE);
                    }
                }
            }
        }
    }

    /// The pill shows while the window does not and Live is on, a task
    /// runs or a confirmation waits (`ui::pill_shows`). True when it shows.
    fn pill_frame(&mut self, p: &Palette) -> bool {
        // SAFETY: our own layered window.
        unsafe {
            if !ui::pill_shows(&self.model, self.window_shown(), self.window_front()) {
                if IsWindowVisible(self.pill).as_bool() {
                    let _ = ShowWindow(self.pill, SW_HIDE);
                }
                return false;
            }
            let scale = GetDpiForWindow(self.pill).max(96) as f32 / 96.0;
            let tall = scene::pill_height(&self.model, &self.gfx);
            let (w, h) = ((size::PILL_WIDTH * scale).round() as i32, (tall * scale).round() as i32);
            let scene = scene::pill(&self.model, &self.pill_view, p, &self.gfx);
            let mut full = self.pill_repaint || !IsWindowVisible(self.pill).as_bool();
            if self.pill_surface.as_ref().is_none_or(|s| s.w != w || s.h != h) {
                self.pill_surface = Surface::new(w, h).ok();
                full = true;
            }
            let work = work_area(self.hwnd);
            let pos = POINT {
                x: work.left + (work.right - work.left - w) / 2,
                y: work.bottom - h - (16.0 * scale) as i32,
            };
            if pos != self.pill_at {
                self.pill_at = pos;
                full = true;
            }
            let damage = if full {
                Damage::Full
            } else {
                let area = Rect::new(0.0, 0.0, size::PILL_WIDTH, tall);
                scene::damage(&self.pill_scene.ops, &scene.ops, area)
            };
            self.pill_scene = scene;
            // In Drive the pill lets clicks through: the agent cannot see it
            // (it is out of the frames), so it must never catch a click
            // meant for the app beneath. Esc twice or the mouse stop Drive.
            let ex = GetWindowLongPtrW(self.pill, GWL_EXSTYLE);
            let through = WS_EX_TRANSPARENT.0 as isize;
            let want = if self.model.settings.mode == Mode::Drive {
                ex | through
            } else {
                ex & !through
            };
            if want != ex {
                SetWindowLongPtrW(self.pill, GWL_EXSTYLE, want);
            }
            let Some(s) = &self.pill_surface else { return true };
            // Only the changed pixels go to the screen: the orb, mostly.
            let dirty = match &damage {
                Damage::None => return true,
                Damage::Full => self.gfx.draw(s, scale, &self.pill_scene.ops, None).map(|_| None),
                Damage::Rects(rs) => self.gfx.draw_rects(s, scale, &self.pill_scene.ops, None, rs).map(|_| {
                    let all = rs.iter().skip(1).fold(rs[0], |a, r| a.union(r));
                    let [left, top, right, bottom] = all.pixels(scale, s.w, s.h);
                    Some(RECT {
                        left,
                        top,
                        right,
                        bottom,
                    })
                }),
            };
            self.pill_repaint = dirty.is_err();
            let Ok(dirty) = dirty else { return true };
            let sz = SIZE { cx: w, cy: h };
            let src = POINT { x: 0, y: 0 };
            let blend = BLENDFUNCTION {
                BlendOp: AC_SRC_OVER as u8,
                BlendFlags: 0,
                SourceConstantAlpha: 255,
                AlphaFormat: AC_SRC_ALPHA as u8,
            };
            let screen = GetDC(None);
            let info = UPDATELAYEREDWINDOWINFO {
                cbSize: size_of::<UPDATELAYEREDWINDOWINFO>() as u32,
                hdcDst: screen,
                pptDst: &pos,
                psize: &sz,
                hdcSrc: s.dc,
                pptSrc: &src,
                crKey: COLORREF(0),
                pblend: &blend,
                dwFlags: ULW_ALPHA,
                prcDirty: dirty.as_ref().map_or(std::ptr::null(), |r| r as *const RECT),
            };
            let _ = UpdateLayeredWindowIndirect(self.pill, &info);
            ReleaseDC(None, screen);
            if !IsWindowVisible(self.pill).as_bool() {
                let _ = ShowWindow(self.pill, SW_SHOWNOACTIVATE);
            }
        }
        true
    }

    fn dip(&self, l: LPARAM) -> (f32, f32) {
        (lo(l) as f32 / self.scale, hi(l) as f32 / self.scale)
    }

    fn show(&mut self) {
        // SAFETY: our own window.
        unsafe {
            let _ = ShowWindow(self.hwnd, SW_RESTORE);
            let _ = SetForegroundWindow(self.hwnd);
        }
        self.frame();
    }

    fn hide(&mut self) {
        self.hide_window();
        self.frame();
    }

    /// Hide without painting: for callers that paint afterwards.
    fn hide_window(&mut self) {
        if self.view.focused {
            self.focus_field(false);
        }
        // A device menu still on its way must not open now.
        self.epoch += 1;
        // SAFETY: our own window.
        unsafe {
            let _ = ShowWindow(self.hwnd, SW_HIDE);
        }
    }

    fn toggle_live(&mut self) {
        if self.model.live == Live::Off {
            if !self.model.ready() {
                log("ui: Live on refused, not connected");
                self.model.note("Freefall is not connected to the brain yet.", true);
                return;
            }
            self.model.live = Live::Starting;
            log("ui: Live on");
            let _ = self.tx.send(Command::Live(true));
            // Drive talks to the pill and acts in the shared app, which must be in front.
            self.step_aside();
        } else {
            self.model.live = Live::Off;
            self.model.hearing = false;
            log("ui: Live off");
            let _ = self.tx.send(Command::Live(false));
        }
    }

    fn submit(&mut self) {
        let text = self.model.draft.text().trim().to_string();
        if text.is_empty() {
            return;
        }
        if !self.model.ready() {
            self.model.note("Freefall is not connected to the brain yet.", true);
            return;
        }
        self.model.draft.take();
        self.view.field_scroll = 0.0;
        self.model.apply(Update::Event(
            freefall_client_core::protocol::BrainEvent::LiveTranscript(
                freefall_client_core::protocol::LiveTranscript {
                    role: "user".into(),
                    text: text.clone(),
                    r#final: true,
                },
            ),
        ));
        let _ = self.tx.send(Command::Ask(text));
        // Drive acts with the real pointer and keys in the shared app, which
        // must be in front: step aside and bring it forward.
        self.step_aside();
    }

    /// A menu at the bottom left of the control `hit` (or `or`).
    fn menu_at(&self, hit: &Hit, or: Option<&Hit>) -> POINT {
        let at = self
            .scene
            .hit_rect(hit)
            .or_else(|| or.and_then(|h| self.scene.hit_rect(h)))
            .unwrap_or_default();
        let mut pt = POINT {
            x: (at.x * self.scale) as i32,
            y: (at.y * self.scale) as i32,
        };
        // SAFETY: our own window.
        unsafe {
            let _ = windows::Win32::Graphics::Gdi::ClientToScreen(self.hwnd, &mut pt);
        }
        pt
    }

    /// Show `m` once the app is no longer borrowed ([`run_menus`]).
    fn open_menu(&mut self, m: Menu) {
        // A device menu still on its way must not open over this one.
        self.epoch += 1;
        self.menu = Some(m);
    }

    /// Share one app (Private mode) or the full screen, from a menu.
    fn pick_app(&mut self, then: Option<Mode>) {
        let apps = running_apps();
        let current = self.model.settings.private.clone();
        let mut items = Vec::new();
        // Background and Drive act in one app: no Full screen for them.
        if let Some(m) = then {
            items.push(Item::Note(format!(
                "{} acts in one app:",
                crate::app::model::mode_title(m)
            )));
        } else {
            items.push(Item::Pick {
                id: 1,
                label: "Full screen".into(),
                checked: current.is_none(),
            });
        }
        items.push(Item::Line);
        if apps.is_empty() {
            items.push(Item::Note("No other app has a window".into()));
        }
        for (i, (a, on_screen)) in apps.iter().enumerate() {
            // A minimized app cannot be shared until its window is back.
            let label = if *on_screen {
                format!("Only {a}")
            } else {
                format!("Only {a}  \u{00b7} not on screen")
            };
            items.push(Item::Pick {
                id: 100 + i,
                label,
                checked: current.as_deref().is_some_and(|c| c.eq_ignore_ascii_case(a)),
            });
        }
        let at = self.menu_at(&Hit::Sharing, Some(&Hit::Mode(Mode::Background)));
        self.open_menu(Menu {
            items,
            at,
            front: false,
            then: Then::Apps(then, apps),
        });
    }

    fn app_chosen(&mut self, then: Option<Mode>, apps: &[(String, bool)], chosen: usize) {
        match chosen {
            0 => {
                if let Some(m) = then {
                    let name = crate::app::model::mode_title(m);
                    self.model.note(
                        format!("{name} is not on yet: it acts in one app. Pick the app from the menu to turn it on."),
                        true,
                    );
                }
                return;
            }
            1 => self.model.settings.private = None,
            n => {
                let Some((app, _)) = apps.get(n - 100) else { return };
                self.model.settings.private = Some(app.clone());
                if let Some(m) = then {
                    self.model.settings.mode = m;
                }
            }
        }
        self.configure();
    }

    /// Pick the microphone (`capture`) or the speaker from a menu. Each
    /// microphone is listened to for a moment: one that hears nothing at
    /// all is marked, so a dead input is easy to tell from the real one.
    /// That takes a while, so the list comes from a thread of its own and
    /// the menu opens when it is there ([`App::drain`]).
    fn pick_device(&mut self, capture: bool) {
        let Some(list) = self.listing.start(capture, self.epoch, self.now()) else {
            return;
        };
        let tx = self.devices_tx.clone();
        let raw = self.hwnd.0 as isize;
        let spawned = std::thread::Builder::new()
            .name("freefall-devices".into())
            .spawn(move || {
                // `endpoints` sets up COM on this thread itself.
                let _ = tx.send((list, audio::endpoints(capture)));
                // SAFETY: wakes the UI thread; a window gone by now ignores it.
                unsafe {
                    let _ = PostMessageW(Some(HWND(raw as *mut _)), WM_APP_DEVICES, WPARAM(0), LPARAM(0));
                }
            });
        if spawned.is_err() {
            self.listing.cancel(list);
        }
    }

    /// The device list is here: its menu.
    fn device_menu(&mut self, capture: bool, list: Vec<Endpoint>) {
        let current = if capture {
            self.model.settings.mic.clone()
        } else {
            self.model.settings.speaker.clone()
        };
        let default_name = list
            .iter()
            .find(|e| e.default)
            .map(|e| e.name.clone())
            .unwrap_or_default();
        let first = if default_name.is_empty() {
            "Windows default".to_string()
        } else {
            format!("Windows default ({default_name})")
        };
        let mut items = vec![
            Item::Pick {
                id: 1,
                label: first,
                checked: current.is_none(),
            },
            Item::Line,
        ];
        if list.is_empty() {
            let none = if capture {
                "No microphone found"
            } else {
                "No speaker found"
            };
            items.push(Item::Note(none.into()));
        }
        for (i, e) in list.iter().enumerate() {
            let silent = e.level_db.is_some_and(|db| db < -100.0);
            items.push(Item::Pick {
                id: 100 + i,
                label: format!("{}{}", e.name, if silent { "  \u{00b7} no sound" } else { "" }),
                checked: current.as_ref().is_some_and(|(id, _)| *id == e.id),
            });
        }
        let at = self.menu_at(if capture { &Hit::Microphone } else { &Hit::Speaker }, None);
        self.open_menu(Menu {
            items,
            at,
            front: false,
            then: Then::Device(capture, list),
        });
    }

    fn device_chosen(&mut self, capture: bool, list: &[Endpoint], chosen: usize) {
        let pick = match chosen {
            0 => return,
            1 => None,
            n => match list.get(n - 100) {
                Some(e) => Some((e.id.clone(), e.name.clone())),
                None => return,
            },
        };
        log(&format!(
            "ui: {} {}",
            if capture { "microphone" } else { "speaker" },
            if pick.is_some() { "chosen" } else { "default" }
        ));
        if capture {
            self.model.settings.mic = pick;
        } else {
            self.model.settings.speaker = pick;
        }
        self.configure();
    }

    /// A menu was closed with `id` (0: nothing chosen).
    fn chosen(&mut self, then: Then, id: usize) {
        self.model.tick(self.now());
        match then {
            Then::Apps(mode, apps) => self.app_chosen(mode, &apps, id),
            Then::Device(capture, list) => self.device_chosen(capture, &list, id),
            Then::Tray => match id {
                1 => self.show(),
                2 => self.toggle_live(),
                3 => return self.quit(),
                _ => {}
            },
        }
        self.frame();
    }

    fn activate(&mut self, hit: Hit) {
        self.model.tick(self.now());
        match hit {
            Hit::Close => self.hide(),
            Hit::Minimize => {
                // SAFETY: our own window.
                unsafe {
                    let _ = ShowWindow(self.hwnd, SW_MINIMIZE);
                }
            }
            Hit::LiveSwitch => self.toggle_live(),
            Hit::SpeakSwitch => {
                self.model.settings.speak = !self.model.settings.speak;
                self.configure();
            }
            // Drive asks first, in the window; then, like Background, it needs one app.
            Hit::Mode(Mode::Drive) if !self.model.settings.drive_consent => self.model.drive_prompt = true,
            Hit::Mode(m) => {
                self.model.drive_prompt = false;
                // Background acts in one app; Drive may use the whole screen.
                if m == Mode::Background && self.model.settings.private.is_none() {
                    self.pick_app(Some(m));
                } else if self.model.settings.mode != m {
                    self.model.settings.mode = m;
                    self.configure();
                }
            }
            Hit::AllowDrive => {
                log("ui: Drive allowed");
                self.model.drive_prompt = false;
                self.model.settings.drive_consent = true;
                self.model.settings.mode = Mode::Drive;
                self.configure();
            }
            Hit::DenyDrive => self.model.drive_prompt = false,
            Hit::Send => self.submit(),
            Hit::Allow(id) => {
                self.model.apply(Update::ConfirmGone(id.clone()));
                if self.model.settings.mode == Mode::Drive {
                    // Out of Drive's way first: the approved action goes to
                    // the app in front, which must not be this window.
                    let app = self.step_aside();
                    self.release.push(Release::new(id, self.now(), app, cursor()));
                    self.release_if_due();
                } else {
                    let _ = self.tx.send(Command::Confirm(id, true));
                }
            }
            Hit::Deny(id) => {
                let _ = self.tx.send(Command::Confirm(id.clone(), false));
                self.model.apply(Update::ConfirmGone(id));
            }
            Hit::Stop => {
                self.release.clear();
                let _ = self.tx.send(Command::Stop);
            }
            Hit::Sharing => self.pick_app(None),
            Hit::FullScreen => {
                self.model.settings.private = None;
                self.configure();
            }
            Hit::Microphone => self.pick_device(true),
            Hit::Speaker => self.pick_device(false),
            Hit::Retry => {
                let _ = self.tx.send(Command::Retry);
            }
            Hit::Clear => self.model.turns.clear(),
            Hit::Open => self.show(),
            _ => {}
        }
        self.frame();
    }

    /// Keep the caret inside the field.
    fn follow_caret(&mut self) {
        let text = self.model.draft.text().to_string();
        let at = self.model.draft.utf16_at(self.model.draft.caret());
        let x = self.gfx.caret_x(&text, Text::Body, at);
        let w = self.scene.field_text.w.max(40.0);
        if x - self.view.field_scroll > w - 6.0 {
            self.view.field_scroll = x - w + 6.0;
        }
        if x - self.view.field_scroll < 0.0 {
            self.view.field_scroll = x;
        }
        let (tw, _) = self.gfx.size(&text, Text::Body, 100_000.0, false);
        self.view.field_scroll = self.view.field_scroll.clamp(0.0, (tw - w + 6.0).max(0.0));
        self.view.caret_on = true;
        // SAFETY: the caret blink timer on our own window.
        unsafe {
            SetTimer(Some(self.hwnd), TIMER_CARET, 530, None);
        }
        self.place_ime();
    }

    /// The IME's composition window goes where the caret is.
    fn place_ime(&self) {
        let Some(c) = self.scene.caret else { return };
        // SAFETY: our own window's input context, released at once.
        unsafe {
            let ctx = ImmGetContext(self.hwnd);
            if ctx.is_invalid() {
                return;
            }
            let form = COMPOSITIONFORM {
                dwStyle: CFS_POINT,
                ptCurrentPos: POINT {
                    x: (c.x * self.scale) as i32,
                    y: (c.y * self.scale) as i32,
                },
                ..Default::default()
            };
            let _ = ImmSetCompositionWindow(ctx, &form);
            let _ = ImmReleaseContext(self.hwnd, ctx);
        }
    }

    fn field_click(&mut self, x: f32, extend: bool) {
        let text = self.model.draft.text().to_string();
        let local = x - self.scene.field_text.x + self.view.field_scroll;
        let at = self.gfx.index_at(&text, Text::Body, local.max(0.0));
        let byte = self.model.draft.byte_at_utf16(at);
        self.model.draft.click(byte, extend);
    }

    fn focus_field(&mut self, on: bool) {
        self.view.focused = on;
        if on {
            // SAFETY: keyboard focus to our own window.
            unsafe {
                let _ = SetFocus(Some(self.hwnd));
            }
            self.follow_caret();
        } else {
            // SAFETY: our own timer.
            unsafe {
                let _ = KillTimer(Some(self.hwnd), TIMER_CARET);
            }
        }
    }

    fn key(&mut self, vk: u16) -> bool {
        // SAFETY: key state of this thread's input.
        let (ctrl, shift, alt) = unsafe {
            (
                GetKeyState(VK_CONTROL.0 as i32) < 0,
                GetKeyState(VK_SHIFT.0 as i32) < 0,
                GetKeyState(VK_MENU.0 as i32) < 0,
            )
        };
        let f = &mut self.model.draft;
        match vk {
            v if v == VK_LEFT.0 => f.left(ctrl, shift),
            v if v == VK_RIGHT.0 => f.right(ctrl, shift),
            v if v == VK_HOME.0 => f.home(shift),
            v if v == VK_END.0 => f.end(shift),
            v if v == VK_BACK.0 => f.backspace(ctrl),
            v if v == VK_DELETE.0 => f.delete(ctrl),
            v if v == VK_RETURN.0 => {
                self.submit();
                return true;
            }
            v if v == VK_ESCAPE.0 => {
                self.focus_field(false);
                return true;
            }
            v => match ui::shortcut(v, ctrl, alt) {
                Some(Shortcut::SelectAll) => f.select_all(),
                Some(Shortcut::Copy) => {
                    if let Some(t) = f.selected_text() {
                        let t = t.to_string();
                        set_clipboard(self.hwnd, &t);
                    }
                }
                Some(Shortcut::Cut) => {
                    if let Some(t) = f.selected_text() {
                        let t = t.to_string();
                        set_clipboard(self.hwnd, &t);
                        self.model.draft.backspace(false);
                    }
                }
                Some(Shortcut::Paste) => {
                    if let Some(t) = clipboard_text(self.hwnd) {
                        self.model.draft.insert(&t);
                    }
                }
                // AltGr letters among them: the character comes as WM_CHAR.
                None => return false,
            },
        }
        self.follow_caret();
        true
    }

    fn char(&mut self, unit: u16) {
        let s = match unit {
            0xD800..=0xDBFF => {
                self.high_surrogate = Some(unit);
                return;
            }
            0xDC00..=0xDFFF => match self.high_surrogate.take() {
                Some(h) => String::from_utf16_lossy(&[h, unit]),
                None => return,
            },
            u if u < 0x20 || u == 0x7F => return,
            u => String::from_utf16_lossy(&[u]),
        };
        if !self.view.focused {
            self.focus_field(true);
        }
        self.model.draft.insert(&s);
        self.follow_caret();
    }

    fn set_cursor(&self, hit: Option<&Hit>) {
        let id = match hit {
            Some(Hit::Field) => IDC_IBEAM,
            Some(Hit::Drag) | None => IDC_ARROW,
            Some(_) => IDC_HAND,
        };
        // SAFETY: a system cursor.
        unsafe {
            if let Ok(c) = LoadCursorW(None, id) {
                SetCursor(Some(HCURSOR(c.0)));
            }
        }
    }

    fn tray(&self, add: bool) {
        let mut nid = NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
            uCallbackMessage: WM_APP_TRAY,
            hIcon: self.icon,
            ..Default::default()
        };
        for (d, s) in nid.szTip.iter_mut().zip("Freefall".encode_utf16()) {
            *d = s;
        }
        // SAFETY: our own notification icon.
        unsafe {
            if add {
                let _ = Shell_NotifyIconW(NIM_ADD, &nid);
                nid.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                let _ = Shell_NotifyIconW(NIM_SETVERSION, &nid);
            } else {
                let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
            }
        }
    }

    fn tray_menu(&mut self) {
        let live = if self.model.live == Live::Off {
            "Turn Live on"
        } else {
            "Turn Live off"
        };
        let pick = |id: usize, label: &str| Item::Pick {
            id,
            label: label.into(),
            checked: false,
        };
        let mut at = POINT::default();
        // SAFETY: a plain query.
        unsafe {
            let _ = GetCursorPos(&mut at);
        }
        self.open_menu(Menu {
            items: vec![
                pick(1, "Open Freefall"),
                pick(2, live),
                Item::Line,
                pick(3, "Quit Freefall"),
            ],
            at,
            front: true,
            then: Then::Tray,
        });
    }

    fn quit(&mut self) {
        let _ = self.tx.send(Command::Quit);
        if let Some(w) = self.worker.take() {
            // The worker ends its session (Live off, held input let go) first.
            let deadline = Instant::now() + Duration::from_secs(3);
            while !w.is_finished() && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(20));
            }
        }
        self.tray(false);
        // SAFETY: our own windows.
        unsafe {
            let _ = DestroyWindow(self.pill);
            let _ = DestroyWindow(self.hwnd);
        }
    }
}

fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|a| a.try_borrow_mut().ok().and_then(|mut a| a.as_mut().map(f)))
}

/// Drive's own clicks and keys (`ui::agent_input`), for the message just
/// taken from this thread's queue.
fn from_agent(msg: u32) -> bool {
    // SAFETY: a plain query about this thread's last message.
    ui::agent_input(msg, unsafe { GetMessageExtraInfo() }.0)
}

extern "system" fn window_proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    if from_agent(msg) {
        return LRESULT(0);
    }
    let r = window_message(hwnd, msg, wp, lp);
    run_menus();
    r
}

fn window_message(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    // SAFETY: the default procedure for everything not handled.
    let default = || unsafe { DefWindowProcW(hwnd, msg, wp, lp) };
    match msg {
        // The whole window is client area: the title bar is ours.
        WM_NCCALCSIZE if wp.0 != 0 => LRESULT(0),
        WM_ERASEBKGND => LRESULT(1),
        // One size: the layout is fixed (snap and Win+arrows cannot stretch it).
        WM_GETMINMAXINFO => {
            with_app(|a| {
                let (w, h) = (
                    (size::WIDTH * a.scale).round() as i32,
                    (size::HEIGHT * a.scale).round() as i32,
                );
                // SAFETY: Windows passes a MINMAXINFO for us to fill.
                let info = unsafe { &mut *(lp.0 as *mut MINMAXINFO) };
                info.ptMinTrackSize = POINT { x: w, y: h };
                info.ptMaxTrackSize = POINT { x: w, y: h };
            });
            LRESULT(0)
        }
        WM_NCHITTEST => with_app(|a| {
            let mut pt = POINT { x: lo(lp), y: hi(lp) };
            // SAFETY: our own window.
            unsafe {
                let _ = windows::Win32::Graphics::Gdi::ScreenToClient(hwnd, &mut pt);
            }
            let (x, y) = (pt.x as f32 / a.scale, pt.y as f32 / a.scale);
            match a.scene.hit(x, y) {
                Some(Hit::Drag) => LRESULT(HTCAPTION as isize),
                _ => LRESULT(HTCLIENT as isize),
            }
        })
        .unwrap_or_else(default),
        WM_PAINT => {
            let painted = with_app(|a| {
                let mut ps = PAINTSTRUCT::default();
                // SAFETY: paint from our surface into our window, only
                // what is invalid.
                unsafe {
                    let dc = BeginPaint(hwnd, &mut ps);
                    let r = ps.rcPaint;
                    if let Some(s) = &a.surface {
                        let (w, h) = (r.right - r.left, r.bottom - r.top);
                        let _ = BitBlt(dc, r.left, r.top, w, h, Some(s.dc), r.left, r.top, SRCCOPY);
                    }
                    let _ = EndPaint(hwnd, &ps);
                }
            });
            // Validated either way, or Windows asks again at once.
            if painted.is_some() { LRESULT(0) } else { default() }
        }
        WM_TIMER => {
            with_app(|a| match wp.0 {
                TIMER_RELEASE => a.release_if_due(),
                id => {
                    if id == TIMER_CARET {
                        a.view.caret_on = !a.view.caret_on;
                    }
                    if id == TIMER_WAKE {
                        a.wake_at = None;
                        // SAFETY: our own timer, once.
                        unsafe {
                            let _ = KillTimer(Some(hwnd), TIMER_WAKE);
                        }
                    }
                    a.frame();
                }
            });
            LRESULT(0)
        }
        // A frame reads the updates and the device lists.
        WM_APP_UPDATE | WM_APP_DEVICES => {
            with_app(|a| a.frame());
            LRESULT(0)
        }
        WM_MOUSEMOVE => {
            with_app(|a| {
                let (x, y) = a.dip(lp);
                if !a.tracking {
                    let mut t = TRACKMOUSEEVENT {
                        cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                        dwFlags: TME_LEAVE,
                        hwndTrack: hwnd,
                        dwHoverTime: 0,
                    };
                    // SAFETY: tracking our own window.
                    unsafe {
                        let _ = TrackMouseEvent(&mut t);
                    }
                    a.tracking = true;
                }
                if a.dragging_field {
                    a.field_click(x, true);
                    a.follow_caret();
                }
                let hover = a.scene.hit(x, y).cloned();
                if hover != a.view.hover {
                    a.view.hover = hover;
                    a.frame();
                }
            });
            LRESULT(0)
        }
        WM_MOUSELEAVE => {
            with_app(|a| {
                a.tracking = false;
                a.view.hover = None;
                a.frame();
            });
            LRESULT(0)
        }
        WM_SETCURSOR => with_app(|a| {
            let mut pt = POINT::default();
            // SAFETY: cursor position in our window.
            unsafe {
                let _ = GetCursorPos(&mut pt);
                let _ = windows::Win32::Graphics::Gdi::ScreenToClient(hwnd, &mut pt);
            }
            let hit = a.scene.hit(pt.x as f32 / a.scale, pt.y as f32 / a.scale).cloned();
            if (lp.0 & 0xFFFF) as u32 == HTCLIENT {
                a.set_cursor(hit.as_ref());
                LRESULT(1)
            } else {
                default()
            }
        })
        .unwrap_or_else(default),
        WM_LBUTTONDOWN | WM_LBUTTONDBLCLK => {
            with_app(|a| {
                let (x, y) = a.dip(lp);
                let hit = a.scene.hit(x, y).cloned();
                a.view.pressed = hit.clone();
                if hit == Some(Hit::Field) {
                    let shift = (wp.0 & 0x4) != 0;
                    if !a.view.focused {
                        a.focus_field(true);
                    }
                    if msg == WM_LBUTTONDBLCLK {
                        a.model.draft.select_all();
                    } else {
                        a.field_click(x, shift);
                        a.dragging_field = true;
                    }
                    a.follow_caret();
                } else if a.view.focused && hit != Some(Hit::Send) {
                    a.focus_field(false);
                }
                // SAFETY: mouse capture for our own window.
                unsafe {
                    SetCapture(hwnd);
                }
                a.frame();
            });
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            with_app(|a| {
                // SAFETY: our own capture.
                unsafe {
                    let _ = ReleaseCapture();
                }
                a.dragging_field = false;
                let (x, y) = a.dip(lp);
                let hit = a.scene.hit(x, y).cloned();
                if let Some(h) = hit.filter(|h| a.view.pressed.as_ref() == Some(h)) {
                    a.activate(h);
                }
                a.view.pressed = None;
                a.frame();
            });
            LRESULT(0)
        }
        WM_MOUSEWHEEL => {
            with_app(|a| {
                let delta = ((wp.0 >> 16) & 0xFFFF) as i16 as f32 / 120.0;
                a.view.scroll = (a.view.scroll + delta * 48.0).max(0.0);
                let max = (a.scene.conversation - a.scene.conversation_view).max(0.0);
                a.view.scroll = a.view.scroll.min(max);
                a.frame();
            });
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let handled = with_app(|a| {
                let used = a.view.focused && a.key(wp.0 as u16);
                if used {
                    a.frame();
                }
                used
            });
            if handled == Some(true) { LRESULT(0) } else { default() }
        }
        WM_CHAR => {
            with_app(|a| {
                a.char(wp.0 as u16);
                a.frame();
            });
            LRESULT(0)
        }
        WM_IME_STARTCOMPOSITION => {
            with_app(|a| a.place_ime());
            default()
        }
        WM_SETFOCUS | WM_KILLFOCUS => {
            with_app(|a| {
                if msg == WM_KILLFOCUS && a.view.focused {
                    a.focus_field(false);
                }
                a.frame();
            });
            LRESULT(0)
        }
        // The pill can carry a waiting question while the window is not in
        // front: it comes and goes with the front.
        WM_ACTIVATE | WM_SIZE => {
            with_app(|a| {
                if msg == WM_ACTIVATE && (wp.0 & 0xFFFF) as u32 == WA_INACTIVE {
                    a.front_lost = Some(a.now());
                }
                a.frame();
            });
            default()
        }
        WM_CLOSE => {
            with_app(|a| a.hide());
            LRESULT(0)
        }
        WM_DPICHANGED => {
            with_app(|a| {
                a.scale = ((wp.0 & 0xFFFF) as f32 / 96.0).max(1.0);
                // SAFETY: Windows' suggested rectangle for the new DPI.
                unsafe {
                    let r = &*(lp.0 as *const RECT);
                    let _ = SetWindowPos(
                        hwnd,
                        None,
                        r.left,
                        r.top,
                        r.right - r.left,
                        r.bottom - r.top,
                        SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                }
                a.frame();
            });
            LRESULT(0)
        }
        WM_SETTINGCHANGE => {
            with_app(|a| {
                let dark = system_dark();
                if dark != a.dark {
                    a.dark = dark;
                    a.backdrop = style_window(hwnd, dark);
                    a.repaint = true;
                    a.pill_repaint = true;
                    a.frame();
                }
            });
            default()
        }
        WM_APP_TRAY => {
            let event = (lp.0 & 0xFFFF) as u32;
            with_app(|a| match event {
                e if ui::tray_toggles(e) => {
                    let lost = a.front_lost.map(|t| a.now() - t);
                    if ui::tray_hides(a.window_shown(), a.window_front(), lost) {
                        a.hide();
                    } else {
                        a.show();
                    }
                }
                WM_CONTEXTMENU => a.tray_menu(),
                _ => {}
            });
            LRESULT(0)
        }
        WM_DESTROY => {
            // SAFETY: ends the message loop.
            unsafe { PostQuitMessage(0) };
            LRESULT(0)
        }
        m if m != 0 && m == TASKBAR_CREATED.with(|t| t.get()) => {
            // Explorer restarted: the tray icon comes back.
            with_app(|a| a.tray(true));
            LRESULT(0)
        }
        _ => default(),
    }
}

extern "system" fn pill_proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    if from_agent(msg) {
        return LRESULT(0);
    }
    let r = pill_message(hwnd, msg, wp, lp);
    run_menus();
    r
}

fn pill_message(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    // SAFETY: the default procedure for everything not handled.
    let default = || unsafe { DefWindowProcW(hwnd, msg, wp, lp) };
    match msg {
        WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATE as isize),
        WM_NCHITTEST => LRESULT(HTCLIENT as isize),
        WM_MOUSEMOVE | WM_LBUTTONDOWN | WM_LBUTTONUP | WM_MOUSELEAVE => {
            with_app(|a| {
                // SAFETY: the pill's own DPI.
                let scale = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32 / 96.0;
                let (x, y) = (lo(lp) as f32 / scale, hi(lp) as f32 / scale);
                let hit = if msg == WM_MOUSELEAVE {
                    None
                } else {
                    a.pill_scene.hit(x, y).cloned()
                };
                if msg == WM_MOUSEMOVE && !a.pill_view.hover.is_some() {
                    let mut t = TRACKMOUSEEVENT {
                        cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                        dwFlags: TME_LEAVE,
                        hwndTrack: hwnd,
                        dwHoverTime: 0,
                    };
                    // SAFETY: tracking our own window.
                    unsafe {
                        let _ = TrackMouseEvent(&mut t);
                    }
                }
                match msg {
                    WM_LBUTTONDOWN => a.pill_view.pressed = hit.clone(),
                    WM_LBUTTONUP => {
                        if let Some(h) = hit.clone().filter(|h| a.pill_view.pressed.as_ref() == Some(h)) {
                            a.activate(h);
                        }
                        a.pill_view.pressed = None;
                    }
                    _ => {}
                }
                a.set_cursor(hit.as_ref().filter(|_| msg != WM_MOUSELEAVE));
                if a.pill_view.hover != hit {
                    a.pill_view.hover = hit;
                    a.frame();
                }
            });
            LRESULT(0)
        }
        _ => default(),
    }
}

/// The real session for `s`: the brain started if none listens, the real
/// backends (capture and UI Automation on their own thread), the low-level
/// hooks for Esc twice, Live and voice declared, confirmations held for the
/// user.
fn real_connect(exe: PathBuf) -> crate::app::worker::Connect<WsTransport> {
    use freefall_client_core::eyes::Eyes;
    /// How long a new session waits for its capture thread to build the backends.
    const EYES_START: Duration = Duration::from_secs(5);
    let mut started: Option<brain::StartedBrain> = None;
    Box::new(move |s: &Settings| {
        if started.as_mut().is_some_and(|b| b.exited().is_some()) {
            started = None;
        }
        if started.is_none()
            && let Some(b) = brain::ensure(&s.brain, &exe, brain::START_WAIT)?
        {
            started = Some(b);
        }
        let target = s
            .private
            .as_deref()
            .map(crate::win::find_target)
            .transpose()
            .map_err(Problem::App)?;
        // Capture and UI Automation run on a thread of their own, so an app
        // that hangs never holds up the microphone, the voice or Stop.
        let eyes = Eyes::spawn(crate::win::sight(target, s.mode == Mode::Background), EYES_START)?;
        let mut cfg = ClientConfig::new(CLIENT_NAME);
        cfg.mode = s.mode;
        cfg.drive_consent = s.mode == Mode::Drive && s.drive_consent;
        cfg.live = true;
        cfg.confirm = ConfirmPolicy::Ask;
        if let (Some(name), Some(t)) = (&s.private, target) {
            cfg.scope = runner::private_scope_in(name, cfg.platform.as_deref(), eyes.displays(), eyes.windows(), t)
                .map_err(Problem::App)?;
        }
        let transport = WsTransport::connect(&s.brain, Duration::from_secs(5)).map_err(crate::explain)?;
        let input = Box::new(crate::win::input::WinInput::default());
        let mut c = Client::with_eyes(cfg, transport, input, Box::new(crate::win::probe::WinProbe), eyes);
        let monitor = crate::win::monitor::Monitor::start()?;
        c.set_user_monitor(Box::new(move || monitor.drain()));
        let created = c.start(Duration::from_secs(5))?;
        Ok((c, created.brain))
    })
}

/// `--shot DIR`: the window and the pill, light and dark, idle and live, as
/// PNGs at 2x, for reviewing the design without a brain.
fn shots(dir: &str) -> Result<(), String> {
    let gfx = Gfx::new()?;
    std::fs::create_dir_all(dir).map_err(|e| format!("{dir}: {e}"))?;
    for dark in [false, true] {
        let p = Palette::new(dark);
        for live in [false, true] {
            let m = scene::demo(live);
            let s = scene::window(&m, &View::default(), &p, &gfx, false);
            let surface = Surface::new((size::WIDTH * 2.0) as i32, (size::HEIGHT * 2.0) as i32)?;
            gfx.draw(&surface, 2.0, &s.ops, Some(p.window))?;
            let name = format!(
                "{dir}\\window-{}-{}.png",
                if dark { "dark" } else { "light" },
                if live { "live" } else { "idle" }
            );
            gfx.save_png(&surface, &name)?;
        }
        // With the demo's confirmation the pill asks it (by voice, or from
        // the tray in Drive with a backend that takes no spoken answer);
        // without, it shows Live.
        for (ask, suffix) in [(true, ""), (true, "-tray"), (false, "-live")] {
            let mut m = scene::demo(true);
            if !ask {
                m.confirms.clear();
            }
            if suffix == "-tray" {
                m.voice_answers = false;
                m.settings.mode = Mode::Drive;
            }
            let s = scene::pill(&m, &View::default(), &p, &gfx);
            let tall = scene::pill_height(&m, &gfx);
            let surface = Surface::new((size::PILL_WIDTH * 2.0) as i32, (tall * 2.0) as i32)?;
            gfx.draw(&surface, 2.0, &s.ops, Some(if dark { p.ink3 } else { p.window }))?;
            gfx.save_png(
                &surface,
                &format!("{dir}\\pill-{}{suffix}.png", if dark { "dark" } else { "light" }),
            )?;
        }
    }
    Ok(())
}

/// The app's entry point.
pub fn run() -> i32 {
    // SAFETY: process-wide settings before any window; an STA for the UI
    // thread (the IME and the shell expect one).
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let [flag, path] = args.as_slice()
        && flag == "--mic-test"
    {
        return mic_test(path);
    }
    if let [flag, dir] = args.as_slice()
        && flag == "--shot"
    {
        return match shots(dir) {
            Ok(()) => 0,
            Err(e) => {
                eprintln!("{e}");
                1
            }
        };
    }
    match start() {
        Ok(()) => 0,
        Err(e) => {
            // No console: say it in a message box.
            let text = HSTRING::from(format!("Freefall could not start: {e}"));
            // SAFETY: a modal message box with our own strings.
            unsafe {
                windows::Win32::UI::WindowsAndMessaging::MessageBoxW(
                    None,
                    &text,
                    w!("Freefall"),
                    windows::Win32::UI::WindowsAndMessaging::MB_ICONERROR,
                );
            }
            1
        }
    }
}

fn start() -> Result<(), String> {
    // One app per user session: a second start shows the first.
    // SAFETY: a named mutex held for the life of the process.
    unsafe {
        // Never closed: Windows releases it when the process ends.
        CreateMutexW(None, true, w!("Local\\FreefallWindowsApp")).map_err(err("mutex"))?;
        if GetLastError() == ERROR_ALREADY_EXISTS {
            if let Ok(h) = FindWindowW(CLASS, None) {
                let _ = ShowWindow(h, SW_RESTORE);
                let _ = SetForegroundWindow(h);
            }
            return Ok(());
        }
    }
    let gfx = Gfx::new()?;
    let icon = drop_icon(&gfx, 32).unwrap_or_default();
    // SAFETY: window classes and windows of this process; the procedures
    // above only touch the app through `with_app`.
    let (hwnd, pill) = unsafe {
        let instance: HINSTANCE = GetModuleHandleW(None).map_err(err("module"))?.into();
        let cursor = LoadCursorW(None, IDC_ARROW).map_err(err("cursor"))?;
        let class = WNDCLASSEXW {
            cbSize: size_of::<WNDCLASSEXW>() as u32,
            style: CS_HREDRAW | CS_VREDRAW | windows::Win32::UI::WindowsAndMessaging::CS_DBLCLKS,
            lpfnWndProc: Some(window_proc),
            hInstance: instance,
            hIcon: icon,
            hIconSm: icon,
            hCursor: cursor,
            lpszClassName: CLASS,
            ..Default::default()
        };
        if RegisterClassExW(&class) == 0 {
            return Err("window class".into());
        }
        let pill_class = WNDCLASSEXW {
            cbSize: size_of::<WNDCLASSEXW>() as u32,
            lpfnWndProc: Some(pill_proc),
            hInstance: instance,
            hCursor: cursor,
            lpszClassName: PILL_CLASS,
            ..Default::default()
        };
        RegisterClassExW(&pill_class);
        TASKBAR_CREATED.with(|t| t.set(RegisterWindowMessageW(w!("TaskbarCreated"))));
        let hwnd = CreateWindowExW(
            WS_EX_APPWINDOW,
            CLASS,
            w!("Freefall"),
            // No caption: with the frame extended for Mica, DWM would draw
            // its own title and buttons over ours. The thick frame keeps
            // the shadow and snap; WM_NCHITTEST never offers a sizing edge.
            WS_POPUP | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX,
            0,
            0,
            size::WIDTH as i32,
            size::HEIGHT as i32,
            None,
            None,
            Some(instance),
            None,
        )
        .map_err(err("window"))?;
        let pill = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            PILL_CLASS,
            w!("Freefall Live"),
            WS_POPUP,
            0,
            0,
            size::PILL_WIDTH as i32,
            size::PILL_HEIGHT as i32,
            None,
            None,
            Some(instance),
            None,
        )
        .map_err(err("pill"))?;
        // Never in a screen frame, so the brain never sees the conversation.
        let _ = SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE);
        let _ = SetWindowDisplayAffinity(pill, WDA_EXCLUDEFROMCAPTURE);
        (hwnd, pill)
    };

    let dark = system_dark();
    let backdrop = style_window(hwnd, dark);
    // SAFETY: our own window.
    let scale = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32 / 96.0;
    // Bottom right, above the taskbar, like the other flyouts.
    let work = work_area(hwnd);
    let (w, h) = ((size::WIDTH * scale) as i32, (size::HEIGHT * scale) as i32);
    let margin = (12.0 * scale) as i32;
    // SAFETY: our own window.
    unsafe {
        let _ = SetWindowPos(
            hwnd,
            None,
            (work.right - w - margin).max(work.left),
            (work.bottom - h - margin).max(work.top),
            w,
            h,
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        );
    }

    let path = settings_path();
    let settings = load_settings(&path);
    let (tx, cmd_rx) = channel::<Command>();
    let (up_tx, rx) = channel::<Update>();
    let (devices_tx, devices) = channel::<(u64, Vec<Endpoint>)>();
    let levels = Arc::new(Levels::default());
    let worker = {
        let (settings, mic_tx, levels) = (settings.clone(), tx.clone(), levels.clone());
        let raw = hwnd.0 as isize;
        let exe = std::env::current_exe().unwrap_or_default();
        std::thread::Builder::new()
            .name("freefall-session".into())
            .spawn(move || {
                if let Err(e) = crate::win::init() {
                    let _ = up_tx.send(Update::Unreachable(e));
                    return;
                }
                let out_tx = up_tx.clone();
                let out = Box::new(move |u: Update| {
                    log(&crate::app::model::describe(&u));
                    let _ = out_tx.send(u);
                    // SAFETY: wakes the UI thread; the window outlives the worker.
                    unsafe {
                        let _ = PostMessageW(Some(HWND(raw as *mut _)), WM_APP_UPDATE, WPARAM(0), LPARAM(0));
                    }
                });
                Worker::new(
                    settings,
                    real_connect(exe),
                    Box::new(WinSpeaker::new(levels.clone())),
                    Box::new(WinMic::new(mic_tx, levels)),
                    out,
                )
                .with_state(Box::new(front_state))
                .run(cmd_rx);
            })
            .map_err(|e| format!("session thread: {e}"))?
    };

    let app = App {
        hwnd,
        pill,
        gfx,
        surface: None,
        pill_surface: None,
        scale,
        model: Model::new(settings),
        view: View::default(),
        pill_view: View::default(),
        scene: Scene::default(),
        pill_scene: Scene::default(),
        backdrop,
        dark,
        tx,
        rx,
        levels,
        started: Instant::now(),
        settings_path: path,
        dragging_field: false,
        tracking: false,
        animating: false,
        wake_at: None,
        repaint: true,
        pill_repaint: true,
        pill_at: POINT::default(),
        levels_at: 0.0,
        icon,
        high_surrogate: None,
        worker: Some(worker),
        release: Vec::new(),
        menu: None,
        listing: Listing::default(),
        epoch: 0,
        devices_tx,
        devices,
        front_lost: None,
    };
    APP.with(|a| *a.borrow_mut() = Some(app));
    with_app(|a| {
        a.tray(true);
        a.show();
    });

    let mut msg = MSG::default();
    // SAFETY: the standard message loop on the UI thread.
    unsafe {
        while crate::hooks::pumped(GetMessageW(&mut msg, None, 0, 0).0) == crate::hooks::Pumped::Message {
            // Drive's own input never reaches our windows, nor turns into
            // the characters TranslateMessage would make of it.
            if from_agent(msg.message) {
                continue;
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    APP.with(|a| a.borrow_mut().take());
    Ok(())
}
