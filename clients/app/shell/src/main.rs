//! Freefall desktop app shell (Tauri 2).
//!
//! A tray / menu-bar item opens a popover window (ask field, mode switch,
//! task list with Stop, brain status line). Everything else is in
//! `freefall-app-core`: the brain launcher, the session bridge (the existing
//! `freefall-client-core` session with the OS backend), key storage and i18n.
//!
//! `--fake` runs with the fake backends and an in-memory key store: nothing
//! on this machine is captured or touched and the OS credential store is not
//! read. Windows and macOS behaviour of this shell is not verified.

use std::sync::{Arc, Mutex};

use freefall_app_core::brain::{self, BrainManager, BrainStatus};
use freefall_app_core::bridge::{AppError, Bridge, BridgeConfig, EventSink, MODES, TaskInfo};
use freefall_app_core::i18n::{self, Lang};
use freefall_app_core::keys::KeyStore;
use freefall_app_core::os::{BackendFactory, FakeFactory, OsFactory};
use freefall_client_core::protocol::DEFAULT_BRAIN_URL;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WindowEvent};

const POPOVER: &str = "popover";
/// A task may run this long (seconds) before the client gives up.
const TASK_SECONDS: u64 = 300;

struct App {
    lang: Lang,
    fake: bool,
    brain: Mutex<BrainManager>,
    bridge: Bridge,
    keys: KeyStore,
}

struct Sink(AppHandle);

impl EventSink for Sink {
    fn task_changed(&self, task: &TaskInfo) {
        let _ = self.0.emit_to(POPOVER, "task-changed", task);
    }
}

#[derive(serde::Serialize)]
struct Boot {
    lang: &'static str,
    fake: bool,
    modes: Vec<&'static str>,
    /// The mode names the UI shows but cannot enable.
    gated: Vec<&'static str>,
    backend: &'static str,
    brain: BrainStatus,
}

#[tauri::command]
fn boot(app: State<'_, Arc<App>>, locale: Option<String>) -> Boot {
    // The webview's navigator.language wins over the environment: Windows sets
    // no LANG, and the webview knows the OS display language.
    let lang = locale
        .filter(|l| !l.is_empty())
        .map(|l| Lang::from_locale(&l))
        .unwrap_or(app.lang);
    // A start can hold the brain for up to a minute; never block the UI on it.
    let brain = match app.brain.try_lock() {
        Ok(mut b) => b.status(),
        Err(_) => BrainStatus::Checking,
    };
    Boot {
        lang: lang.code(),
        fake: app.fake,
        modes: MODES.iter().map(|m| m.as_str()).collect(),
        gated: vec!["drive"],
        backend: if app.fake { "fake" } else { OsFactory.label() },
        brain,
    }
}

#[tauri::command]
fn ask(app: State<'_, Arc<App>>, text: String, mode: String) -> Result<u64, AppError> {
    app.bridge.ask(&text, &mode)
}

#[tauri::command]
fn stop_task(app: State<'_, Arc<App>>, id: u64) -> bool {
    app.bridge.stop(id)
}

#[tauri::command]
fn list_tasks(app: State<'_, Arc<App>>) -> Vec<TaskInfo> {
    app.bridge.tasks()
}

/// `retry` starts a brain when none answers; otherwise it only looks.
#[tauri::command]
async fn brain_status(app: State<'_, Arc<App>>, retry: bool) -> Result<BrainStatus, ()> {
    let app = app.inner().clone();
    tauri::async_runtime::spawn_blocking(move || ensure_brain(&app, retry))
        .await
        .map_err(|_| ())
}

/// Names only: whether each key is set. A stored key is never sent back.
#[tauri::command]
fn key_status(app: State<'_, Arc<App>>) -> Result<std::collections::BTreeMap<String, bool>, String> {
    app.keys.status()
}

#[tauri::command]
fn key_set(app: State<'_, Arc<App>>, name: String, value: String) -> Result<(), String> {
    app.keys.set(&name, &value)
}

#[tauri::command]
fn key_remove(app: State<'_, Arc<App>>, name: String) -> Result<(), String> {
    app.keys.remove(&name)
}

