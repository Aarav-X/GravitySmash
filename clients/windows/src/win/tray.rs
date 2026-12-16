//! The tray app's Win32 side: a notification-area icon, the talk shortcut
//! (RegisterHotKey), and the Ask window (request, mode, optional Private
//! app, log, Stop). Each request runs one session on a worker thread with
//! the real backends; lines come back through a channel and a posted
//! message. The decisions are in [`crate::tray`], tested on any OS.
//!
//! The Ask window is excluded from capture (WDA_EXCLUDEFROMCAPTURE), so the
//! brain never sees Freefall's own window in a frame.

use std::cell::{Cell, RefCell};
use std::net::{SocketAddr, TcpStream};
use std::os::windows::process::CommandExt;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, TryRecvError, channel};
use std::time::{Duration, Instant};

use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::MicRead;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{COLOR_BTNFACE, DEFAULT_GUI_FONT, GetStockObject, GetSysColorBrush};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{AdjustWindowRectExForDpi, GetDpiForWindow};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    EnableWindow, GetAsyncKeyState, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RegisterHotKey, SetFocus, UnregisterHotKey,
    VK_CONTROL, VK_SPACE,
};
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW, Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{PCWSTR, w};

use super::mic::Mic;
use crate::tray::{self, Chunker, HOTKEY_LABEL, Log, MODES, TAP_MS};

const WM_TRAY: u32 = WM_APP + 1;
const WM_WORKER: u32 = WM_APP + 2;
const HOTKEY_ID: i32 = 1;

const ID_GO: i32 = 1; // IDOK: Enter in the window presses Go
const ID_CANCEL: i32 = 2; // IDCANCEL: Esc in the window hides it
const ID_REQUEST: i32 = 101;
const ID_PRIVATE: i32 = 102;
const ID_LOG: i32 = 103;
const ID_STOP: i32 = 104;
const ID_MODE: i32 = 110; // + index into MODES

const MENU_ASK: usize = 1;
const MENU_QUIT: usize = 2;

const BST_CHECKED: usize = 1;
// Edit control messages (CommCtrl.h; not worth the Controls feature).
const EM_SETSEL: u32 = 0x00B1;
const EM_SCROLLCARET: u32 = 0x00B7;
/// Posted by a second launch: open the Ask window of the tray already running.
const WM_SHOW_ASK: u32 = WM_APP + 3;

/// What the worker thread reports.
enum Worker {
    Line(String),
    /// The talk shortcut was only tapped: open the Ask window instead.
    Tapped,
    Finished(Result<(), String>),
}

/// What the recording thread tells the voice worker.
enum MicMsg {
    /// Held past the tap threshold: a voice request follows.
    Held,
    Tapped,
    /// A line for the log (seconds recorded against seconds held).
    Note(String),
    Read(MicRead),
}

#[derive(Clone, Copy)]
struct Ui {
    window: HWND,
    request: HWND,
    private: HWND,
    log: HWND,
    go: HWND,
    stop: HWND,
    modes: [HWND; 3],
}

thread_local! {
    static UI: Cell<Option<Ui>> = const { Cell::new(None) };
    static LOG: RefCell<Log> = RefCell::new(Log::default());
    static RX: RefCell<Option<Receiver<Worker>>> = const { RefCell::new(None) };
    static STOP: RefCell<Option<Arc<AtomicBool>>> = const { RefCell::new(None) };
    static TASKBAR_CREATED: Cell<u32> = const { Cell::new(0) };
    static QUITTING: Cell<bool> = const { Cell::new(false) };
}

/// The tray app's entry point; returns the process exit code.
pub fn run() -> i32 {
    match run_inner() {
        Ok(()) => 0,
        Err(e) => {
            let text = wide(&format!("Freefall could not start: {e}"));
            // SAFETY: a modal message box with valid, NUL-terminated strings.
            unsafe { MessageBoxW(None, PCWSTR(text.as_ptr()), w!("Freefall"), MB_ICONERROR | MB_OK) };
            1
        }
    }
}

