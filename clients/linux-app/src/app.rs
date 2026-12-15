//! The GTK application: wires the tray, popover, settings, onboarding,
//! brain process, session thread, push to talk, microphone, speech and the
//! companion overlay together. Everything UI runs on the main thread; the
//! other parts talk to it through `AppMsg`.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use freefall_client_core::protocol::Mode;
use gtk4 as gtk;
use gtk::prelude::*;
use gtk::{gio, glib};

use crate::brain::{self, Brain};
use crate::mic::Mic;
use crate::msg::AppMsg;
use crate::overlay::Overlay;
use crate::settings::{self, Settings};
use crate::speech::Speaker;
use crate::state::{self, Conn, Event, IconState};
use crate::tap::UiEvent;
use crate::ui::{self, Onboarding, Popover, SettingsWin};
use crate::worker::{self, Cmd, Spec};
use crate::{autostart, probe, ptt, secrets, tray};

const MODES: [Mode; 3] = [Mode::DryRun, Mode::Background, Mode::Drive];

#[derive(Default)]
struct TaskView {
    title: String,
    state: String,
    notes: Vec<String>,
    steps: Vec<(String, String)>, // (cmd_id, text)
}

impl TaskView {
    fn lines(&self) -> Vec<String> {
        self.notes.iter().map(|n| format!("• {n}")).chain(self.steps.iter().map(|(_, s)| s.clone())).collect()
    }
}

struct App {
    gapp: gtk::Application,
    tx: Sender<AppMsg>,
    worker: Sender<Cmd>,
    settings: RefCell<Settings>,
    model: RefCell<state::Model>,
    tray: RefCell<Option<ksni::blocking::Handle<tray::FreefallTray>>>,
    pop: Popover,
    set: SettingsWin,
    onb: RefCell<Option<Rc<Onboarding>>>,
    overlay: Overlay,
    speaker: RefCell<Speaker>,
    mic: RefCell<Option<Mic>>,
    brain: Arc<Mutex<Option<Brain>>>,
    confirm: RefCell<Option<(String, Instant)>>,
    task: RefCell<TaskView>,
    last_esc: Cell<Option<Instant>>,
    ptt_text: RefCell<String>,
    syncing: Cell<bool>,
    last_say: RefCell<String>,
}

pub fn run(args: &[String]) -> i32 {
    let gapp = gtk::Application::builder().application_id(ptt::APP_ID).build();
    for (flag, action) in [("--ask", "ask"), ("--snapshot", "snapshot")] {
        if let Some(i) = args.iter().position(|a| a == flag) {
            let text = args.get(i + 1).cloned().unwrap_or_default();
            if gapp.register(gio::Cancellable::NONE).is_err() || !gapp.is_remote() {
                eprintln!("Freefall is not running.");
                return 1;
            }
            gapp.activate_action(action, Some(&text.to_variant()));
            return 0;
        }
    }
    // A second `freefall-tray --talk-start` etc. forwards to the running one.
    for (flag, action) in [("--talk-start", "talk-start"), ("--talk-stop", "talk-stop"), ("--show", "show"), ("--quit", "quit")] {
        if args.iter().any(|a| a == flag) {
            if gapp.register(gio::Cancellable::NONE).is_err() || !gapp.is_remote() {
                eprintln!("Freefall is not running.");
                return 1;
            }
            gapp.activate_action(action, None);
            return 0;
        }
    }
    let hidden = Rc::new(Cell::new(args.iter().any(|a| a == "--background")));
    let state: Rc<RefCell<Option<Rc<App>>>> = Rc::new(RefCell::new(None));
    let st = state.clone();
    gapp.connect_startup(move |gapp| {
        ui::install_css();
        let app = build(gapp);
        *st.borrow_mut() = Some(app);
    });
    let st = state.clone();
    gapp.connect_activate(move |_| {
        let Some(app) = st.borrow().clone() else { return };
        if hidden.replace(false) {
            return;
        }
        if app.settings.borrow().onboarded {
            app.show_popover();
        } else {
            app.show_onboarding();
        }
    });
    let code = gapp.run_with_args(&[] as &[&str]);
    if let Some(app) = state.borrow_mut().take() {
        app.shutdown();
    }
    code.into()
}

