//! The windows: the popover (ask, mode, task steps, Stop, the say bubble,
//! confirmations), Settings, and first-run onboarding. Widgets only; the
//! behaviour is wired in `app`.

use gtk4 as gtk;
use gtk::prelude::*;

use crate::settings::{PROVIDERS, Settings, split_spec};

pub const CSS: &str = r#"
window.ff-overlay, window.ff-overlay > * { background: transparent; }
.ff-title { font-weight: 700; font-size: 1.1em; }
.ff-dot { font-size: 0.8em; }
.ff-dot.offline { color: #8a8f98; }
.ff-dot.idle { color: #2f9e6e; }
.ff-dot.listening { color: #2b7ce9; }
.ff-dot.acting { color: #7a4de8; }
.ff-dot.attention { color: #e8a317; }
.ff-caption { font-size: 0.88em; opacity: 0.75; }
.ff-problem { background: alpha(#e8a317, 0.14); border-radius: 8px; padding: 8px; }
.ff-say { background: alpha(#7a4de8, 0.12); border-radius: 12px; padding: 10px; }
.ff-confirm { background: alpha(#e8a317, 0.18); border-radius: 10px; padding: 10px; }
.ff-step { font-family: monospace; font-size: 0.9em; }
.ff-check-ok { color: #2f9e6e; font-weight: 700; }
.ff-check-bad { color: #c0392b; font-weight: 700; }
.ff-check-unknown { color: #8a8f98; font-weight: 700; }
"#;

pub fn install_css() {
    let provider = gtk::CssProvider::new();
    provider.load_from_data(CSS);
    if let Some(display) = gtk::gdk::Display::default() {
        gtk::style_context_add_provider_for_display(&display, &provider, gtk::STYLE_PROVIDER_PRIORITY_APPLICATION);
    }
}

fn label(text: &str, classes: &[&str]) -> gtk::Label {
    let l = gtk::Label::new(Some(text));
    l.set_xalign(0.0);
    l.set_wrap(true);
    l.set_wrap_mode(gtk::pango::WrapMode::WordChar);
    for c in classes {
        l.add_css_class(c);
    }
    l
}

fn vbox(spacing: i32) -> gtk::Box {
    gtk::Box::new(gtk::Orientation::Vertical, spacing)
}

fn hbox(spacing: i32) -> gtk::Box {
    gtk::Box::new(gtk::Orientation::Horizontal, spacing)
}

pub struct Popover {
    pub window: gtk::ApplicationWindow,
    pub dot: gtk::Label,
    pub status: gtk::Label,
    pub settings_btn: gtk::Button,
    pub problem_box: gtk::Box,
    pub problem: gtk::Label,
    pub retry: gtk::Button,
    pub mic: gtk::ToggleButton,
    pub ask: gtk::Entry,
    pub hint: gtk::Label,
    pub modes: [gtk::ToggleButton; 3],
    pub mode_note: gtk::Label,
    pub target_row: gtk::Box,
    pub target: gtk::Entry,
    pub task_box: gtk::Box,
    pub task_title: gtk::Label,
    pub task_state: gtk::Label,
    pub steps: gtk::Box,
    pub stop: gtk::Button,
    pub say_box: gtk::Box,
    pub say: gtk::Label,
    pub hush: gtk::Button,
    pub confirm_box: gtk::Box,
    pub confirm_text: gtk::Label,
    pub confirm_count: gtk::Label,
    pub approve: gtk::Button,
    pub deny: gtk::Button,
    pub note: gtk::Label,
    pub quit: gtk::Button,
}

pub fn popover(app: &gtk::Application) -> Popover {
    let window = gtk::ApplicationWindow::builder().application(app).title("Freefall").default_width(380).resizable(false).build();
    window.set_hide_on_close(true);
    let root = vbox(10);
    root.set_margin_top(12);
    root.set_margin_bottom(10);
    root.set_margin_start(14);
    root.set_margin_end(14);

    let header = hbox(8);
    let title = label("Freefall", &["ff-title"]);
    title.set_hexpand(true);
    let dot = label("●", &["ff-dot", "offline"]);
    let status = label("Not connected", &["ff-caption"]);
    status.set_wrap(false);
    let settings_btn = gtk::Button::from_icon_name("emblem-system-symbolic");
    settings_btn.set_tooltip_text(Some("Settings"));
    settings_btn.add_css_class("flat");
    header.append(&title);
    header.append(&dot);
    header.append(&status);
    header.append(&settings_btn);
    root.append(&header);

    let problem_box = hbox(8);
    problem_box.add_css_class("ff-problem");
    let problem = label("", &[]);
    problem.set_selectable(true);
    problem.set_hexpand(true);
    let retry = gtk::Button::with_label("Retry");
    retry.set_valign(gtk::Align::Start);
    problem_box.append(&problem);
    problem_box.append(&retry);
    problem_box.set_visible(false);
    root.append(&problem_box);

    let ask_row = hbox(6);
    let mic = gtk::ToggleButton::new();
    mic.set_icon_name("audio-input-microphone-symbolic");
    mic.set_tooltip_text(Some("Talk (or hold Ctrl+Space)"));
    let ask = gtk::Entry::builder().placeholder_text("Ask Freefall to do something").hexpand(true).build();
    ask_row.append(&mic);
    ask_row.append(&ask);
    root.append(&ask_row);
    let hint = label("Hold Ctrl+Space to talk from any app   ·   Instant: \u{201c}scroll down\u{201d}", &["ff-caption"]);
    root.append(&hint);

    let mode_row = hbox(0);
    mode_row.add_css_class("linked");
    mode_row.set_homogeneous(true);
    let names = ["Dry-run", "Background", "Drive"];
    let modes: [gtk::ToggleButton; 3] = std::array::from_fn(|i| gtk::ToggleButton::with_label(names[i]));
    for m in &modes[1..] {
        m.set_group(Some(&modes[0]));
    }
    modes[0].set_tooltip_text(Some("Plans and shows where it would act. Posts nothing."));
    modes[1].set_tooltip_text(Some("Acts inside one app through accessibility. Your pointer never moves."));
    modes[2].set_tooltip_text(Some("Uses the real mouse and keyboard. Move to take over; Esc twice stops."));
    for m in &modes {
        mode_row.append(m);
    }
    root.append(&mode_row);
    let mode_note = label("", &["ff-caption"]);
    mode_note.set_visible(false);
    root.append(&mode_note);
    let target_row = hbox(6);
    target_row.append(&label("App:", &["ff-caption"]));
    let target = gtk::Entry::builder().placeholder_text("app to work in, e.g. gedit").hexpand(true).build();
    target_row.append(&target);
    target_row.set_visible(false);
    root.append(&target_row);

    let confirm_box = vbox(6);
    confirm_box.add_css_class("ff-confirm");
    let confirm_text = label("", &[]);
    let confirm_count = label("", &["ff-caption"]);
    let confirm_buttons = hbox(6);
    let deny = gtk::Button::with_label("Deny");
    let approve = gtk::Button::with_label("Approve");
    approve.add_css_class("suggested-action");
    deny.set_hexpand(true);
    approve.set_hexpand(true);
    confirm_buttons.append(&deny);
    confirm_buttons.append(&approve);
    confirm_box.append(&confirm_text);
    confirm_box.append(&confirm_count);
    confirm_box.append(&confirm_buttons);
    confirm_box.set_visible(false);
    root.append(&confirm_box);

    let task_box = vbox(4);
    task_box.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    let task_head = hbox(6);
    let task_title = label("", &["ff-title"]);
    task_title.set_hexpand(true);
    let task_state = label("", &["ff-caption"]);
    task_head.append(&task_title);
    task_head.append(&task_state);
    task_box.append(&task_head);
    let steps = vbox(2);
    let scroller = gtk::ScrolledWindow::builder().hscrollbar_policy(gtk::PolicyType::Never).min_content_height(60).max_content_height(220).propagate_natural_height(true).child(&steps).build();
    task_box.append(&scroller);
    let stop = gtk::Button::with_label("Stop");
    stop.add_css_class("destructive-action");
    stop.set_halign(gtk::Align::End);
    task_box.append(&stop);
    task_box.set_visible(false);
    root.append(&task_box);

    let say_box = hbox(6);
    say_box.add_css_class("ff-say");
    let say = label("", &[]);
    say.set_hexpand(true);
    say.set_selectable(true);
    let hush = gtk::Button::from_icon_name("audio-volume-muted-symbolic");
    hush.set_tooltip_text(Some("Stop speaking (Esc)"));
    hush.add_css_class("flat");
    hush.set_valign(gtk::Align::Start);
    say_box.append(&say);
    say_box.append(&hush);
    say_box.set_visible(false);
    root.append(&say_box);

    let note = label("", &["ff-caption"]);
    note.set_selectable(true);
    note.set_visible(false);
    root.append(&note);

    root.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    let footer = hbox(6);
    let esc = label("Esc twice stops everything", &["ff-caption"]);
    esc.set_hexpand(true);
    let quit = gtk::Button::with_label("Quit");
    quit.add_css_class("flat");
    footer.append(&esc);
    footer.append(&quit);
    root.append(&footer);

    window.set_child(Some(&root));
    Popover {
        window,
        dot,
        status,
        settings_btn,
        problem_box,
        problem,
        retry,
        mic,
        ask,
        hint,
        modes,
        mode_note,
        target_row,
        target,
        task_box,
        task_title,
        task_state,
        steps,
        stop,
        say_box,
        say,
        hush,
        confirm_box,
        confirm_text,
        confirm_count,
        approve,
        deny,
        note,
        quit,
    }
}

impl Popover {
    pub fn set_dot(&self, class: &str) {
        for c in ["offline", "idle", "listening", "acting", "attention"] {
            self.dot.remove_css_class(c);
        }
        self.dot.add_css_class(class);
    }

    pub fn set_note(&self, text: &str) {
        self.note.set_text(text);
        self.note.set_visible(!text.is_empty());
    }

    pub fn set_problem(&self, text: Option<&str>) {
        self.problem.set_text(text.unwrap_or(""));
        self.problem_box.set_visible(text.is_some());
    }

    pub fn set_steps(&self, steps: &[String]) {
        while let Some(c) = self.steps.first_child() {
            self.steps.remove(&c);
        }
        for s in steps.iter().rev().take(40).rev() {
            self.steps.append(&label(s, &["ff-step"]));
        }
    }
}

/// Provider, model and key: in Settings and in onboarding.
pub struct ModelPicker {
    pub root: gtk::Box,
    pub provider: gtk::DropDown,
    pub model: gtk::Entry,
    pub key_row: gtk::Box,
    pub key: gtk::PasswordEntry,
    pub save_key: gtk::Button,
    pub key_status: gtk::Label,
    pub hint: gtk::Label,
}

pub fn model_picker(s: &Settings) -> ModelPicker {
    let root = vbox(8);
    let names: Vec<&str> = PROVIDERS.iter().map(|p| p.name).collect();
    let provider = gtk::DropDown::from_strings(&names);
    let (vendor, model_name) = split_spec(&s.provider).unwrap_or(("fake", "demo"));
    let idx = PROVIDERS.iter().position(|p| p.vendor == vendor).unwrap_or(PROVIDERS.len() - 1);
    provider.set_selected(idx as u32);
    let row = hbox(8);
    row.append(&label("Model", &[]));
    provider.set_hexpand(true);
    row.append(&provider);
    root.append(&row);
    let model = gtk::Entry::builder().text(model_name).placeholder_text("model name").build();
    root.append(&model);
    let hint = label(PROVIDERS[idx].hint, &["ff-caption"]);
    root.append(&hint);
    let key_row = hbox(6);
    let key = gtk::PasswordEntry::builder().show_peek_icon(true).placeholder_text("Paste the API key").hexpand(true).build();
    let save_key = gtk::Button::with_label("Save key");
    key_row.append(&key);
    key_row.append(&save_key);
    root.append(&key_row);
    let key_status = label("", &["ff-caption"]);
    root.append(&key_status);
    key_row.set_visible(PROVIDERS[idx].key_env.is_some());
    ModelPicker { root, provider, model, key_row, key, save_key, key_status, hint }
}

impl ModelPicker {
    pub fn spec(&self) -> String {
        let p = &PROVIDERS[(self.provider.selected() as usize).min(PROVIDERS.len() - 1)];
        let model = self.model.text();
        let model = model.trim();
        format!("{}:{}", p.vendor, if model.is_empty() { p.default_model } else { model })
    }

    pub fn key_env(&self) -> Option<&'static str> {
        PROVIDERS[(self.provider.selected() as usize).min(PROVIDERS.len() - 1)].key_env
    }

    /// Provider changed: default model, hint, key row.
    pub fn on_provider_changed(&self) {
        let p = &PROVIDERS[(self.provider.selected() as usize).min(PROVIDERS.len() - 1)];
        self.model.set_text(p.default_model);
        self.hint.set_text(p.hint);
        self.key_row.set_visible(p.key_env.is_some());
        self.key_status.set_text("");
    }
}

pub struct SettingsWin {
    pub window: gtk::Window,
    pub picker: ModelPicker,
    pub auto_brain: gtk::CheckButton,
    pub start_login: gtk::CheckButton,
    pub allow_drive: gtk::CheckButton,
    pub speak: gtk::CheckButton,
    pub brain_url: gtk::Entry,
    pub shortcut: gtk::Label,
    pub save: gtk::Button,
    pub status: gtk::Label,
}

pub fn settings_window(app: &gtk::Application, s: &Settings) -> SettingsWin {
    let window = gtk::Window::builder().application(app).title("Freefall Settings").default_width(460).build();
    window.set_hide_on_close(true);
    let root = vbox(10);
    for m in [12, 12] {
        root.set_margin_top(m);
        root.set_margin_bottom(m);
    }
    root.set_margin_start(16);
    root.set_margin_end(16);
    root.append(&label("Model", &["ff-title"]));
    let picker = model_picker(s);
    root.append(&picker.root);
    root.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    root.append(&label("Brain", &["ff-title"]));
    let auto_brain = gtk::CheckButton::with_label("Start the brain automatically (freefall serve)");
    auto_brain.set_active(s.auto_brain);
    root.append(&auto_brain);
    let brain_url = gtk::Entry::builder().text(&s.brain_url).build();
    root.append(&brain_url);
    root.append(&label("Keys saved here go only to a brain this app starts, through its environment.", &["ff-caption"]));
    root.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
    root.append(&label("General", &["ff-title"]));
    let allow_drive = gtk::CheckButton::with_label("Allow Drive mode (real mouse and keyboard)");
    allow_drive.set_active(s.allow_drive);
    let speak = gtk::CheckButton::with_label("Speak replies");
    speak.set_active(s.speak);
    let start_login = gtk::CheckButton::with_label("Start at login");
    start_login.set_active(s.start_at_login);
    root.append(&allow_drive);
    root.append(&speak);
    root.append(&start_login);
    root.append(&label("Shortcuts", &["ff-title"]));
    let shortcut = label("Talk: hold Ctrl+Space. Stop: Esc twice.", &["ff-caption"]);
    root.append(&shortcut);
    let bottom = hbox(8);
    let status = label("", &["ff-caption"]);
    status.set_hexpand(true);
    let save = gtk::Button::with_label("Save");
    save.add_css_class("suggested-action");
    bottom.append(&status);
    bottom.append(&save);
    root.append(&bottom);
    window.set_child(Some(&root));
    SettingsWin { window, picker, auto_brain, start_login, allow_drive, speak, brain_url, shortcut, save, status }
}

pub const DISCLOSURE: &str = "What leaves this computer\n\n\
• Screen frames (JPEG) and what you type or say go to the Freefall brain on this computer (127.0.0.1).\n\
• The brain sends them to the model you picked. With a cloud model (OpenRouter, OpenAI, Anthropic, Gemini) that vendor receives your screen and request; with Local (Ollama) or Demo, nothing leaves.\n\
• Push to talk audio is transcribed by the brain (OpenAI speech to text when an OpenAI key is saved).\n\
• In Background mode only the one app you name is read through accessibility. Password fields are never read.\n\
• Your key stays in the Secret Service keyring and is handed only to the brain process this app starts.\n\
• Esc twice stops everything. Dry-run, the default, posts no input at all.";

pub struct Onboarding {
    pub window: gtk::Window,
    pub stack: gtk::Stack,
    pub checks: gtk::Box,
    pub recheck: gtk::Button,
    pub enable_a11y: gtk::Button,
    pub picker: ModelPicker,
    pub try_text: gtk::Entry,
    pub try_btn: gtk::Button,
    pub try_out: gtk::Label,
    pub back: gtk::Button,
    pub next: gtk::Button,
    pub step: gtk::Label,
}

pub const PAGES: [&str; 5] = ["welcome", "checks", "model", "disclosure", "dryrun"];

pub fn onboarding(app: &gtk::Application, s: &Settings) -> Onboarding {
    let window = gtk::Window::builder().application(app).title("Welcome to Freefall").default_width(520).default_height(480).build();
    let root = vbox(10);
    root.set_margin_top(16);
    root.set_margin_bottom(12);
    root.set_margin_start(18);
    root.set_margin_end(18);
    let stack = gtk::Stack::new();
    stack.set_vexpand(true);
    stack.set_transition_type(gtk::StackTransitionType::SlideLeftRight);

    let welcome = vbox(10);
    welcome.append(&label("Freefall", &["ff-title"]));
    welcome.append(&label(
        "Ask in words, by voice or typing, and Freefall works in your apps: it watches the screen, plans, and acts. \
         It starts in Dry-run: it shows where it would act and touches nothing.",
        &[],
    ));
    welcome.append(&label("Hold Ctrl+Space to talk from any app. Press Esc twice to stop everything.", &["ff-caption"]));
    stack.add_named(&welcome, Some(PAGES[0]));

    let checks_page = vbox(10);
    checks_page.append(&label("Check this computer", &["ff-title"]));
    let checks = vbox(8);
    checks.append(&label("Checking…", &["ff-caption"]));
    checks_page.append(&checks);
    let row = hbox(8);
    let recheck = gtk::Button::with_label("Check again");
    let enable_a11y = gtk::Button::with_label("Turn on accessibility");
    row.append(&recheck);
    row.append(&enable_a11y);
    checks_page.append(&row);
    stack.add_named(&checks_page, Some(PAGES[1]));

    let model_page = vbox(10);
    model_page.append(&label("Pick a model", &["ff-title"]));
    let picker = model_picker(s);
    model_page.append(&picker.root);
    model_page.append(&label("Or pick Demo for a first look: no key, no network.", &["ff-caption"]));
    stack.add_named(&model_page, Some(PAGES[2]));

    let disc = vbox(10);
    disc.append(&label(DISCLOSURE, &[]));
    stack.add_named(&disc, Some(PAGES[3]));

    let dry = vbox(10);
    dry.append(&label("Try a dry run", &["ff-title"]));
    dry.append(&label("Freefall plans the steps and shows where it would act. Nothing is clicked or typed.", &["ff-caption"]));
    let try_row = hbox(6);
    let try_text = gtk::Entry::builder().text("scroll down").hexpand(true).build();
    let try_btn = gtk::Button::with_label("Try it");
    try_btn.add_css_class("suggested-action");
    try_row.append(&try_text);
    try_row.append(&try_btn);
    dry.append(&try_row);
    let try_out = label("", &[]);
    try_out.set_selectable(true);
    dry.append(&try_out);
    stack.add_named(&dry, Some(PAGES[4]));

    root.append(&stack);
    let nav = hbox(8);
    let step = label("", &["ff-caption"]);
    step.set_hexpand(true);
    let back = gtk::Button::with_label("Back");
    let next = gtk::Button::with_label("Next");
    next.add_css_class("suggested-action");
    nav.append(&step);
    nav.append(&back);
    nav.append(&next);
    root.append(&nav);
    window.set_child(Some(&root));
    Onboarding { window, stack, checks, recheck, enable_a11y, picker, try_text, try_btn, try_out, back, next, step }
}

impl Onboarding {
    pub fn page(&self) -> usize {
        let name = self.stack.visible_child_name().map(|n| n.to_string()).unwrap_or_default();
        PAGES.iter().position(|p| *p == name).unwrap_or(0)
    }

    pub fn go(&self, i: usize) {
        let i = i.min(PAGES.len() - 1);
        self.stack.set_visible_child_name(PAGES[i]);
        self.step.set_text(&format!("Step {} of {}", i + 1, PAGES.len()));
        self.back.set_sensitive(i > 0);
        self.next.set_label(if i + 1 == PAGES.len() { "Finish" } else { "Next" });
    }

    pub fn show_checks(&self, checks: &[crate::checks::Check]) {
        while let Some(c) = self.checks.first_child() {
            self.checks.remove(&c);
        }
        for c in checks {
            let row = hbox(8);
            let (mark, class) = match c.ok {
                Some(true) => ("✓", "ff-check-ok"),
                Some(false) => ("✗", "ff-check-bad"),
                None => ("?", "ff-check-unknown"),
            };
            let m = label(mark, &[class]);
            m.set_valign(gtk::Align::Start);
            row.append(&m);
            let col = vbox(2);
            col.append(&label(c.name, &["ff-title"]));
            col.append(&label(&c.detail, &[]));
            if let Some(fix) = &c.fix {
                let f = label(fix, &["ff-caption"]);
                f.set_selectable(true);
                col.append(&f);
            }
            col.set_hexpand(true);
            row.append(&col);
            self.checks.append(&row);
        }
    }
}