fn run_inner() -> Result<(), String> {
    super::init()?;
    // One tray per user session: a second launch opens the first one's window.
    // SAFETY: looks up a top-level window by its class and posts it a message.
    unsafe {
        if let Ok(running) = FindWindowW(w!("FreefallTray"), None) {
            let _ = PostMessageW(Some(running), WM_SHOW_ASK, WPARAM(0), LPARAM(0));
            return Ok(());
        }
    }
    // SAFETY: plain Win32 window setup on this (the UI) thread; every string
    // is a static wide literal or a NUL-terminated Vec that outlives the call.
    unsafe {
        let instance = GetModuleHandleW(None).map_err(|e| e.to_string())?;
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            hIcon: LoadIconW(None, IDI_APPLICATION).unwrap_or_default(),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            hbrBackground: GetSysColorBrush(COLOR_BTNFACE),
            lpszClassName: w!("FreefallTray"),
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return Err("RegisterClassW failed".into());
        }
        let window = CreateWindowExW(
            WINDOW_EX_STYLE::default(),
            w!("FreefallTray"),
            w!("Freefall"),
            WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            100,
            100,
            None,
            None,
            Some(instance.into()),
            None,
        )
        .map_err(|e| format!("CreateWindowExW: {e}"))?;
        // Freefall's own window never goes to the brain in a frame.
        let _ = SetWindowDisplayAffinity(window, WDA_EXCLUDEFROMCAPTURE);
        build_controls(window, instance.into())?;

        TASKBAR_CREATED.set(RegisterWindowMessageW(w!("TaskbarCreated")));
        add_icon(window)?;
        let hotkey = RegisterHotKey(
            Some(window),
            HOTKEY_ID,
            MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
            VK_SPACE.0 as u32,
        );
        log_line(&if hotkey.is_ok() {
            format!(
                "Hold {HOTKEY_LABEL} anywhere and speak; let go when you are done. Tap it, or click the tray icon, to type."
            )
        } else {
            format!("{HOTKEY_LABEL} is taken by another app. Click the Freefall tray icon to ask.")
        });
        log_line("Esc twice stops a running task in every mode.");
        show(window);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            // Tab between controls, Enter for Go, Esc to hide.
            if IsDialogMessageW(window, &msg).as_bool() {
                continue;
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        let _ = UnregisterHotKey(Some(window), HOTKEY_ID);
        remove_icon(window);
    }
    Ok(())
}

/// Lay out the Ask window's controls at the window's DPI, then size it.
unsafe fn build_controls(window: HWND, instance: windows::Win32::Foundation::HINSTANCE) -> Result<(), String> {
    // SAFETY (whole fn): child windows of a window this thread owns.
    unsafe {
        let dpi = GetDpiForWindow(window).max(96) as i32;
        let s = |v: i32| v * dpi / 96;
        let font = GetStockObject(DEFAULT_GUI_FONT);
        let child = |class: PCWSTR, text: &str, style: u32, id: i32, x: i32, y: i32, cx: i32, cy: i32| {
            let text = wide(text);
            let h = CreateWindowExW(
                if class == w!("EDIT") {
                    WS_EX_CLIENTEDGE
                } else {
                    WINDOW_EX_STYLE::default()
                },
                class,
                PCWSTR(text.as_ptr()),
                WS_CHILD | WS_VISIBLE | WINDOW_STYLE(style),
                s(x),
                s(y),
                s(cx),
                s(cy),
                Some(window),
                Some(HMENU(id as usize as *mut _)),
                Some(instance),
                None,
            )
            .map_err(|e| format!("CreateWindowExW: {e}"))?;
            SendMessageW(h, WM_SETFONT, Some(WPARAM(font.0 as usize)), Some(LPARAM(1)));
            Ok::<HWND, String>(h)
        };
        let tab = WS_TABSTOP.0;
        let label = format!("Hold {HOTKEY_LABEL} and speak, or type here (a tap opens this window)");
        child(w!("STATIC"), &label, 0, -1, 12, 10, 520, 18)?;
        let request = child(w!("EDIT"), "", tab | ES_AUTOHSCROLL as u32, ID_REQUEST, 12, 30, 430, 24)?;
        let go = child(
            w!("BUTTON"),
            "Go",
            tab | BS_DEFPUSHBUTTON as u32,
            ID_GO,
            452,
            30,
            80,
            24,
        )?;
        let mut modes = [HWND::default(); 3];
        for (i, (_, name)) in MODES.iter().enumerate() {
            let group = if i == 0 { WS_GROUP.0 | tab } else { 0 };
            modes[i] = child(
                w!("BUTTON"),
                name,
                group | BS_AUTORADIOBUTTON as u32,
                ID_MODE + i as i32,
                12,
                64 + 22 * i as i32,
                520,
                20,
            )?;
        }
        SendMessageW(modes[0], BM_SETCHECK, Some(WPARAM(BST_CHECKED)), None);
        child(
            w!("STATIC"),
            "Private mode, optional: share only this app (e.g. notepad)",
            0,
            -1,
            12,
            136,
            330,
            18,
        )?;
        let private = child(
            w!("EDIT"),
            "",
            tab | WS_GROUP.0 | ES_AUTOHSCROLL as u32,
            ID_PRIVATE,
            342,
            132,
            190,
            24,
        )?;
        let log = child(
            w!("EDIT"),
            "",
            (ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL) as u32 | WS_VSCROLL.0,
            ID_LOG,
            12,
            166,
            520,
            220,
        )?;
        let stop = child(w!("BUTTON"), "Stop (Esc twice)", tab, ID_STOP, 412, 394, 120, 26)?;
        let _ = EnableWindow(stop, false);

        // The outer size for a 544 x 430 client area at this DPI.
        let mut rect = windows::Win32::Foundation::RECT {
            left: 0,
            top: 0,
            right: s(544),
            bottom: s(430),
        };
        let _ = AdjustWindowRectExForDpi(
            &mut rect,
            WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
            false,
            WINDOW_EX_STYLE::default(),
            dpi as u32,
        );
        let _ = SetWindowPos(
            window,
            None,
            0,
            0,
            rect.right - rect.left,
            rect.bottom - rect.top,
            SWP_NOMOVE | SWP_NOZORDER,
        );
        UI.set(Some(Ui {
            window,
            request,
            private,
            log,
            go,
            stop,
            modes,
        }));
    }
    Ok(())
}