fn build(gapp: &gtk::Application) -> Rc<App> {
    let (tx, rx) = mpsc::channel();
    let s = settings::load();
    let worker = worker::spawn(tx.clone());
    let pop = ui::popover(gapp);
    let set = ui::settings_window(gapp, &s);
    let overlay = Overlay::new(gapp);
    let app = Rc::new(App {
        gapp: gapp.clone(),
        tx: tx.clone(),
        worker,
        settings: RefCell::new(s),
        model: RefCell::new(state::Model::default()),
        tray: RefCell::new(None),
        pop,
        set,
        onb: RefCell::new(None),
        overlay,
        speaker: RefCell::new(Speaker::new()),
        mic: RefCell::new(None),
        brain: Arc::new(Mutex::new(None)),
        confirm: RefCell::new(None),
        task: RefCell::new(TaskView::default()),
        last_esc: Cell::new(None),
        ptt_text: RefCell::new(String::new()),
        syncing: Cell::new(false),
        last_say: RefCell::new(String::new()),
    });
    // Keep running with every window closed: the tray is the app.
    std::mem::forget(gapp.hold());
    app.wire();
    app.actions();
    match tray::spawn(tx.clone(), app.settings.borrow().mode) {
        Ok(h) => *app.tray.borrow_mut() = Some(h),
        Err(e) => app.pop.set_note(&format!("No tray icon ({e}). Open Freefall from the app list to see this window.")),
    }
    // The portals need a desktop entry named after the app id.
    let exe = std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_else(|_| "freefall-tray".into());
    if let Err(e) = autostart::ensure_app_entry(&autostart::data_home(), ptt::APP_ID, &exe) {
        eprintln!("note: {e}");
    }
    ptt::start(tx.clone());
    app.sync_settings_ui();
    app.start_brain();
    let a = app.clone();
    glib::timeout_add_local(Duration::from_millis(15), move || {
        a.drain(&rx);
        glib::ControlFlow::Continue
    });
    let a = app.clone();
    glib::timeout_add_local(Duration::from_millis(250), move || {
        a.tick();
        glib::ControlFlow::Continue
    });
    app
}

impl App {
    fn send(&self, c: Cmd) {
        let _ = self.worker.send(c);
    }

    // ------------------------------------------------------------ wiring

    fn wire(self: &Rc<Self>) {
        let p = &self.pop;
        let a = self.clone();
        p.ask.connect_activate(move |e| {
            let text = e.text().trim().to_string();
            if !text.is_empty() {
                a.ask(&text);
                e.set_text("");
            }
        });
        let a = self.clone();
        p.mic.connect_toggled(move |b| {
            if a.syncing.get() {
                return;
            }
            a.on_ptt(b.is_active());
        });
        for (i, m) in p.modes.iter().enumerate() {
            let a = self.clone();
            m.connect_toggled(move |b| {
                if b.is_active() && !a.syncing.get() {
                    a.set_mode(MODES[i]);
                }
            });
        }
        let a = self.clone();
        p.target.connect_activate(move |e| {
            a.settings.borrow_mut().target_app = e.text().trim().to_string();
            a.save_settings();
            a.connect();
        });
        let a = self.clone();
        p.stop.connect_clicked(move |_| a.stop());
        let a = self.clone();
        p.hush.connect_clicked(move |_| a.speaker.borrow_mut().stop());
        let a = self.clone();
        p.approve.connect_clicked(move |_| a.answer(true));
        let a = self.clone();
        p.deny.connect_clicked(move |_| a.answer(false));
        let a = self.clone();
        p.retry.connect_clicked(move |_| a.start_brain());
        let a = self.clone();
        p.settings_btn.connect_clicked(move |_| a.show_settings());
        let a = self.clone();
        p.quit.connect_clicked(move |_| a.quit());
        // Esc stops speech; Esc twice within a second stops the task too.
        let keys = gtk::EventControllerKey::new();
        let a = self.clone();
        keys.connect_key_pressed(move |_, key, _, mods| {
            if key == gtk::gdk::Key::Escape {
                a.speaker.borrow_mut().stop();
                let now = Instant::now();
                if a.last_esc.get().is_some_and(|t| now - t <= Duration::from_secs(1)) {
                    a.last_esc.set(None);
                    a.stop();
                } else {
                    a.last_esc.set(Some(now));
                }
                return glib::Propagation::Stop;
            }
            if key == gtk::gdk::Key::space && mods.contains(gtk::gdk::ModifierType::CONTROL_MASK) {
                a.speaker.borrow_mut().stop();
            }
            glib::Propagation::Proceed
        });
        p.window.add_controller(keys);

        let s = &self.set;
        let a = self.clone();
        s.picker.provider.connect_selected_notify(move |_| a.set.picker.on_provider_changed());
        let a = self.clone();
        s.picker.save_key.connect_clicked(move |_| a.save_key(false));
        let a = self.clone();
        s.save.connect_clicked(move |_| a.save_settings_window());
    }

