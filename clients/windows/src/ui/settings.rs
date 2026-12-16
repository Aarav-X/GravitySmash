//! The Settings window, laid out like the macOS app's: a sidebar of tabs
//! with coloured icons, and grouped forms (a caption over a rounded card of
//! rows). Only what Windows supports today is offered; what isn't says so.

use super::brain;
use super::draw::{Align, FieldId, Glyph, Hit, Input, Measure, Op, Rect, Scene, Setting};
use super::keycheck::Draft;
use super::model::{Model, Status};
use super::store::Settings;
use super::theme::{BuddyState, Font, Palette, Rgba, hex, radius};

pub const WIDTH: f32 = 680.0;
pub const HEIGHT: f32 = 500.0;
const SIDEBAR: f32 = 180.0;

pub const TABS: [&str; 6] = ["General", "Models", "Safety", "Shortcuts", "Privacy", "About"];

/// Everything the settings page shows besides the saved settings.
pub struct Facts<'a> {
    pub open_at_sign_in: bool,
    pub data_dir: &'a str,
    pub version: &'a str,
    /// Why the brain is not there, or that it is one the app did not start.
    pub brain_note: Option<&'a str>,
    pub key_saved: &'a dyn Fn(&str) -> bool,
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct View {
    pub tab: usize,
    pub hover: Option<Hit>,
    /// Settings > Models > API keys: which key (index in `brain::key_accounts`).
    pub key_account: usize,
    pub draft: Draft,
}

fn tab_icon(p: &Palette, i: usize) -> (Glyph, Rgba) {
    match i {
        0 => (Glyph::Gear, hex(0x8E8E93, 1.0)),
        1 => (Glyph::Keyboard, p.sky),
        2 => (Glyph::Square, p.hold),
        3 => (Glyph::Keyboard, hex(0x8E8E93, 1.0)),
        4 => (Glyph::Check, p.landed),
        _ => (Glyph::Exclaim, hex(0x8E8E93, 1.0)),
    }
}

struct Form<'a> {
    s: &'a mut Scene,
    p: &'a Palette,
    ms: &'a dyn Measure,
    v: &'a View,
    x: f32,
    w: f32,
    y: f32,
    rows: Vec<Rect>,
    card_top: f32,
}

