//! The Settings window, laid out like the macOS app's: a sidebar of tabs
//! with coloured icons, and grouped forms (a caption over a rounded card of
//! rows). Only what Windows supports today is offered; what isn't says so.

use super::draw::{Align, Glyph, Hit, Measure, Op, Rect, Scene, Setting};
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
}

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct View {
    pub tab: usize,
    pub hover: Option<Hit>,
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
    Status(&'a str, Rgba, Option<Hit>),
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
            Trailing::Status(t, ..) => ms.width(t, Font::BODY).ceil() + 70.0,
            Trailing::None => 0.0,
        };
        let lx = self.x + 12.0;
        let lw = self.w - 24.0 - tw_trailing - 12.0;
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
            Trailing::Status(t, dot, retry) => {
                let mut x = right;
                if let Some(h) = retry {
                    let w = ms.width("Retry", Font::CALLOUT).ceil() + 2.0;
                    let rr = Rect::new(x - w, r.y, w, r.h);
                    sub.text(
                        rr,
                        "Retry",
                        Font::CALLOUT,
                        if self.v.hover == Some(h) { p.ink } else { p.ink2 },
                        Align::Trailing,
                    );
                    sub.hit_area(rr.inset(-4.0, 8.0), h);
                    x -= w + 12.0;
                }
                let w = ms.width(t, Font::BODY).ceil() + 2.0;
                sub.text(Rect::new(x - w, r.y, w, r.h), t, Font::BODY, p.ink2, Align::Trailing);
                sub.circle(x - w - 8.0, cy, 3.0, Some(dot), None);
            }
        }
        self.s.ops.extend(ops);
        self.s.ops.extend(sub.ops);
        self.s.hits.extend(sub.hits);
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
            section!("Setup", {
                f.row(
                    "First-run card",
                    Some("Shows again what is shared and asks before the next task."),
                    Trailing::Button("Show again", Hit::ResetConsent),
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
                f.row(
                    &settings.brain,
                    None,
                    Trailing::Status(word, dot, (model.status == Status::Unreachable).then_some(Hit::Retry)),
                );
                f.row(
                    "Start the brain automatically",
                    Some("When nothing answers at the brain URL, Freefall starts the one installed with it."),
                    Trailing::Switch(settings.start_brain, Some(Setting::StartBrain)),
                );
            });
            f.note("On Windows the brain reads its model and key from its own environment: FREEFALL_PROVIDER and the provider's key (for example ANTHROPIC_API_KEY). Picking a model here comes in a later version.");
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
        }
    }

    #[test]
    fn every_tab_lays_out() {
        let m = Model::new("Ctrl+Space", true, Vec::new());
        for (tab, name) in TABS.iter().enumerate() {
            let v = View { tab, hover: None };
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
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::ResetConsent));
        // Drive's switch is drawn but does nothing.
        let v = View { tab: 2, hover: None };
        let s = layout(&Settings::default(), &m, &facts(), &v, &Palette::dark(), &Estimate);
        assert!(!s.hits.iter().any(|(_, h)| matches!(h, Hit::Toggle(_))));
    }
}