fn icon_data(window: HWND) -> NOTIFYICONDATAW {
    let mut data = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: window,
        uID: 1,
        uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP,
        uCallbackMessage: WM_TRAY,
        // SAFETY: a stock system icon.
        hIcon: unsafe { LoadIconW(None, IDI_APPLICATION) }.unwrap_or_default(),
        ..Default::default()
    };
    let tip = wide(&format!("Freefall ({HOTKEY_LABEL} to ask)"));
    let n = tip.len().min(data.szTip.len()) - 1;
    data.szTip[..n].copy_from_slice(&tip[..n]);
    data
}

fn add_icon(window: HWND) -> Result<(), String> {
    // SAFETY: the struct is fully initialized and sized.
    if unsafe { Shell_NotifyIconW(NIM_ADD, &icon_data(window)) }.as_bool() {
        Ok(())
    } else {
        Err("could not add the tray icon".into())
    }
}

fn remove_icon(window: HWND) {
    // SAFETY: removes the icon this window added.
    unsafe {
        let _ = Shell_NotifyIconW(NIM_DELETE, &icon_data(window));
    }
}

fn show(window: HWND) {
    // SAFETY: windows this thread owns.
    unsafe {
        let _ = ShowWindow(window, SW_SHOWNORMAL);
        let _ = SetForegroundWindow(window);
        if let Some(ui) = UI.get() {
            let _ = SetFocus(Some(ui.request));
            SendMessageW(ui.request, EM_SETSEL, Some(WPARAM(0)), Some(LPARAM(-1)));
        }
    }
}

fn tray_menu(window: HWND) {
    // SAFETY: a popup menu created, tracked and destroyed on this thread.
    unsafe {
        let Ok(menu) = CreatePopupMenu() else { return };
        let ask = wide(&format!("Ask Freefall…\t{HOTKEY_LABEL}"));
        let _ = AppendMenuW(menu, MF_STRING, MENU_ASK, PCWSTR(ask.as_ptr()));
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, None);
        let _ = AppendMenuW(menu, MF_STRING, MENU_QUIT, w!("Quit Freefall"));
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        // Without this the menu does not close when the user clicks elsewhere.
        let _ = SetForegroundWindow(window);
        let chosen = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, Some(0), window, None);
        let _ = DestroyMenu(menu);
        match chosen.0 as usize {
            MENU_ASK => show(window),
            MENU_QUIT => quit(window),
            _ => {}
        }
    }
}

fn log_line(line: &str) {
    let text = LOG.with(|l| {
        let mut l = l.borrow_mut();
        l.push(line);
        l.text()
    });
    // Outside the borrow: setting the text sends notifications to wndproc.
    if let Some(ui) = UI.get() {
        let text = wide(&text);
        // SAFETY: the log edit control this thread owns; text is NUL-terminated.
        unsafe {
            let _ = SetWindowTextW(ui.log, PCWSTR(text.as_ptr()));
            let end = text.len();
            SendMessageW(ui.log, EM_SETSEL, Some(WPARAM(end)), Some(LPARAM(end as isize)));
            SendMessageW(ui.log, EM_SCROLLCARET, None, None);
        }
    }
}