fn ensure_brain(app: &App, start: bool) -> BrainStatus {
    let mut brain = app.brain.lock().unwrap();
    if !start {
        return brain.status();
    }
    let exe = std::env::current_exe().unwrap_or_default();
    let python = brain::find_python(&exe, &|k| std::env::var(k).ok());
    let keys = app.keys.clone();
    brain.ensure(python.as_deref(), || keys.brain_env(), brain::START_WAIT)
}

fn show_popover(app: &AppHandle) {
    match app.get_webview_window(POPOVER) {
        Some(w) => {
            let shown = w.show();
            let _ = w.set_focus();
            eprintln!("popover: show -> {shown:?}, visible = {:?}", w.is_visible());
        }
        None => eprintln!(
            "popover: no window with label {POPOVER}; windows: {:?}",
            app.webview_windows().keys().collect::<Vec<_>>()
        ),
    }
}

fn toggle_popover(app: &AppHandle) {
    match app.get_webview_window(POPOVER) {
        Some(w) if w.is_visible().unwrap_or(false) => {
            let _ = w.hide();
        }
        _ => show_popover(app),
    }
}

/// Stop the brain this app started. If a start is still in progress the lock is
/// busy: the process is exiting anyway, and the brain exits by itself when its
/// stdin (held by this process) closes.
fn stop_brain(app: &AppHandle) {
    if let Some(state) = app.try_state::<Arc<App>>() {
        if let Ok(mut brain) = state.brain.try_lock() {
            brain.shutdown();
        }
    }
}

fn quit(app: &AppHandle) {
    stop_brain(app);
    app.exit(0);
}

fn main() {
    let fake = std::env::args().any(|a| a == "--fake");
    let lang = Lang::from_env(&|k| std::env::var(k).ok());

    let app = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            boot,
            ask,
            stop_task,
            list_tasks,
            brain_status,
            key_status,
            key_set,
            key_remove
        ])
        .setup(move |tauri_app| {
            let handle = tauri_app.handle().clone();
            let url = std::env::var("FREEFALL_BRAIN_URL").unwrap_or_else(|_| DEFAULT_BRAIN_URL.to_string());
            let factory: Arc<dyn BackendFactory> = if fake {
                Arc::new(FakeFactory)
            } else {
                Arc::new(OsFactory)
            };
            let state = Arc::new(App {
                lang,
                fake,
                brain: Mutex::new(BrainManager::new(&url)?),
                bridge: Bridge::new(
                    BridgeConfig {
                        brain_url: url,
                        seconds: TASK_SECONDS,
                    },
                    factory,
                    Arc::new(Sink(handle.clone())),
                ),
                keys: if fake { KeyStore::memory() } else { KeyStore::os() },
            });
            tauri_app.manage(state.clone());

            let open = MenuItem::with_id(&handle, "open", i18n::t(lang, "tray.open"), true, None::<&str>)?;
            let quit_item = MenuItem::with_id(&handle, "quit", i18n::t(lang, "tray.quit"), true, None::<&str>)?;
            let menu = Menu::with_items(&handle, &[&open, &quit_item])?;
            let mut tray = TrayIconBuilder::new()
                .tooltip(i18n::t(lang, "tray.tooltip"))
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "open" => show_popover(app),
                    "quit" => quit(app),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        toggle_popover(tray.app_handle());
                    }
                });
            if let Some(icon) = tauri_app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(&handle)?;

            // The popover hides when it loses focus or is closed; only Quit exits.
            if let Some(w) = tauri_app.get_webview_window(POPOVER) {
                let hide = w.clone();
                w.on_window_event(move |e| match e {
                    WindowEvent::Focused(false) => {
                        let _ = hide.hide();
                    }
                    WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        let _ = hide.hide();
                    }
                    _ => {}
                });
            }

            // Start the brain in the background; the UI shows "checking" until then.
            let bg = state.clone();
            let notify = handle.clone();
            std::thread::spawn(move || {
                let status = ensure_brain(&bg, true);
                let _ = notify.emit_to(POPOVER, "brain-status", status);
            });
            if cfg!(debug_assertions) || fake {
                show_popover(&handle);
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the Freefall app");

    app.run(|handle, event| {
        // No window is "the app": closing the popover keeps the tray item.
        if let RunEvent::ExitRequested { api, code, .. } = &event {
            if code.is_none() {
                api.prevent_exit();
            }
        }
        if let RunEvent::Exit = event {
            stop_brain(handle);
        }
    });
}