    fn actions(self: &Rc<Self>) {
        let add = |name: &str, f: fn(&Rc<App>)| {
            let act = gio::SimpleAction::new(name, None);
            let a = self.clone();
            act.connect_activate(move |_, _| f(&a));
            self.gapp.add_action(&act);
        };
        add("talk-start", |a| a.on_ptt(true));
        add("talk-stop", |a| a.on_ptt(false));
        add("show", |a| a.show_popover());
        add("quit", |a| a.quit());
        let act = gio::SimpleAction::new("ask", Some(glib::VariantTy::STRING));
        let a = self.clone();
        act.connect_activate(move |_, v| {
            if let Some(text) = v.and_then(|v| v.get::<String>()).filter(|t| !t.trim().is_empty()) {
                a.show_popover();
                a.ask(&text);
            }
        });
        self.gapp.add_action(&act);
        // `--snapshot popover|settings|onboarding@N:FILE.png`: show one of our
        // windows and render it to a PNG a moment later (docs and tests).
        let act = gio::SimpleAction::new("snapshot", Some(glib::VariantTy::STRING));
        let a = self.clone();
        act.connect_activate(move |_, v| {
            let Some(arg) = v.and_then(|v| v.get::<String>()) else { return };
            let Some((which, path)) = arg.split_once(':') else { return };
            let w: gtk::Window = match which {
                "popover" => {
                    a.pop.window.present();
                    a.pop.window.clone().upcast()
                }
                "settings" => {
                    a.show_settings();
                    a.set.window.clone()
                }
                w if w.starts_with("onboarding") => {
                    a.show_onboarding();
                    let page: usize = w.trim_start_matches("onboarding").trim_start_matches('@').parse().unwrap_or(0);
                    let Some(o) = a.onb.borrow().clone() else { return };
                    o.go(page);
                    if page == PAGE_CHECKS {
                        a.run_checks();
                    }
                    o.window.clone()
                }
                _ => return,
            };
            let path = path.to_string();
            glib::timeout_add_local_once(Duration::from_millis(2500), move || {
                if let Err(e) = snapshot(&w, &path) {
                    eprintln!("snapshot: {e}");
                }
            });
        });
        self.gapp.add_action(&act);
    }

    // ------------------------------------------------------------ windows

    fn show_popover(&self) {
        self.pop.window.present();
        self.pop.ask.grab_focus();
    }

    fn show_settings(&self) {
        self.sync_settings_ui();
        self.set.status.set_text("");
        self.refresh_key_status(&self.set.picker);
        self.set.window.present();
    }