fn text_of(h: HWND) -> String {
    // SAFETY: reads a control this thread owns into a buffer of the right size.
    unsafe {
        let n = GetWindowTextLengthW(h).max(0) as usize;
        let mut buf = vec![0u16; n + 1];
        let got = GetWindowTextW(h, &mut buf).max(0) as usize;
        String::from_utf16_lossy(&buf[..got])
    }
}

fn selected_mode(ui: &Ui) -> Mode {
    for (i, h) in ui.modes.iter().enumerate() {
        // SAFETY: a radio button this thread owns.
        if unsafe { SendMessageW(*h, BM_GETCHECK, None, None) }.0 as usize == BST_CHECKED {
            return MODES[i].0;
        }
    }
    Mode::DryRun
}

fn set_running(ui: &Ui, running: bool) {
    // SAFETY: controls this thread owns.
    unsafe {
        let _ = EnableWindow(ui.go, !running);
        let _ = EnableWindow(ui.stop, running);
    }
}

fn stop_task() {
    STOP.with(|s| {
        if let Some(flag) = s.borrow().as_ref() {
            flag.store(true, Ordering::SeqCst);
        }
    });
}

/// Quit now, or once a running task has stopped and let go of its input.
fn quit(window: HWND) {
    if RX.with(|rx| rx.borrow().is_some()) {
        QUITTING.set(true);
        stop_task();
        log_line("Quitting once the task has stopped…");
        return;
    }
    // SAFETY: the window this thread owns; its WM_DESTROY ends the loop.
    unsafe {
        let _ = DestroyWindow(window);
    }
}

fn go() {
    let Some(ui) = UI.get() else { return };
    if RX.with(|rx| rx.borrow().is_some()) {
        log_line("A task is running. Stop it first (Esc twice or the Stop button).");
        return;
    }
    let private = text_of(ui.private);
    let args = match tray::request_args(&text_of(ui.request), selected_mode(&ui), Some(&private)) {
        Ok(a) => a,
        Err(e) => {
            log_line(&e);
            return;
        }
    };
    log_line("");
    log_line(&format!("> {}", args.text.as_deref().unwrap_or_default()));
    log_line(&crate::disclosure_for(&args, "press Stop in this window"));
    let (tx, rx) = channel();
    let stop = Arc::new(AtomicBool::new(false));
    RX.with(|r| *r.borrow_mut() = Some(rx));
    STOP.with(|s| *s.borrow_mut() = Some(stop.clone()));
    set_running(&ui, true);
    let window = ui.window.0 as isize;
    std::thread::spawn(move || {
        let post = |tx: &Sender<Worker>, m: Worker| {
            let _ = tx.send(m);
            // SAFETY: posting to a window handle; a stale one just fails.
            unsafe {
                let _ = PostMessageW(Some(HWND(window as *mut _)), WM_WORKER, WPARAM(0), LPARAM(0));
            }
        };
        // A panic still ends the task in the window (Go comes back, Quit
        // is not left waiting); the session's Drop has let go of input.
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            ensure_brain(&stop, |line| post(&tx, Worker::Line(line.into())))?;
            if stop.load(Ordering::SeqCst) {
                return Err(STOPPED_EARLY.to_string());
            }
            super::run(&args, stop.clone(), |line| post(&tx, Worker::Line(line)))
        }))
        .unwrap_or_else(|_| Err("the task crashed; nothing more runs for it".into()));
        post(&tx, Worker::Finished(result));
    });
}

const STOPPED_EARLY: &str = "stopped before the session started";

/// The brain answers on loopback, or the MSI's freefall-brain.cmd is started
/// in its own minimized window and given a minute, as freefall.cmd does.
fn ensure_brain(stop: &AtomicBool, say: impl Fn(&str)) -> Result<(), String> {
    let addr = SocketAddr::from(([127, 0, 0, 1], 8765));
    let answers = || TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok();
    if answers() {
        return Ok(());
    }
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let Some(launcher) = tray::brain_launchers(&exe).into_iter().find(|p| p.is_file()) else {
        // Let the session report it, with the usual advice.
        return Ok(());
    };
    say("Starting the Freefall brain in its own window…");
    // cmd's own quoting, not the C runtime's: see tray::brain_start_args.
    std::process::Command::new("cmd.exe")
        .raw_arg(tray::brain_start_args(&launcher)?)
        .spawn()
        .map_err(|e| format!("could not start {}: {e}", launcher.display()))?;
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(60) {
        if stop.load(Ordering::SeqCst) {
            return Err(STOPPED_EARLY.into());
        }
        std::thread::sleep(Duration::from_millis(500));
        if answers() {
            return Ok(());
        }
    }
    Err("the brain did not answer within a minute; open the \"Freefall brain\" window on the taskbar to see why".into())
}