enum Trailing<'a> {
    None,
    Text(&'a str),
    Switch(bool, Option<Setting>),
    Button(&'a str, Hit),
    Keycap(&'a str),
    /// Several controls side by side, left to right.
    Controls(Vec<Ctl<'a>>),
}

enum Ctl<'a> {
    Field {
        id: FieldId,
        w: f32,
        secret: bool,
        mono: bool,
        placeholder: &'a str,
        value: &'a str,
    },
    /// A popup button: the choice and an up-down chevron.
    Popup {
        text: &'a str,
        w: f32,
        mono: bool,
        hit: Hit,
    },
    Button {
        text: &'a str,
        hit: Hit,
        enabled: bool,
    },
    Status {
        text: &'a str,
        dot: Rgba,
    },
    Link {
        text: &'a str,
        hit: Hit,
    },
}

impl Ctl<'_> {
    fn width(&self, ms: &dyn Measure) -> f32 {
        match self {
            Ctl::Field { w, .. } | Ctl::Popup { w, .. } => *w,
            Ctl::Button { text, .. } => ms.width(text, Font::ui(12.5, 500)).ceil() + 24.0,
            Ctl::Status { text, .. } => ms.width(text, Font::CAPTION).ceil() + 14.0,
            Ctl::Link { text, .. } => ms.width(text, Font::CALLOUT).ceil() + 2.0,
        }
    }
}

impl Form<'_> {
    fn section(&mut self, title: &str) {
        self.y += 6.0;
        self.s.text(
            Rect::new(self.x + 4.0, self.y, self.w, 16.0),
            title,
            Font::CAPTION,
            self.p.ink3,
            Align::Leading,
        );
        self.y += 20.0;
        self.card_top = self.y;
        self.rows.clear();
        // The card is drawn under its rows when the section ends.
    }

    fn row(&mut self, label: &str, note: Option<&str>, trailing: Trailing) {
        let (p, ms) = (self.p, self.ms);
        let tw_trailing = match &trailing {
            Trailing::Switch(..) => 40.0,
            Trailing::Text(t) => ms.width(t, Font::BODY).ceil() + 2.0,
            Trailing::Button(t, _) => ms.width(t, Font::ui(12.5, 500)).ceil() + 24.0,
            Trailing::Keycap(t) => ms.width(t, Font::MONO).ceil() + 12.0,
            Trailing::Controls(cs) => cs.iter().map(|c| c.width(ms)).sum::<f32>() + 8.0 * (cs.len().max(1) - 1) as f32,
            Trailing::None => 0.0,
        };
        let lx = self.x + 12.0;
        let lw = (self.w - 24.0 - tw_trailing - 12.0).max(0.0);
        let nh = note.map(|n| ms.height(n, Font::CALLOUT, lw).ceil()).unwrap_or(0.0);
        let h = (10.0 + 17.0 + if nh > 0.0 { 2.0 + nh } else { 0.0 } + 10.0).max(40.0);
        let r = Rect::new(self.x, self.y, self.w, h);
        let top = if note.is_some() { self.y + 10.0 } else { self.y };
        let lh = if note.is_some() { 17.0 } else { h };
        // Labels go on after the card is filled: record and draw now on a
        // separate list so they end up above it.
        let mut ops = Vec::new();
        ops.push(Op::Text {
            rect: Rect::new(lx, top, lw, lh),
            text: label.to_string(),
            font: Font::BODY,
            color: p.ink,
            align: Align::Leading,
            wrap: false,
        });
        if let Some(n) = note {
            ops.push(Op::Text {
                rect: Rect::new(lx, top + 19.0, lw, nh),
                text: n.to_string(),
                font: Font::CALLOUT,
                color: p.ink2,
                align: Align::Leading,
                wrap: true,
            });
        }
        let right = self.x + self.w - 12.0;
        let cy = r.mid_y();
        let mut sub = Scene::default();
        match trailing {
            Trailing::None => {}
            Trailing::Text(t) => sub.text(
                Rect::new(right - tw_trailing, r.y, tw_trailing, h),
                t,
                Font::BODY,
                p.ink2,
                Align::Trailing,
            ),
            Trailing::Switch(on, setting) => {
                // The Mac app's Canopy switch: 32 x 19 capsule, white knob.
                let track = Rect::new(right - 32.0, cy - 9.5, 32.0, 19.0);
                let enabled = setting.is_some();
                let fill = if on { p.canopy } else { p.ink.opacity(0.12) };
                sub.fill(track, 9.5, if enabled { fill } else { fill.opacity(0.45) });
                let kx = if on { track.right() - 9.5 } else { track.x + 9.5 };
                sub.push(Op::Shadow {
                    rect: Rect::new(kx - 8.5, cy - 8.5, 17.0, 17.0),
                    radius: 8.5,
                    color: Rgba::BLACK.opacity(0.2),
                    blur: 1.0,
                    dy: 0.5,
                });
                sub.circle(kx, cy, 8.5, Some(Rgba::WHITE), None);
                if let Some(st) = setting {
                    sub.hit_area(r, Hit::Toggle(st));
                }
            }
            Trailing::Button(t, hit) => {
                let b = Rect::new(right - tw_trailing, cy - 14.0, tw_trailing, 28.0);
                sub.fill(
                    b,
                    radius::BUTTON,
                    if self.v.hover == Some(hit) {
                        p.surface_sunken
                    } else {
                        p.surface
                    },
                );
                sub.stroke(b.inset(0.25, 0.25), radius::BUTTON, p.hairline_strong, 0.5);
                sub.text(b, t, Font::ui(12.5, 500), p.ink, Align::Center);
                sub.hit_area(b, hit);
            }
            Trailing::Keycap(t) => {
                let k = Rect::new(right - tw_trailing, cy - 10.0, tw_trailing, 20.0);
                sub.fill(k, radius::KEYCAP, p.surface);
                sub.stroke(k.inset(0.25, 0.25), radius::KEYCAP, p.hairline_strong, 0.5);
                sub.text(k, t, Font::MONO, p.ink2, Align::Center);
            }
            Trailing::Controls(cs) => {
                let mut x = right - tw_trailing;
                for c in cs {
                    let w = c.width(ms);
                    match c {
                        Ctl::Field {
                            id,
                            secret,
                            mono,
                            placeholder,
                            value,
                            ..
                        } => {
                            let f = Rect::new(x, cy - 12.0, w, 24.0);
                            sub.fill(f, 5.0, p.surface);
                            sub.stroke(f.inset(0.25, 0.25), 5.0, p.hairline_strong, 0.5);
                            sub.hit_area(f, Hit::Input(id));
                            sub.inputs.push(Input {
                                id,
                                rect: f,
                                secret,
                                mono,
                                placeholder: placeholder.to_string(),
                                value: value.to_string(),
                            });
                        }
                        Ctl::Popup { text, mono, hit, .. } => {
                            let b = Rect::new(x, cy - 12.0, w, 24.0);
                            let hover = self.v.hover == Some(hit);
                            sub.fill(b, radius::BUTTON, if hover { p.surface_sunken } else { p.surface });
                            sub.stroke(b.inset(0.25, 0.25), radius::BUTTON, p.hairline_strong, 0.5);
                            let font = if mono { Font::MONO } else { Font::BODY };
                            sub.text(
                                Rect::new(b.x + 9.0, b.y, b.w - 30.0, b.h),
                                text,
                                font,
                                p.ink,
                                Align::Leading,
                            );
                            sub.glyph(Glyph::Updown, b.right() - 12.0, cy, 9.0, p.ink2);
                            sub.hit_area(b, hit);
                        }
                        Ctl::Button { text, hit, enabled } => {
                            let b = Rect::new(x, cy - 14.0, w, 28.0);
                            let a = if enabled { 1.0 } else { 0.45 };
                            let fill = if enabled && self.v.hover == Some(hit) {
                                p.surface_sunken
                            } else {
                                p.surface
                            };
                            sub.fill(b, radius::BUTTON, fill);
                            sub.stroke(b.inset(0.25, 0.25), radius::BUTTON, p.hairline_strong, 0.5);
                            sub.text(b, text, Font::ui(12.5, 500), p.ink.opacity(a), Align::Center);
                            if enabled {
                                sub.hit_area(b, hit);
                            }
                        }
                        Ctl::Status { text, dot } => {
                            sub.circle(x + 3.0, cy, 3.0, Some(dot), None);
                            sub.text(
                                Rect::new(x + 11.0, r.y, w - 11.0, r.h),
                                text,
                                Font::CAPTION,
                                p.ink2,
                                Align::Leading,
                            );
                        }
                        Ctl::Link { text, hit } => {
                            let rr = Rect::new(x, r.y, w, r.h);
                            sub.text(
                                rr,
                                text,
                                Font::CALLOUT,
                                if self.v.hover == Some(hit) { p.ink } else { p.ink2 },
                                Align::Leading,
                            );
                            sub.hit_area(rr.inset(-4.0, 8.0), hit);
                        }
                    }
                    x += w + 8.0;
                }
            }
        }
        self.s.ops.extend(ops);
        self.s.ops.extend(sub.ops);
        self.s.hits.extend(sub.hits);
        self.s.inputs.extend(sub.inputs);
        self.rows.push(r);
        self.y += h;
    }

    fn note(&mut self, text: &str) {
        let h = self.ms.height(text, Font::CALLOUT, self.w - 8.0).ceil();
        self.s.wrapped(
            Rect::new(self.x + 4.0, self.y + 6.0, self.w - 8.0, h),
            text,
            Font::CALLOUT,
            self.p.ink2,
        );
        self.y += h + 6.0;
    }

    /// Fill the card under the rows of the section just written.
    fn end(&mut self, first_op: usize) {
        if self.rows.is_empty() {
            return;
        }
        let card = Rect::new(self.x, self.card_top, self.w, self.rows.iter().map(|r| r.h).sum());
        let mut under = vec![Op::RoundRect {
            rect: card,
            radius: radius::CARD,
            fill: Some(super::draw::Paint::Solid(self.p.surface)),
            stroke: Some((self.p.hairline, 0.5)),
        }];
        for r in &self.rows[1..] {
            under.push(Op::Line {
                from: (r.x + 12.0, r.y),
                to: (r.right() - 12.0, r.y),
                color: self.p.hairline,
                width: 1.0,
            });
        }
        self.s.ops.splice(first_op..first_op, under);
        self.y += 14.0;
    }
}