    fn show_onboarding(self: &Rc<Self>) {
        if self.onb.borrow().is_none() {
            let o = Rc::new(ui::onboarding(&self.gapp, &self.settings.borrow()));
            let a = self.clone();
            let o2 = o.clone();
            o.next.connect_clicked(move |_| {
                let i = o2.page();
                if PAGE_MODEL == i {
                    a.apply_picker_spec(&o2.picker);
                }
                if i + 1 >= ui::PAGES.len() {
                    a.settings.borrow_mut().onboarded = true;
                    a.save_settings();
                    o2.window.set_visible(false);
                    a.show_popover();
                    return;
                }
                o2.go(i + 1);
                if i + 1 == PAGE_CHECKS {
                    a.run_checks();
                }
            });
            let o2 = o.clone();
            o.back.connect_clicked(move |_| o2.go(o2.page().saturating_sub(1)));
            let a = self.clone();
            o.recheck.connect_clicked(move |_| a.run_checks());
            let a = self.clone();
            o.enable_a11y.connect_clicked(move |_| {
                if let Err(e) = crate::checks::enable_a11y() {
                    a.pop.set_note(&e);
                }
                a.run_checks();
            });
            let o2 = o.clone();
            o.picker.provider.connect_selected_notify(move |_| o2.picker.on_provider_changed());
            let a = self.clone();
            o.picker.save_key.connect_clicked(move |_| a.save_key(true));
            let a = self.clone();
            let o2 = o.clone();
            o.try_btn.connect_clicked(move |_| {
                o2.try_out.set_text("Asking the brain…");
                let t = o2.try_text.text().to_string();
                a.ask(&t);
            });
            o.go(0);
            self.refresh_key_status(&o.picker);
            *self.onb.borrow_mut() = Some(o);
        }
        if let Some(o) = self.onb.borrow().as_ref() {
            o.window.present();
        }
    }

    fn run_checks(&self) {
        let tx = self.tx.clone();
        let engine = self.speaker.borrow().engine().map(|e| e.name().to_string());
        std::thread::spawn(move || {
            let _ = tx.send(AppMsg::Checks(probe::run_all(engine.as_deref())));
        });
    }

    // ------------------------------------------------------------ settings

    fn save_settings(&self) {
        if let Err(e) = settings::save(&self.settings.borrow()) {
            self.pop.set_note(&e);
        }
    }

    fn sync_settings_ui(&self) {
        self.syncing.set(true);
        let s = self.settings.borrow().clone();
        let i = MODES.iter().position(|m| *m == s.mode).unwrap_or(0);
        self.pop.modes[i].set_active(true);
        self.pop.target.set_text(&s.target_app);
        self.pop.target_row.set_visible(matches!(s.mode, Mode::Background | Mode::Drive));
        let note = s.mode_note();
        self.pop.mode_note.set_text(note.as_deref().unwrap_or(""));
        self.pop.mode_note.set_visible(note.is_some());
        self.set.auto_brain.set_active(s.auto_brain);
        self.set.allow_drive.set_active(s.allow_drive);
        self.set.speak.set_active(s.speak);
        self.set.start_login.set_active(s.start_at_login || autostart::is_set(&autostart::config_home()));
        self.set.brain_url.set_text(&s.brain_url);
        self.syncing.set(false);
        if let Some(h) = self.tray.borrow().as_ref() {
            h.update(|t| t.mode = s.mode);
        }
    }

    fn set_mode(&self, m: Mode) {
        if self.settings.borrow().mode == m {
            return;
        }
        self.settings.borrow_mut().mode = m;
        self.save_settings();
        self.sync_settings_ui();
        self.connect();
    }

    fn apply_picker_spec(&self, picker: &ui::ModelPicker) {
        let spec = picker.spec();
        if settings::split_spec(&spec).is_none() {
            picker.key_status.set_text("The model name cannot hold spaces.");
            return;
        }
        let changed = self.settings.borrow().provider != spec;
        if changed {
            self.settings.borrow_mut().provider = spec;
            self.save_settings();
            self.sync_settings_ui();
            self.start_brain();
        }
    }

    fn save_settings_window(&self) {
        {
            let mut s = self.settings.borrow_mut();
            s.auto_brain = self.set.auto_brain.is_active();
            s.allow_drive = self.set.allow_drive.is_active();
            s.speak = self.set.speak.is_active();
            s.start_at_login = self.set.start_login.is_active();
            let url = self.set.brain_url.text().trim().to_string();
            if brain::endpoint(&url).is_ok() {
                s.brain_url = url;
            } else {
                self.set.status.set_text("The brain URL must be ws://127.0.0.1:PORT/v1/session.");
                return;
            }
        }
        let exe = std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_else(|_| "freefall-tray".into());
        let login = self.settings.borrow().start_at_login;
        if let Err(e) = autostart::set(&autostart::config_home(), login, &exe) {
            self.set.status.set_text(&e);
            return;
        }
        self.save_settings();
        self.sync_settings_ui();
        self.set.status.set_text("Saved.");
        let spec = self.set.picker.spec();
        if settings::split_spec(&spec).is_some() && spec != self.settings.borrow().provider {
            self.settings.borrow_mut().provider = spec;
            self.save_settings();
        }
        self.start_brain();
    }