/// The task is over: Go comes back, Stop goes away, the window stops
/// floating over other apps.
fn end_task() {
    RX.with(|r| *r.borrow_mut() = None);
    STOP.with(|s| *s.borrow_mut() = None);
    if let Some(ui) = UI.get() {
        set_running(&ui, false);
        // SAFETY: a window this thread owns; no activation, no move.
        unsafe {
            let _ = SetWindowPos(
                ui.window,
                Some(HWND_NOTOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            );
        }
    }
}

/// The talk shortcut went down: record while it is held, then run the
/// request by voice. A tap opens the Ask window instead. The window shows
/// without taking focus from the app the user is talking about.
fn talk() {
    let Some(ui) = UI.get() else { return };
    show_passive(ui.window);
    if RX.with(|rx| rx.borrow().is_some()) {
        log_line("A task is running. Stop it first (Esc twice or the Stop button).");
        return;
    }
    let args = match tray::voice_args(selected_mode(&ui), Some(&text_of(ui.private))) {
        Ok(a) => a,
        Err(e) => {
            log_line(&e);
            return;
        }
    };
    let (tx, rx) = channel();
    let stop = Arc::new(AtomicBool::new(false));
    RX.with(|r| *r.borrow_mut() = Some(rx));
    STOP.with(|s| *s.borrow_mut() = Some(stop.clone()));
    set_running(&ui, true);
    let window = ui.window.0 as isize;
    std::thread::spawn(move || {
        let post = |tx: &Sender<Worker>, m: Worker| {
            let _ = tx.send(m);
            // SAFETY: posting to a window handle; a stale one just fails.
            unsafe {
                let _ = PostMessageW(Some(HWND(window as *mut _)), WM_WORKER, WPARAM(0), LPARAM(0));
            }
        };
        let (mic_tx, mic_rx) = channel();
        std::thread::spawn(move || record(mic_tx));
        match mic_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(MicMsg::Held) => {}
            Ok(MicMsg::Tapped) => return post(&tx, Worker::Tapped),
            // No microphone: the shortcut still opens the window for typing.
            Ok(MicMsg::Read(MicRead::Failed(e))) => {
                post(&tx, Worker::Line(format!("Voice is off: {e}")));
                return post(&tx, Worker::Tapped);
            }
            _ => return post(&tx, Worker::Finished(Err("the microphone did not start".into()))),
        }
        post(&tx, Worker::Line(String::new()));
        post(
            &tx,
            Worker::Line(format!("Listening… let go of {HOTKEY_LABEL} when you are done.")),
        );
        post(
            &tx,
            Worker::Line(crate::disclosure_for(&args, "press Stop in this window")),
        );
        post(&tx, Worker::Line(tray::VOICE_DISCLOSURE.into()));
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            ensure_brain(&stop, |line| post(&tx, Worker::Line(line.into())))?;
            if stop.load(Ordering::SeqCst) {
                return Err(STOPPED_EARLY.to_string());
            }
            let mic = || match mic_rx.try_recv() {
                Ok(MicMsg::Read(r)) => r,
                Ok(MicMsg::Note(line)) => {
                    post(&tx, Worker::Line(line));
                    MicRead::Waiting
                }
                Ok(_) | Err(TryRecvError::Empty) => MicRead::Waiting,
                Err(TryRecvError::Disconnected) => MicRead::Failed("the recording stopped".into()),
            };
            super::run_voice(&args, stop.clone(), mic, |line| post(&tx, Worker::Line(line)))
        }))
        .unwrap_or_else(|_| Err("the task crashed; nothing more runs for it".into()));
        post(&tx, Worker::Finished(result));
    });
}

/// Ctrl and Space are both still down (the talk shortcut is held).
fn talk_keys_down() -> bool {
    // SAFETY: reads the global key state; no side effects.
    unsafe { GetAsyncKeyState(VK_SPACE.0 as i32) < 0 && GetAsyncKeyState(VK_CONTROL.0 as i32) < 0 }
}