pub fn layout(settings: &Settings, model: &Model, facts: &Facts, v: &View, p: &Palette, ms: &dyn Measure) -> Scene {
    let mut s = Scene {
        width: WIDTH,
        height: HEIGHT,
        ..Scene::default()
    };
    s.fill(Rect::new(0.0, 0.0, WIDTH, HEIGHT), 0.0, p.surface_sunken);
    // Sidebar.
    s.fill(Rect::new(0.0, 0.0, SIDEBAR, HEIGHT), 0.0, p.surface);
    s.push(Op::Line {
        from: (SIDEBAR, 0.0),
        to: (SIDEBAR, HEIGHT),
        color: p.hairline,
        width: 1.0,
    });
    for (i, name) in TABS.iter().enumerate() {
        let r = Rect::new(10.0, 12.0 + i as f32 * 32.0, SIDEBAR - 20.0, 28.0);
        if v.tab == i {
            s.fill(r, 6.0, p.canopy.opacity(0.14));
        } else if v.hover == Some(Hit::Tab(i)) {
            s.fill(r, 6.0, p.ink.opacity(0.05));
        }
        let (g, c) = tab_icon(p, i);
        let icon = Rect::new(r.x + 6.0, r.mid_y() - 10.0, 20.0, 20.0);
        s.fill(icon, 5.0, c);
        s.glyph(g, icon.mid_x(), icon.mid_y(), 12.0, Rgba::WHITE);
        s.text(
            Rect::new(r.x + 34.0, r.y, r.w - 40.0, r.h),
            *name,
            Font::ui(13.0, if v.tab == i { 600 } else { 400 }),
            p.ink,
            Align::Leading,
        );
        s.hit_area(r, Hit::Tab(i));
    }
    let x = SIDEBAR + 24.0;
    let w = WIDTH - x - 24.0;
    s.text(
        Rect::new(x, 14.0, w, 24.0),
        TABS[v.tab.min(TABS.len() - 1)],
        Font::TITLE,
        p.ink,
        Align::Leading,
    );
    let mut f = Form {
        s: &mut s,
        p,
        ms,
        v,
        x,
        w,
        y: 48.0,
        rows: Vec::new(),
        card_top: 48.0,
    };
    macro_rules! section {
        ($title:expr, $body:block) => {{
            f.section($title);
            let first = f.s.ops.len();
            $body
            f.end(first);
        }};
    }
    match v.tab {
        0 => {
            section!("Behaviour", {
                f.row(
                    "Show the companion",
                    Some("The Drop beside your pointer, with what Freefall is doing."),
                    Trailing::Switch(settings.show_companion, Some(Setting::Companion)),
                );
                f.row(
                    "Follow my pointer when idle",
                    None,
                    Trailing::Switch(settings.follow_pointer, Some(Setting::FollowPointer)),
                );
            });
            section!("Startup", {
                f.row(
                    "Open Freefall at sign-in",
                    None,
                    Trailing::Switch(facts.open_at_sign_in, Some(Setting::OpenAtSignIn)),
                );
            });
            section!("Language", {
                f.row(
                    "Interface language",
                    None,
                    Trailing::Controls(vec![Ctl::Popup {
                        text: settings.language.name(),
                        w: 116.0,
                        mono: false,
                        hit: Hit::PickLanguage,
                    }]),
                );
            });
            section!("Setup", {
                f.row(
                    "Onboarding",
                    Some("Opens the first-run setup from the start. Your settings and consent stay."),
                    Trailing::Button("Run onboarding again", Hit::RunOnboarding),
                );
            });
        }
        1 => {
            let (word, dot) = match model.status {
                Status::Connected => ("Connected", p.landed),
                Status::Connecting => ("Connecting", p.hold),
                Status::Unreachable => ("Not reachable", p.cutaway),
                Status::Off => ("Not connected", p.ink3),
            };
            section!("Brain", {
                let mut controls = vec![
                    Ctl::Status { text: word, dot },
                    Ctl::Field {
                        id: FieldId::BrainUrl,
                        w: 230.0,
                        secret: false,
                        mono: true,
                        placeholder: "ws://127.0.0.1:8765/v1/session",
                        value: &settings.brain,
                    },
                ];
                if model.status == Status::Unreachable {
                    controls.push(Ctl::Link {
                        text: "Retry",
                        hit: Hit::Retry,
                    });
                }
                f.row("Brain", None, Trailing::Controls(controls));
                f.row(
                    "Start the brain automatically",
                    Some("When nothing answers at a local brain URL, Freefall starts one with your model and keys."),
                    Trailing::Switch(settings.start_brain, Some(Setting::StartBrain)),
                );
                f.row(
                    "Provider and model",
                    None,
                    Trailing::Controls(vec![
                        Ctl::Popup {
                            text: brain::provider(&settings.provider).name,
                            w: 116.0,
                            mono: false,
                            hit: Hit::PickProvider,
                        },
                        Ctl::Field {
                            id: FieldId::Model,
                            w: 150.0,
                            secret: false,
                            mono: true,
                            placeholder: brain::provider(&settings.provider).default_model,
                            value: &settings.model,
                        },
                    ]),
                );
            });
            if let Some(note) = facts.brain_note {
                f.y -= 8.0;
                f.note(note);
                f.y += 12.0;
            }
            if brain::provider(&settings.provider).scripted() {
                f.y -= 8.0;
                f.note(super::choice::DEMO_NOTICE);
                f.y += 12.0;
            }
            let accounts = brain::key_accounts();
            let account = accounts[v.key_account.min(accounts.len() - 1)];
            section!("API keys", {
                f.row(
                    "Key",
                    None,
                    Trailing::Controls(vec![Ctl::Popup {
                        text: account,
                        w: 200.0,
                        mono: true,
                        hit: Hit::PickKeyAccount,
                    }]),
                );
                if (facts.key_saved)(account) && !v.draft.replacing {
                    f.row(
                        "Saved in Credential Manager",
                        None,
                        Trailing::Button("Replace", Hit::ReplaceKey),
                    );
                } else {
                    f.row(
                        "",
                        None,
                        Trailing::Controls(vec![
                            Ctl::Field {
                                id: FieldId::Key,
                                w: f.w - 24.0 - 80.0,
                                secret: true,
                                mono: false,
                                placeholder: "Paste the key",
                                value: "",
                            },
                            Ctl::Button {
                                text: "Save",
                                hit: Hit::SaveKey,
                                enabled: v.draft.can_save(),
                            },
                        ]),
                    );
                }
                if v.draft.save_failed {
                    f.row("Could not save to Credential Manager. Try again.", None, Trailing::None);
                }
            });
            f.y -= 8.0;
            f.note("Keys stay in Windows Credential Manager. Freefall hands the selected model's key (and the OpenAI key, for the safety check) only to the brain it starts on this PC, as that process's environment: never over the network, never to files or logs. Saving a key or changing the model restarts that brain. A brain you start yourself, or a remote one, uses its own environment.");
        }
        2 => {
            section!("Safety", {
                f.row("Stop", None, Trailing::Text("Esc twice, always on"));
                f.row("Confirmations", Some("Freefall declines anything the brain asks to confirm (send, delete, pay, password) until confirmation pills come to Windows."), Trailing::None);
                f.row(
                    "Allow Drive mode",
                    Some("Not on Windows yet: Drive needs its consent screen and a test on a real desktop first."),
                    Trailing::Switch(false, None),
                );
            });
        }
        3 => {
            section!("Keys", {
                f.row("Open Freefall", None, Trailing::Keycap(&model.hotkey));
                f.row("Stop everything", None, Trailing::Keycap("Esc Esc"));
            });
            f.note("Esc twice always stops everything and cannot be changed. Where an input method uses Ctrl+Space, Freefall takes Ctrl+Alt+Space instead.");
        }
        4 => {
            section!("What leaves your PC", {
                f.row(
                    "Dry-run and Guide",
                    Some("Your screen and the text of the app you're in, each time you ask."),
                    Trailing::None,
                );
                f.row(
                    "Background",
                    Some("Only the app you were in when you opened Freefall (Private mode)."),
                    Trailing::None,
                );
                f.row(
                    "Freefall's own windows",
                    Some("The popover and the companion are never in the pictures."),
                    Trailing::None,
                );
            });
            section!("On this PC", {
                f.row(
                    facts.data_dir,
                    Some("Settings and history."),
                    Trailing::Button("Open folder", Hit::OpenData),
                );
                f.row("History", None, Trailing::Button("Clear history", Hit::ClearHistory));
            });
        }
        _ => {
            f.y += 10.0;
            let cx = f.x + f.w / 2.0;
            f.s.push(Op::Drop {
                x: cx - 22.0,
                y: f.y,
                size: 48.0,
                state: BuddyState::Idle,
                shimmer: None,
            });
            f.y += 60.0;
            f.s.text(
                Rect::new(f.x, f.y, f.w, 24.0),
                "Freefall",
                Font::TITLE,
                p.ink,
                Align::Center,
            );
            f.y += 24.0;
            f.s.text(
                Rect::new(f.x, f.y, f.w, 18.0),
                facts.version,
                Font::CALLOUT,
                p.ink2,
                Align::Center,
            );
            f.y += 30.0;
            f.note("Freefall sees your screen and works in your apps when you ask. Open source, MIT licensed.");
        }
    }
    s
}