    fn picker(&self, onboarding: bool) -> Option<Rc<Onboarding>> {
        if onboarding { self.onb.borrow().clone() } else { None }
    }

    /// Save the pasted key in the keyring (off the UI thread: the keyring may
    /// ask to unlock). The key is cleared from the field at once.
    fn save_key(&self, onboarding: bool) {
        let onb = self.picker(onboarding);
        let picker = match &onb {
            Some(o) => &o.picker,
            None => &self.set.picker,
        };
        let Some(env) = picker.key_env() else { return };
        let key = picker.key.text().to_string();
        picker.key.set_text("");
        picker.key_status.set_text("Saving to the keyring…");
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            let r = secrets::set(env, &key).map(|_| env.to_string());
            drop(key);
            let _ = tx.send(AppMsg::KeySaved(r));
        });
        self.apply_picker_spec(picker);
    }

    fn refresh_key_status(&self, picker: &ui::ModelPicker) {
        let Some(env) = picker.key_env() else { return };
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            let have = matches!(secrets::get(env), Ok(Some(_)));
            let _ = tx.send(AppMsg::KeyPresent(env.to_string(), have));
        });
    }

    // ------------------------------------------------------------ brain and session

    fn spec(&self) -> Spec {
        let s = self.settings.borrow();
        let mode = s.effective_mode();
        Spec {
            url: s.brain_url.clone(),
            mode,
            target_app: matches!(mode, Mode::Background | Mode::Drive).then(|| s.target_app.clone()).filter(|t| !t.trim().is_empty()),
            drive_consent: s.allow_drive,
            fake: std::env::var("FREEFALL_TRAY_FAKE_BACKENDS").as_deref() == Ok("1"),
        }
    }

    fn connect(&self) {
        self.send(Cmd::Connect(self.spec()));
    }

    /// Make sure a brain answers at the brain URL, then connect.
    fn start_brain(&self) {
        let s = self.settings.borrow().clone();
        self.apply(Event::Conn(Conn::Connecting));
        self.pop.set_problem(None);
        let tx = self.tx.clone();
        let slot = self.brain.clone();
        std::thread::spawn(move || {
            let r = ensure_brain(&s, &slot);
            match &r {
                Ok(_) => eprintln!("freefall-tray: brain ready at {}", s.brain_url),
                Err(e) => eprintln!("freefall-tray: brain not ready: {e}"),
            }
            let _ = tx.send(AppMsg::BrainReady(r));
        });
    }

    fn ask(&self, text: &str) {
        self.speaker.borrow_mut().stop();
        // Keep notes about a session that is still starting (the screen sharing dialog).
        if self.model.borrow().conn == Conn::Connected {
            self.pop.set_note("");
        }
        self.send(Cmd::Ask(text.to_string()));
    }

    fn stop(&self) {
        self.speaker.borrow_mut().stop();
        self.close_confirm();
        self.send(Cmd::Stop);
    }

    fn answer(&self, approved: bool) {
        if let Some((id, _)) = self.confirm.borrow_mut().take() {
            self.send(Cmd::Confirm { id, approved });
        }
        self.close_confirm();
    }

    fn close_confirm(&self) {
        self.confirm.borrow_mut().take();
        self.pop.confirm_box.set_visible(false);
        self.apply(Event::ConfirmClosed);
    }

    fn on_ptt(&self, down: bool) {
        let open = self.mic.borrow().is_some();
        if down == open {
            return;
        }
        self.speaker.borrow_mut().stop(); // Ctrl+Space always silences a reply
        if down {
            let w = self.worker.clone();
            match Mic::start(Box::new(move |pcm| {
                let _ = w.send(Cmd::Audio(pcm));
            })) {
                Ok(m) => {
                    *self.mic.borrow_mut() = Some(m);
                    self.apply(Event::PttDown);
                }
                Err(e) => {
                    self.pop.set_note(&format!("Microphone: {e}"));
                    self.sync_mic_button(false);
                    return;
                }
            }
        } else {
            if let Some(m) = self.mic.borrow_mut().take() {
                m.stop(); // every chunk is queued before the end marker
            }
            self.send(Cmd::AudioEnd);
            self.apply(Event::PttUp);
        }
        self.sync_mic_button(down);
    }

    fn sync_mic_button(&self, on: bool) {
        self.syncing.set(true);
        self.pop.mic.set_active(on);
        self.syncing.set(false);
    }

    // ------------------------------------------------------------ state

    fn apply(&self, e: Event) {
        self.model.borrow_mut().apply(e);
        self.refresh();
    }

    fn refresh(&self) {
        let m = self.model.borrow().clone();
        let icon = m.icon();
        let status = m.status_text();
        self.pop.status.set_text(&status);
        self.pop.set_dot(match icon {
            IconState::Offline => "offline",
            IconState::Idle => "idle",
            IconState::Listening => "listening",
            IconState::Acting => "acting",
            IconState::Attention => "attention",
        });
        self.pop.stop.set_visible(m.task_active);
        if let Some(h) = self.tray.borrow().as_ref() {
            h.update(|t| {
                t.icon = icon;
                t.status = status.clone();
                t.task_active = m.task_active;
            });
        }
    }

    fn show_task(&self) {
        let t = self.task.borrow();
        self.pop.task_box.set_visible(!t.title.is_empty());
        self.pop.task_title.set_text(&t.title);
        self.pop.task_state.set_text(&t.state);
        self.pop.set_steps(&t.lines());
    }

    fn drain(self: &Rc<Self>, rx: &Receiver<AppMsg>) {
        while let Ok(m) = rx.try_recv() {
            self.handle(m);
        }
    }

    fn handle(self: &Rc<Self>, m: AppMsg) {
        match m {
            AppMsg::TogglePopover => {
                if self.pop.window.is_visible() && self.pop.window.is_active() {
                    self.pop.window.set_visible(false);
                } else {
                    self.show_popover();
                }
            }
            AppMsg::ShowPopover => self.show_popover(),
            AppMsg::ShowSettings => self.show_settings(),
            AppMsg::SetMode(mode) => self.set_mode(mode),
            AppMsg::Stop => self.stop(),
            AppMsg::Quit => self.quit(),
            AppMsg::Ptt(down) => self.on_ptt(down),
            AppMsg::PttStatus { works, text } => {
                *self.ptt_text.borrow_mut() = text.clone();
                let hint = if works { format!("{text}   ·   Instant: \u{201c}scroll down\u{201d}") } else { text.clone() };
                self.pop.hint.set_text(&hint);
                self.set.shortcut.set_text(&format!("{text}. Stop: Esc twice."));
            }
            AppMsg::Connecting => self.apply(Event::Conn(Conn::Connecting)),
            AppMsg::Connected { brain } => {
                self.pop.set_problem(None);
                self.apply(Event::Conn(Conn::Connected));
                self.pop.window.set_tooltip_text(Some(&format!("Connected to {brain}")));
            }
            AppMsg::Disconnected(why) => {
                self.close_confirm();
                if why.is_empty() {
                    self.apply(Event::Conn(Conn::Off));
                } else {
                    self.pop.set_problem(Some(&why));
                    self.apply(Event::Conn(Conn::Failed(why)));
                }
            }
            AppMsg::Note(n) => self.pop.set_note(&n),
            AppMsg::Stopped(why) => {
                self.speaker.borrow_mut().stop();
                self.close_confirm();
                self.pop.set_note(&why);
                self.task.borrow_mut().state = "stopped".into();
                self.show_task();
                self.apply(Event::Stopped);
            }
            AppMsg::Brain(e) => self.on_brain(e),
            AppMsg::BrainReady(r) => match r {
                Ok(note) => {
                    if let Some(n) = note {
                        self.pop.set_note(&n);
                    }
                    self.connect();
                }
                Err(e) => {
                    self.pop.set_problem(Some(&e));
                    self.apply(Event::Conn(Conn::Failed(e)));
                }
            },
            AppMsg::Checks(checks) => {
                if let Some(o) = self.onb.borrow().as_ref() {
                    o.show_checks(&checks);
                }
            }
            AppMsg::KeySaved(r) => {
                let text = match &r {
                    Ok(env) => format!("Saved {env} in your keyring."),
                    Err(e) => e.clone(),
                };
                self.set.picker.key_status.set_text(&text);
                if let Some(o) = self.onb.borrow().as_ref() {
                    o.picker.key_status.set_text(&text);
                }
                if r.is_ok() {
                    self.start_brain(); // a new key restarts the brain this app runs
                }
            }
            AppMsg::KeyPresent(env, have) => {
                let text = if have { format!("A key for {env} is saved in your keyring.") } else { format!("No key saved for {env}.") };
                for p in std::iter::once(&self.set.picker) {
                    if p.key_env() == Some(env.as_str()) {
                        p.key_status.set_text(&text);
                    }
                }
                if let Some(o) = self.onb.borrow().as_ref()
                    && o.picker.key_env() == Some(env.as_str())
                {
                    o.picker.key_status.set_text(&text);
                }
            }
        }
    }

    fn onboarding_out(&self, text: &str) {
        if let Some(o) = self.onb.borrow().as_ref() {
            o.try_out.set_text(text);
        }
    }

    fn on_brain(&self, e: UiEvent) {
        match e {
            UiEvent::Created { .. } => {}
            UiEvent::Label { label, detail } => {
                if let Some(d) = &detail {
                    self.pop.window.set_tooltip_text(Some(d));
                }
                self.apply(Event::Label(label));
            }
            UiEvent::Task { state, title, notes, .. } => {
                {
                    let mut t = self.task.borrow_mut();
                    if t.title != title || state == "active" && t.state != "active" {
                        t.steps.clear();
                    }
                    t.title = title;
                    t.state = state.clone();
                    t.notes = notes;
                }
                self.show_task();
                self.apply(Event::Task(state));
            }
            UiEvent::Say(text) => {
                self.pop.say.set_text(&text);
                self.pop.say_box.set_visible(true);
                self.onboarding_out(&format!("Freefall: {text}"));
                *self.last_say.borrow_mut() = text.clone();
                if self.settings.borrow().speak
                    && let Err(e) = self.speaker.borrow_mut().speak(&text)
                {
                    self.pop.set_note(&e);
                }
            }
            UiEvent::Error { code, message } => {
                self.pop.set_note(&format!("Brain: {message} ({code})"));
                self.onboarding_out(&format!("Brain: {message}"));
            }
            UiEvent::Confirm { id, summary, countdown_s } => {
                let deadline = Instant::now() + Duration::from_secs_f64(countdown_s.clamp(1.0, 600.0));
                self.pop.confirm_text.set_text(&format!("Freefall wants to: {summary}"));
                *self.confirm.borrow_mut() = Some((id, deadline));
                self.pop.confirm_box.set_visible(true);
                self.apply(Event::ConfirmShown);
                self.tick();
                self.show_popover();
            }
            UiEvent::Command { cmd_id, line } => {
                self.task.borrow_mut().steps.push((cmd_id, format!("→ {line}")));
                self.show_task();
            }
            UiEvent::Result { cmd_id, ok, error, point } => {
                let line = {
                    let mut t = self.task.borrow_mut();
                    let step = t.steps.iter_mut().find(|(id, _)| *id == cmd_id);
                    let mut line = String::new();
                    if let Some((_, text)) = step {
                        let base = text.trim_start_matches("→ ").to_string();
                        line = base.clone();
                        *text = match &error {
                            None if ok => format!("✓ {base}"),
                            _ => format!("✗ {base}  ({})", error.clone().unwrap_or_default()),
                        };
                    }
                    line
                };
                self.show_task();
                if !ok {
                    self.onboarding_out(&format!("Step not run: {}", error.unwrap_or_default()));
                } else if self.onb.borrow().is_some() {
                    let said = self.last_say.borrow().clone();
                    self.onboarding_out(&format!("Planned: {line}{}", if said.is_empty() { String::new() } else { format!("\nFreefall: {said}") }));
                }
                if let Some((x, y)) = point {
                    self.overlay.show_at(x, y, &line);
                }
            }
        }
    }

    /// Countdown of an open confirmation; a timeout is a denial.
    fn tick(&self) {
        let left = self.confirm.borrow().as_ref().map(|(_, d)| d.saturating_duration_since(Instant::now()));
        match left {
            Some(l) if l.is_zero() => {
                self.answer(false);
                self.pop.set_note("No answer in time: denied.");
            }
            Some(l) => self.pop.confirm_count.set_text(&format!("Denied in {} s unless you approve", l.as_secs() + 1)),
            None => {}
        }
        if self.mic.borrow().is_none() && self.pop.mic.is_active() {
            self.sync_mic_button(false);
        }
    }

    fn quit(&self) {
        self.overlay.hide();
        self.gapp.quit();
    }

    fn shutdown(&self) {
        self.speaker.borrow_mut().stop();
        if let Some(m) = self.mic.borrow_mut().take() {
            m.stop();
        }
        let _ = self.worker.send(Cmd::Shutdown);
        if let Some(h) = self.tray.borrow_mut().take() {
            h.shutdown().wait();
        }
        if let Ok(mut b) = self.brain.lock()
            && let Some(b) = b.take()
        {
            b.stop();
        }
    }
}