/// The recording thread: open the microphone at once, decide tap or hold at
/// [`TAP_MS`], then hand over 40 ms chunks until the keys are let go. Stops
/// when the voice worker is gone (its session ended).
fn record(tx: Sender<MicMsg>) {
    let fail = |tx: &Sender<MicMsg>, e: String| {
        let _ = tx.send(MicMsg::Read(MicRead::Failed(e)));
    };
    if let Err(e) = super::init() {
        return fail(&tx, e);
    }
    let mut mic = match Mic::open() {
        Ok(m) => m,
        Err(e) => return fail(&tx, e),
    };
    let start = Instant::now();
    let tap = Duration::from_millis(TAP_MS);
    let mut chunker = Chunker::default();
    let mut early = Vec::new();
    let mut held = false;
    let mut bytes = 0usize;
    loop {
        let pcm = match mic.read() {
            Ok(p) => p,
            Err(e) => return fail(&tx, e),
        };
        bytes += pcm.len();
        let chunks = chunker.push(&pcm);
        let down = talk_keys_down();
        if held {
            for c in chunks {
                if tx.send(MicMsg::Read(MicRead::Chunk(c))).is_err() {
                    return;
                }
            }
        } else {
            early.extend(chunks);
            if !down && start.elapsed() < tap {
                let _ = tx.send(MicMsg::Tapped);
                return;
            }
            if start.elapsed() >= tap {
                held = true;
                let _ = tx.send(MicMsg::Held);
                for c in early.drain(..) {
                    let _ = tx.send(MicMsg::Read(MicRead::Chunk(c)));
                }
            }
        }
        if held && !down {
            // Both measured here, at release: they match when Windows really
            // delivers 24 kHz.
            let _ = tx.send(MicMsg::Note(tray::recorded_line(bytes, start.elapsed())));
            if let Some(tail) = chunker.flush() {
                let _ = tx.send(MicMsg::Read(MicRead::Chunk(tail)));
            }
            let _ = tx.send(MicMsg::Read(MicRead::Released));
            return;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// Show the window over other apps without taking focus from them.
fn show_passive(window: HWND) {
    // SAFETY: a window this thread owns.
    unsafe {
        let _ = SetWindowPos(
            window,
            Some(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        );
    }
}

fn drain_worker() {
    let messages: Vec<Worker> = RX.with(|rx| match rx.borrow().as_ref() {
        Some(rx) => rx.try_iter().collect(),
        None => Vec::new(),
    });
    for m in messages {
        match m {
            Worker::Line(line) => log_line(&line),
            Worker::Tapped => {
                end_task();
                if let Some(ui) = UI.get() {
                    show(ui.window);
                }
            }
            Worker::Finished(result) => {
                log_line(&tray::outcome_line(&result));
                end_task();
                if let Some(ui) = UI.get() {
                    if QUITTING.get() {
                        quit(ui.window);
                    }
                }
            }
        }
    }
}

extern "system" fn wndproc(window: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    // SAFETY: the window procedure of a window this thread owns.
    unsafe {
        match msg {
            WM_COMMAND => {
                match (wparam.0 & 0xFFFF) as i32 {
                    ID_GO => go(),
                    ID_STOP => {
                        stop_task();
                        log_line("Stopping…");
                    }
                    ID_CANCEL => {
                        let _ = ShowWindow(window, SW_HIDE);
                    }
                    _ => {}
                }
                LRESULT(0)
            }
            WM_SHOW_ASK => {
                show(window);
                LRESULT(0)
            }
            WM_HOTKEY if wparam.0 as i32 == HOTKEY_ID => {
                talk();
                LRESULT(0)
            }
            WM_TRAY => {
                match (lparam.0 as u32) & 0xFFFF {
                    WM_LBUTTONUP => show(window),
                    WM_RBUTTONUP | WM_CONTEXTMENU => tray_menu(window),
                    _ => {}
                }
                LRESULT(0)
            }
            WM_WORKER => {
                drain_worker();
                LRESULT(0)
            }
            WM_CLOSE => {
                // Closing the window keeps Freefall in the tray.
                let _ = ShowWindow(window, SW_HIDE);
                LRESULT(0)
            }
            WM_DESTROY => {
                PostQuitMessage(0);
                LRESULT(0)
            }
            m if m != 0 && m == TASKBAR_CREATED.get() => {
                // Explorer restarted: put the icon back.
                let _ = add_icon(window);
                LRESULT(0)
            }
            _ => DefWindowProcW(window, msg, wparam, lparam),
        }
    }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}