#[cfg(test)]
mod tests {
    use super::super::draw::Estimate;
    use super::*;

    fn facts() -> Facts<'static> {
        Facts {
            open_at_sign_in: false,
            data_dir: "C:\\Users\\me\\AppData\\Roaming\\Freefall",
            version: "Version 0.2.0",
            brain_note: None,
            key_saved: &|a| a == "OPENAI_API_KEY",
        }
    }

    #[test]
    fn every_tab_lays_out() {
        let m = Model::new("Ctrl+Space", true, Vec::new());
        for (tab, name) in TABS.iter().enumerate() {
            let v = View { tab, ..View::default() };
            let s = layout(&Settings::default(), &m, &facts(), &v, &Palette::light(), &Estimate);
            assert!(s.texts().contains(name));
            assert_eq!(
                s.hits.iter().filter(|(_, h)| matches!(h, Hit::Tab(_))).count(),
                TABS.len()
            );
        }
    }

    #[test]
    fn switches_and_buttons_are_clickable() {
        let m = Model::new("Ctrl+Space", true, Vec::new());
        let s = layout(
            &Settings::default(),
            &m,
            &facts(),
            &View::default(),
            &Palette::dark(),
            &Estimate,
        );
        let r = s
            .hits
            .iter()
            .find(|(_, h)| *h == Hit::Toggle(Setting::Companion))
            .unwrap()
            .0;
        assert_eq!(
            s.hit(r.right() - 10.0, r.mid_y()),
            Some(Hit::Toggle(Setting::Companion))
        );
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::RunOnboarding));
        // Drive's switch is drawn but does nothing.
        let v = View {
            tab: 2,
            ..View::default()
        };
        let s = layout(&Settings::default(), &m, &facts(), &v, &Palette::dark(), &Estimate);
        assert!(!s.hits.iter().any(|(_, h)| matches!(h, Hit::Toggle(_))));
    }

    #[test]
    fn models_pick_a_provider_and_keep_keys() {
        let m = Model::new("Ctrl+Space", true, Vec::new());
        let mut v = View {
            tab: 1,
            ..View::default()
        };
        let s = layout(&Settings::default(), &m, &facts(), &v, &Palette::light(), &Estimate);
        let t = s.texts();
        assert!(t.contains(&"OpenAI"), "the provider popup");
        assert!(t.contains(&"OPENROUTER_API_KEY"), "the first key account");
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::PickProvider));
        assert!(
            s.inputs
                .iter()
                .any(|i| i.id == FieldId::BrainUrl && i.value.starts_with("ws://"))
        );
        assert!(
            s.inputs
                .iter()
                .any(|i| i.id == FieldId::Model && i.value == "gpt-6-luna")
        );
        assert!(s.inputs.iter().any(|i| i.id == FieldId::Key && i.secret));
        assert!(!s.hits.iter().any(|(_, h)| *h == Hit::SaveKey), "nothing typed yet");
        // The OpenAI key is saved: Replace instead of a field.
        v.key_account = brain::key_accounts()
            .iter()
            .position(|a| *a == "OPENAI_API_KEY")
            .unwrap();
        let s = layout(&Settings::default(), &m, &facts(), &v, &Palette::light(), &Estimate);
        assert!(s.texts().contains(&"Saved in Credential Manager"));
        assert!(s.inputs.iter().all(|i| i.id != FieldId::Key));
        for (r, _) in s.hits.iter().filter(|(_, h)| !matches!(h, Hit::Tab(_))) {
            assert!(r.right() <= WIDTH + 4.0 && r.x >= SIDEBAR, "{r:?}");
        }
    }
}