/// Render one of our own windows to a PNG (docs and tests; no screen capture).
fn snapshot(w: &gtk::Window, path: &str) -> Result<(), String> {
    use gtk::gdk::prelude::PaintableExt;
    let paintable = gtk::WidgetPaintable::new(Some(w));
    let (width, height) = (w.width().max(1), w.height().max(1));
    let snap = gtk::Snapshot::new();
    paintable.snapshot(&snap, width as f64, height as f64);
    let node = snap.to_node().ok_or("the window has not been drawn yet")?;
    let renderer = w.renderer().ok_or("the window has no renderer")?;
    let texture = renderer.render_texture(&node, None);
    texture.save_to_png(path).map_err(|e| e.to_string())
}

const PAGE_CHECKS: usize = 1;
const PAGE_MODEL: usize = 2;

/// Start or reuse the brain for these settings. Ok(note) when something
/// answers at the brain URL.
fn ensure_brain(s: &Settings, slot: &Arc<Mutex<Option<Brain>>>) -> Result<Option<String>, String> {
    let addr = brain::endpoint(&s.brain_url)?;
    let mut guard = slot.lock().map_err(|_| "brain state poisoned".to_string())?;
    if !s.auto_brain {
        if let Some(b) = guard.take() {
            b.stop();
        }
        return if brain::listening(addr) {
            Ok(Some(format!("Using the brain you started at {}.", s.brain_url)))
        } else {
            Err(format!("Nothing answers at {}. Start it with: freefall serve --provider {}", s.brain_url, s.provider))
        };
    }
    let (keys, key_note) = secrets::brain_keys(&s.provider);
    if let Some(b) = guard.as_mut() {
        if b.alive() && b.provider == s.provider && b.keys == brain::fingerprint(&keys) {
            return Ok(None);
        }
        if let Some(b) = guard.take() {
            b.stop();
        }
    }
    if brain::listening(addr) {
        return Ok(Some(format!(
            "Using the brain already running at {}. Keys saved here are not sent to a brain you started.",
            s.brain_url
        )));
    }
    let home = settings::home();
    let exe = brain::find_freefall(std::env::var_os("FREEFALL_BRAIN"), std::env::var_os("PATH"), &home).ok_or_else(|| {
        "Cannot find the freefall brain. Install it (pipx install freefall), or set FREEFALL_BRAIN to its path.".to_string()
    })?;
    let log = settings::state_dir().join("brain.log");
    let b = Brain::start(&exe, &s.provider, addr, &keys, &log, Duration::from_secs(25))?;
    *guard = Some(b);
    Ok(key_note.map(|n| format!("Keyring: {n}")))
}
