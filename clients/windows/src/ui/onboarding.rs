//! The first-run window, as the macOS app's `OnboardingView`: the same
//! three steps (Agent, Permissions, Voice), then an optional practice run.
//! The Agent step has two pages: pick the agent, then what is sent and to
//! whom. Permissions lists what Windows can hold back (screen capture, the
//! microphone) next to acting in apps, which Windows does not gate; unlike
//! macOS it is always shown, so the steps read the same on both. Voice is
//! not on Windows yet: its page says so and points to typing.
//!
//! The order and the gates are [`Flow`], a pure state machine with the
//! macOS rules: Skip never passes the disclosure, nothing may be sent before
//! it is accepted for every company that would receive data, and Done needs
//! that consent. [`layout`] draws the pages in the macOS look (big type, few
//! colours, the sky band).

use freefall_client_core::protocol::Mode;

use super::brain;
use super::choice;
use super::draw::{Align, FieldId, Glyph, Hit, Input, Measure, Op, Paint, Rect, Scene, Setting};
use super::keycheck::{Draft, Phase, Verdict};
use super::theme::{Appearance, BuddyState, Font, Rgba, hex};

pub const WIDTH: f32 = 720.0;
pub const HEIGHT: f32 = 700.0;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Step {
    Agent,
    Share,
    Permissions,
    Voice,
    Practice,
}

impl Step {
    const ALL: [Step; 5] = [Step::Agent, Step::Share, Step::Permissions, Step::Voice, Step::Practice];

    pub fn name(self) -> &'static str {
        match self {
            Step::Agent => "Agent",
            Step::Share => "What is sent",
            Step::Permissions => "Permissions",
            Step::Voice => "Voice",
            Step::Practice => "Practice",
        }
    }

    /// Saved between launches: stable words, not positions.
    pub fn key(self) -> &'static str {
        match self {
            Step::Agent => "agent",
            Step::Share => "share",
            Step::Permissions => "permissions",
            Step::Voice => "voice",
            Step::Practice => "practice",
        }
    }

    pub fn from_key(k: &str) -> Option<Step> {
        Step::ALL.into_iter().find(|s| s.key() == k)
    }

    /// The step pill this page belongs to (`TABS`); the practice page has none.
    pub fn tab(self) -> Option<usize> {
        match self {
            Step::Agent | Step::Share => Some(0),
            Step::Permissions => Some(1),
            Step::Voice => Some(2),
            Step::Practice => None,
        }
    }

    /// Skip never moves past a gate.
    pub fn is_gate(self) -> bool {
        self == Step::Share || self == Step::Permissions
    }

    fn next(self) -> Option<Step> {
        Step::ALL.get(self as usize + 1).copied()
    }

    fn previous(self) -> Option<Step> {
        (self as usize).checked_sub(1).map(|i| Step::ALL[i])
    }
}

/// The three steps shown at the top of every page, as on macOS.
pub const TABS: [&str; 3] = ["Agent", "Permissions", "Voice"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Flow {
    pub step: Step,
    seen: Vec<Step>,
    pub finished: bool,
}

impl Default for Flow {
    fn default() -> Self {
        Flow {
            step: Step::Agent,
            seen: vec![Step::Agent],
            finished: false,
        }
    }
}

impl Flow {
    pub fn seen(&self, s: Step) -> bool {
        self.seen.contains(&s)
    }

    pub fn can_go_back(&self) -> bool {
        self.step != Step::Agent && !self.finished
    }

    /// Skip is offered on the agent page (it lands on the disclosure) and on
    /// Voice (it lands on the practice page). Never on a gate.
    pub fn can_skip(&self) -> bool {
        matches!(self.step, Step::Agent | Step::Voice) && !self.finished
    }

    /// `consent`: the accepted disclosure covers everyone who would receive data.
    pub fn can_continue(&self, consent: bool) -> bool {
        !self.finished
            && match self.step {
                Step::Share => consent,
                Step::Practice => self.can_finish(consent),
                _ => true,
            }
    }

    /// May anything be sent (a frame, a request to the model)? Only after
    /// the disclosure was shown and accepted for everyone.
    pub fn may_send(&self, consent: bool) -> bool {
        consent && self.seen(Step::Share) && self.step > Step::Share
    }

    /// Done needs the consent and the permissions page shown.
    pub fn can_finish(&self, consent: bool) -> bool {
        consent && self.seen(Step::Share) && self.seen(Step::Permissions)
    }

    pub fn can_enter(&self, s: Step, consent: bool) -> bool {
        s <= Step::Share || (consent && self.seen(Step::Share))
    }

    fn go(&mut self, s: Step) {
        self.step = s;
        if !self.seen.contains(&s) {
            self.seen.push(s);
        }
    }

    /// Continue; on the last page it finishes. False when refused.
    pub fn next(&mut self, consent: bool) -> bool {
        if !self.can_continue(consent) {
            return false;
        }
        let Some(n) = self.step.next() else {
            self.finished = true;
            return true;
        };
        if !self.can_enter(n, consent) {
            return false;
        }
        self.go(n);
        true
    }

    pub fn back(&mut self) -> bool {
        match self.step.previous().filter(|_| self.can_go_back()) {
            Some(p) => {
                self.go(p);
                true
            }
            None => false,
        }
    }

    /// Where Skip goes: the next gate, never past it.
    pub fn skip_target(&self) -> Option<Step> {
        if !self.can_skip() {
            return None;
        }
        Step::ALL
            .into_iter()
            .find(|s| *s > self.step && s.is_gate())
            .or(Some(Step::Practice))
    }

    pub fn skip(&mut self, consent: bool) -> bool {
        match self.skip_target().filter(|t| self.can_enter(*t, consent)) {
            Some(t) => {
                self.go(t);
                true
            }
            None => false,
        }
    }

    /// Where a first run left off, reached through the same moves and
    /// gates as by hand: without the consent it stops at the disclosure.
    pub fn resume(saved: Option<&str>, consent: bool) -> Flow {
        let mut f = Flow::default();
        if let Some(target) = saved.and_then(Step::from_key) {
            while f.step < target && f.next(consent) {}
        }
        f
    }
}

/// The scripted first try: Background mode on a practice directory drawn
/// in the window. No model, no capture, no input is sent anywhere.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Guide {
    #[default]
    Idle,
    Asked,
    ClickField,
    Typing,
    PressSearch,
    Done,
}

impl Guide {
    pub const SCRIPT: [Guide; 5] = [
        Guide::Asked,
        Guide::ClickField,
        Guide::Typing,
        Guide::PressSearch,
        Guide::Done,
    ];

    pub fn running(self) -> bool {
        !matches!(self, Guide::Idle | Guide::Done)
    }

    pub fn caption(self) -> &'static str {
        match self {
            Guide::Idle => "Watch it search a practice app.",
            Guide::Asked => "You said: search the directory for Jev.",
            Guide::ClickField => "Clicking the search field",
            Guide::Typing => "Typing Jev",
            Guide::PressSearch => "Pressing Search",
            Guide::Done => "Done. Your pointer never moved.",
        }
    }

    /// The phase `t` seconds after Show me (1.1 s each, as on macOS).
    pub fn at(t: f64) -> Guide {
        if t < 0.0 {
            return Guide::Idle;
        }
        let i = (t / 1.1) as usize;
        Guide::SCRIPT[i.min(Guide::SCRIPT.len() - 1)]
    }
}

/// The practice dry run on your own screen.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub enum Demo {
    #[default]
    Idle,
    Running,
    Done {
        planned: usize,
    },
    Failed(String),
}

/// What it says to type for the instant dry run: the brain matches it
/// before any model call, so it works with no key and no network.
pub const INSTANT_DEMO: &str = "scroll down";
pub const DRY_RUN_TEXT: &str =
    "Find the most obvious button on screen and say what it does. Dry run: do not change anything.";

/// The agent page's providers, as on macOS: title and stored name.
pub const MANUAL: [(&str, &str); 6] = [
    ("OpenAI", "OpenAI"),
    ("Anthropic", "Anthropic"),
    ("Gemini", "Gemini"),
    ("OpenRouter", "OpenRouter"),
    ("DeepSeek", "DeepSeek"),
    ("Local", "Ollama"),
];

/// The first-run colours (every text pair at least WCAG AA, as on macOS).
#[derive(Debug, Clone, Copy)]
pub struct Ob {
    pub ink: Rgba,
    pub ink2: Rgba,
    pub surface: Rgba,
    pub card: Rgba,
    pub card_on: Rgba,
    pub action: Rgba,
    pub action_text: Rgba,
    pub accent_text: Rgba,
    pub ok: Rgba,
    pub line: Rgba,
    pub sky: [Rgba; 4],
}

impl Ob {
    pub fn new(a: Appearance) -> Ob {
        let dark = a == Appearance::Dark;
        let c = |l: u32, d: u32| hex(if dark { d } else { l }, 1.0);
        Ob {
            ink: c(0x15171C, 0xF3F4F7),
            ink2: c(0x50555F, 0xB4B9C4),
            surface: c(0xFFFFFF, 0x17191F),
            card: c(0xF6F7F9, 0x22252D),
            card_on: c(0xFFF3EE, 0x3A2620),
            action: hex(0xC93C12, 1.0),
            action_text: Rgba::WHITE,
            accent_text: c(0xB33A10, 0xFF9A78),
            ok: c(0x137A50, 0x4FD39A),
            line: c(0xD5D8DE, 0x3A3E48),
            sky: if dark {
                [
                    hex(0x121A33, 1.0),
                    hex(0x1E2747, 1.0),
                    hex(0x3B2E4A, 1.0),
                    hex(0x5A3542, 1.0),
                ]
            } else {
                [
                    hex(0xA9C6F2, 1.0),
                    hex(0xD3DCEF, 1.0),
                    hex(0xF8D9C2, 1.0),
                    hex(0xF6BE9E, 1.0),
                ]
            },
        }
    }
}

/// Everything a page shows.
pub struct Setup<'a> {
    pub flow: &'a Flow,
    pub provider: &'a str,
    pub model: &'a str,
    pub key_saved: &'a dyn Fn(&str) -> bool,
    /// Who receives data with the selected model.
    pub recipients: &'a [String],
    pub disclosure: &'a str,
    pub disclosure_new: Option<&'a str>,
    pub consent: bool,
    pub draft: &'a Draft,
    /// Acting in apps, screen capture, microphone (`PERMISSIONS` order).
    pub grants: [bool; 3],
    pub check: Phase,
    pub mode: Mode,
    pub open_at_sign_in: bool,
    pub show_companion: bool,
    pub hotkey: &'a str,
    pub hotkey_note: Option<&'a str>,
    pub guide: Guide,
    pub demo: &'a Demo,
    pub demo_note: Option<&'a str>,
    pub hover: Option<Hit>,
    pub scroll: f32,
    /// The window's height (shorter screens scroll the middle).
    pub height: f32,
}

impl Setup<'_> {
    fn chosen(&self) -> brain::Provider {
        brain::provider(self.provider)
    }

    fn has_key(&self) -> bool {
        self.chosen().key_account.is_none_or(|a| (self.key_saved)(a))
    }

    pub fn primary_title(&self) -> &'static str {
        match self.flow.step {
            Step::Share => "I understand",
            Step::Practice => "Done",
            _ => "Continue",
        }
    }

    pub fn primary_enabled(&self) -> bool {
        self.flow.step != Step::Practice || self.flow.can_finish(self.consent)
    }

    pub fn demo_line(&self) -> Option<String> {
        match self.demo {
            Demo::Idle => None,
            Demo::Running => Some(self.demo_note.unwrap_or("Planning on your screen").to_string()),
            Demo::Done { planned } => Some(if self.demo_note == Some("instant") {
                "Ran instantly. Dry run, nothing moved.".into()
            } else {
                format!(
                    "Planned {planned} step{}. Nothing was clicked.",
                    if *planned == 1 { "" } else { "s" }
                )
            }),
            Demo::Failed(why) => Some(why.clone()),
        }
    }

    /// Whether the practice dry run uses the picked model (with its key) or
    /// the instant command.
    pub fn real_demo(&self) -> bool {
        self.has_key()
    }
}

/// One row of the permissions page.
pub struct Permission {
    pub glyph: Glyph,
    pub name: &'static str,
    pub why: &'static str,
    /// The art's one word.
    pub word: &'static str,
    /// The Windows Settings page that controls it (`ms-settings:`), if any.
    pub settings: Option<&'static str>,
}

pub const PERMISSIONS: [Permission; 3] = [
    Permission {
        glyph: Glyph::Hand,
        name: "Act in your apps",
        why: "Press buttons and type for you. Stops the moment you touch the mouse. Windows needs no switch for this; apps run as administrator stay out of reach.",
        word: "Act",
        settings: None,
    },
    Permission {
        glyph: Glyph::Screen,
        name: "Screen capture",
        why: "See your screen, so it knows where to click.",
        word: "See",
        settings: Some("ms-settings:privacy-graphicscaptureprogrammatic"),
    },
    Permission {
        glyph: Glyph::Mic,
        name: "Microphone",
        why: "Hear you, once voice comes to Windows. Desktop apps need \u{201C}Let desktop apps access your microphone\u{201D} on.",
        word: "Hear",
        settings: Some("ms-settings:privacy-microphone"),
    },
];

/// Allowed rows fold away; the first one not allowed is the current one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Focus {
    Done,
    Current,
    Waiting,
}

pub fn focus(granted: [bool; 3]) -> [Focus; 3] {
    let first = granted.iter().position(|g| !g);
    std::array::from_fn(|i| {
        if granted[i] {
            Focus::Done
        } else if Some(i) == first {
            Focus::Current
        } else {
            Focus::Waiting
        }
    })
}

fn copy(u: &Setup) -> (&'static str, &'static str) {
    let all = u.grants.iter().all(|g| *g);
    match u.flow.step {
        Step::Permissions if all => ("All allowed", "Freefall can see and act. Nothing more to do here."),
        Step::Permissions => (
            "Let Freefall see, hear and act",
            "Allowed ones fold away. Each button opens the right page in Windows Settings.",
        ),
        Step::Voice => (
            "Talk to it",
            "Voice isn't on Windows yet. Until it comes, you type what you want.",
        ),
        Step::Agent => (
            "Pick your agent",
            "It plans every step. Paste a key for a model you use, or run one on this PC.",
        ),
        Step::Share => ("What is sent, and to whom", "Nothing leaves your PC until you agree."),
        Step::Practice => (
            "Try it safely",
            "Optional. A practice app, right here; nothing on your PC is touched.",
        ),
    }
}

fn hero_height(step: Step) -> f32 {
    match step {
        Step::Agent | Step::Voice => 0.0,
        Step::Share => 160.0,
        Step::Permissions => 132.0,
        Step::Practice => 168.0,
    }
}

const TITLE: Font = Font::ui(28.0, 700);
const SUBTITLE: Font = Font::ui(15.0, 400);
const BODY_MEDIUM: Font = Font::ui(13.0, 500);
const BODY_SEMI: Font = Font::ui(13.0, 600);
const BODY_BOLD: Font = Font::ui(13.0, 700);
const CALLOUT: Font = Font::ui(12.0, 400);
const CALLOUT_SEMI: Font = Font::ui(12.0, 600);
const CALLOUT_BOLD: Font = Font::ui(12.0, 700);
const TITLE3: Font = Font::ui(15.0, 500);
const TITLE3_SEMI: Font = Font::ui(15.0, 600);
const TITLE3_BOLD: Font = Font::ui(17.0, 700);
const MONO_SMALL: Font = Font {
    size: 12.0,
    weight: 400,
    mono: true,
};

/// Drawing helpers with the first-run look.
struct Pen<'a> {
    s: Scene,
    o: Ob,
    ms: &'a dyn Measure,
    hover: Option<Hit>,
}

impl Pen<'_> {
    fn hovered(&self, h: Hit) -> bool {
        self.hover == Some(h)
    }

    fn text_h(&self, text: &str, font: Font, w: f32) -> f32 {
        self.ms.height(text, font, w).ceil()
    }

    fn width(&self, text: &str, font: Font) -> f32 {
        self.ms.width(text, font).ceil() + 1.0
    }

    /// Wrapped text at (x, y), `w` wide; returns its bottom.
    fn para(&mut self, x: f32, y: f32, w: f32, text: &str, font: Font, color: Rgba) -> f32 {
        let h = self.text_h(text, font, w);
        self.s.wrapped(Rect::new(x, y, w, h), text, font, color);
        y + h
    }

    fn primary(&mut self, right: f32, cy: f32, title: &str, enabled: bool) -> Rect {
        let w = self.width(title, BODY_BOLD) + 40.0;
        let r = Rect::new(right - w, cy - 19.0, w, 38.0);
        let a = if enabled { 1.0 } else { 0.45 };
        let fill = if enabled && self.hovered(Hit::Primary) {
            self.o.action.opacity(0.9)
        } else {
            self.o.action.opacity(a)
        };
        self.s.fill(r, 10.0, fill);
        self.s.text(
            r,
            title,
            BODY_BOLD,
            self.o.action_text.opacity(a.max(0.8)),
            Align::Center,
        );
        if enabled {
            self.s.hit_area(r, Hit::Primary);
        }
        r
    }

    /// A secondary button with its left edge at `x`; returns its rect.
    fn secondary(&mut self, x: f32, cy: f32, title: &str, glyph: Option<Glyph>, hit: Hit, enabled: bool) -> Rect {
        let gw = if glyph.is_some() { 16.0 } else { 0.0 };
        let w = self.width(title, BODY_SEMI) + 32.0 + gw;
        let r = Rect::new(x, cy - 18.0, w, 36.0);
        let a = if enabled { 1.0 } else { 0.45 };
        let fill = if enabled && self.hovered(hit) {
            self.o.line.opacity(0.5).over(self.o.card)
        } else {
            self.o.card
        };
        self.s.fill(r, 10.0, fill.opacity(a));
        self.s.stroke(r.inset(0.5, 0.5), 10.0, self.o.line.opacity(a), 1.0);
        if let Some(g) = glyph {
            self.s.glyph(g, r.x + 16.0 + 5.0, cy, 10.0, self.o.ink.opacity(a));
        }
        self.s.text(
            Rect::new(r.x + 16.0 + gw, r.y, w - 32.0 - gw + 2.0, r.h),
            title,
            BODY_SEMI,
            self.o.ink.opacity(a),
            Align::Leading,
        );
        if enabled {
            self.s.hit_area(r, hit);
        }
        r
    }

    /// A quiet text button; `x` is its left edge (or its right edge when
    /// `trailing`). Returns its rect.
    fn text_button(&mut self, x: f32, cy: f32, title: &str, accent: bool, hit: Hit, enabled: bool) -> Rect {
        let w = self.width(title, BODY_MEDIUM) + 8.0;
        let r = Rect::new(x, cy - 13.0, w, 26.0);
        let base = if accent { self.o.accent_text } else { self.o.ink2 };
        let c = if !enabled {
            base.opacity(0.45)
        } else if self.hovered(hit) {
            if accent { base.opacity(0.75) } else { self.o.ink }
        } else {
            base
        };
        self.s.text(r.inset(4.0, 0.0), title, BODY_MEDIUM, c, Align::Leading);
        if enabled {
            self.s.hit_area(r, hit);
        }
        r
    }

    /// Pills for a two to six way choice; returns the row's bottom.
    fn segments(&mut self, x: f32, y: f32, options: &[(&str, bool, Hit)]) -> f32 {
        let mut cx = x;
        for (title, on, hit) in options {
            let font = if *on { CALLOUT_SEMI } else { CALLOUT };
            let gw = if *on { 15.0 } else { 0.0 };
            let w = self.width(title, font) + 24.0 + gw;
            let r = Rect::new(cx, y, w, 30.0);
            if *on {
                self.s.fill(r, 15.0, self.o.action);
                self.s
                    .glyph(Glyph::Check, r.x + 12.0 + 5.0, r.mid_y(), 9.0, self.o.action_text);
            } else {
                let fill = if self.hovered(*hit) {
                    self.o.card
                } else {
                    self.o.surface
                };
                self.s.fill(r, 15.0, fill);
                self.s.stroke(r.inset(0.5, 0.5), 14.5, self.o.line, 1.0);
            }
            self.s.text(
                Rect::new(r.x + 12.0 + gw, r.y, w - 24.0 - gw + 2.0, r.h),
                *title,
                font,
                if *on { self.o.action_text } else { self.o.ink },
                Align::Leading,
            );
            self.s.hit_area(r, *hit);
            cx += w + 4.0;
        }
        y + 30.0
    }

    /// "On" with a check, or "Off" with an empty circle; returns its rect.
    fn status_tag(&mut self, x: f32, cy: f32, on: bool, text: &str) -> Rect {
        let w = self.width(text, CALLOUT_SEMI) + 20.0 + 18.0;
        let r = Rect::new(x, cy - 13.0, w, 26.0);
        let c = if on { self.o.ok } else { self.o.ink2 };
        self.s.fill(r, 13.0, self.o.surface);
        self.s
            .stroke(r.inset(0.5, 0.5), 12.5, if on { self.o.ok } else { self.o.line }, 1.0);
        self.check_circle(r.x + 10.0 + 6.5, cy, on, c);
        self.s.text(
            Rect::new(r.x + 10.0 + 18.0, r.y, w - 28.0, r.h),
            text,
            CALLOUT_SEMI,
            c,
            Align::Leading,
        );
        r
    }

    fn check_circle(&mut self, cx: f32, cy: f32, on: bool, c: Rgba) {
        if on {
            self.s.circle(cx, cy, 6.5, Some(c), None);
            self.s.glyph(Glyph::Check, cx, cy, 6.5, self.o.surface);
        } else {
            self.s.circle(cx, cy, 6.0, None, Some((c, 1.3)));
        }
    }

    fn keycap(&mut self, x: f32, cy: f32, text: &str, small: bool) -> f32 {
        let font = if small { CALLOUT_SEMI } else { TITLE3_SEMI };
        let (pad, min_w, h) = if small { (7.0, 32.0, 26.0) } else { (12.0, 44.0, 40.0) };
        let w = (self.width(text, font) + 2.0 * pad).max(min_w);
        let r = Rect::new(x, cy - h / 2.0, w, h);
        self.s.fill(r.offset(0.0, 2.0), 9.0, Rgba::BLACK.opacity(0.08));
        self.s.fill(r, 9.0, self.o.surface);
        self.s.stroke(r.inset(0.5, 0.5), 9.0, self.o.line, 1.0);
        self.s.text(r, text, font, self.o.ink, Align::Center);
        w
    }

    /// A text field's frame; the app puts the native edit control on it.
    fn field(&mut self, r: Rect, id: FieldId, secret: bool, mono: bool, placeholder: &str, value: &str) {
        self.s.fill(r, 6.0, self.o.surface);
        self.s.stroke(r.inset(0.5, 0.5), 6.0, self.o.line, 1.0);
        self.s.hit_area(r, Hit::Input(id));
        self.s.inputs.push(Input {
            id,
            rect: r,
            secret,
            mono,
            placeholder: placeholder.to_string(),
            value: value.to_string(),
        });
    }

    /// An on/off switch with the word beside it; returns its bottom.
    #[allow(clippy::too_many_arguments)]
    fn switch(&mut self, x: f32, y: f32, w: f32, title: &str, detail: Option<&str>, on: bool, s: Setting) -> f32 {
        let tw = w - 38.0 - 12.0 - 30.0;
        let mut bottom = y + 17.0;
        self.s
            .text(Rect::new(x, y, tw, 17.0), title, BODY_SEMI, self.o.ink, Align::Leading);
        if let Some(d) = detail {
            bottom = self.para(x, y + 19.0, tw, d, CALLOUT, self.o.ink2);
        }
        let cy = (y + bottom) / 2.0;
        let track = Rect::new(x + w - 38.0, cy - 11.0, 38.0, 22.0);
        self.s.text(
            Rect::new(track.x - 34.0, track.y, 28.0, 22.0),
            if on { "On" } else { "Off" },
            CALLOUT_SEMI,
            self.o.ink2,
            Align::Trailing,
        );
        self.s.fill(track, 11.0, if on { self.o.action } else { self.o.line });
        let kx = if on { track.right() - 11.0 } else { track.x + 11.0 };
        self.s.push(Op::Shadow {
            rect: Rect::new(kx - 9.0, cy - 9.0, 18.0, 18.0),
            radius: 9.0,
            color: Rgba::BLACK.opacity(0.2),
            blur: 1.0,
            dy: 0.5,
        });
        self.s.circle(kx, cy, 9.0, Some(Rgba::WHITE), None);
        self.s
            .hit_area(Rect::new(x, y - 4.0, w, bottom - y + 8.0), Hit::Toggle(s));
        bottom
    }
}

/// Lay out the page `u.flow.step`. Returns the scene and how far the
/// middle can scroll.
pub fn layout(u: &Setup, o: Ob, ms: &dyn Measure) -> (Scene, f32) {
    let height = u.height.max(420.0);
    let mut pen = Pen {
        s: Scene {
            width: WIDTH,
            height,
            ..Scene::default()
        },
        o,
        ms,
        hover: u.hover,
    };
    pen.s.fill(Rect::new(0.0, 0.0, WIDTH, height), 0.0, o.surface);
    top_bar(&mut pen, u);
    let hero_top = 62.0;
    let hero_h = hero_height(u.flow.step);
    if hero_h > 0.0 {
        let band = Rect::new(0.0, hero_top, WIDTH, hero_h);
        pen.s.push(Op::RoundRect {
            rect: band,
            radius: 0.0,
            fill: Some(Paint::Stops(o.sky)),
            stroke: None,
        });
        pen.s.push(Op::Clip(Some(band)));
        match u.flow.step {
            Step::Share => share_art(&mut pen, band, u.recipients),
            Step::Permissions => permissions_art(&mut pen, band, u.grants),
            Step::Practice => practice_stage(&mut pen, band, u.guide),
            Step::Agent | Step::Voice => {}
        }
        pen.s.push(Op::Clip(None));
    }
    let footer_h = 66.0;
    let view = Rect::new(0.0, hero_top + hero_h, WIDTH, height - footer_h - (hero_top + hero_h));
    // The middle scrolls; what it draws is clipped to it.
    let first_hit = pen.s.hits.len();
    let first_input = pen.s.inputs.len();
    pen.s.push(Op::Clip(Some(view)));
    let x = 40.0;
    let w = WIDTH - 80.0;
    let mut y = view.y + 14.0 - u.scroll;
    let (title, subtitle) = copy(u);
    y = pen.para(x, y, w, title, TITLE, o.ink) + 6.0;
    y = pen.para(x, y, w, subtitle, SUBTITLE, o.ink2) + 14.0;
    y = match u.flow.step {
        Step::Agent => agent_page(&mut pen, u, x, y, w),
        Step::Share => share_page(&mut pen, u, x, y, w),
        Step::Permissions => permissions_page(&mut pen, u, x, y, w),
        Step::Voice => voice_page(&mut pen, u, x, y, w),
        Step::Practice => practice_page(&mut pen, u, x, y, w),
    } + 12.0;
    pen.s.push(Op::Clip(None));
    let content = y + u.scroll - view.y;
    let max_scroll = (content - view.h).max(0.0);
    // Nothing outside the visible middle can be clicked or typed into.
    let mut i = first_hit;
    while i < pen.s.hits.len() {
        let r = pen.s.hits[i].0;
        if r.bottom() <= view.y || r.y >= view.bottom() {
            pen.s.hits.remove(i);
        } else {
            i += 1;
        }
    }
    let mut i = first_input;
    while i < pen.s.inputs.len() {
        let r = pen.s.inputs[i].rect;
        if r.y < view.y || r.bottom() > view.bottom() {
            pen.s.inputs.remove(i);
        } else {
            i += 1;
        }
    }
    footer(&mut pen, u, height - footer_h);
    (pen.s, max_scroll)
}

fn top_bar(pen: &mut Pen, u: &Setup) {
    let o = pen.o;
    let y = 22.0;
    pen.s.text(
        Rect::new(28.0, y, 200.0, 28.0),
        "Freefall",
        TITLE3_BOLD,
        o.ink,
        Align::Leading,
    );
    // On the practice page every step carries its check.
    let current = u.flow.step.tab().unwrap_or(TABS.len());
    let mut widths = Vec::new();
    for (i, name) in TABS.iter().enumerate() {
        let on = i == current;
        let lead = if i < current {
            12.0
        } else {
            pen.width(&(i + 1).to_string(), CALLOUT_BOLD)
        };
        let font = if on { CALLOUT_SEMI } else { Font::ui(12.0, 500) };
        widths.push(24.0 + lead + 5.0 + pen.width(name, font));
    }
    let total: f32 = widths.iter().sum::<f32>() + 2.0 * (TABS.len() - 1) as f32 + 6.0;
    let bar = Rect::new(WIDTH - 28.0 - total, y - 3.0, total, 34.0);
    pen.s.fill(bar, 17.0, o.card);
    pen.s.stroke(bar.inset(0.5, 0.5), 16.5, o.line, 1.0);
    let mut px = bar.x + 3.0;
    for (i, name) in TABS.iter().enumerate() {
        let on = i == current;
        let r = Rect::new(px, y, widths[i], 28.0);
        let color = if on { o.action_text } else { o.ink2 };
        if on {
            pen.s.fill(r, 14.0, o.action);
        }
        let mut tx = r.x + 12.0;
        if i < current {
            pen.s.glyph(Glyph::Check, tx + 5.0, r.mid_y(), 9.0, color);
            tx += 12.0;
        } else {
            let n = (i + 1).to_string();
            let nw = pen.width(&n, CALLOUT_BOLD);
            pen.s.text(
                Rect::new(tx, r.y, nw + 1.0, r.h),
                n,
                CALLOUT_BOLD,
                color,
                Align::Leading,
            );
            tx += nw;
        }
        let font = if on { CALLOUT_SEMI } else { Font::ui(12.0, 500) };
        pen.s.text(
            Rect::new(tx + 5.0, r.y, r.right() - tx - 5.0, r.h),
            *name,
            font,
            color,
            Align::Leading,
        );
        px += widths[i] + 2.0;
    }
}

fn footer(pen: &mut Pen, u: &Setup, top: f32) {
    let o = pen.o;
    pen.s.hline(top, 0.0, WIDTH, o.line);
    let cy = top + 33.0;
    if u.flow.can_go_back() {
        let r = pen.text_button(40.0, cy, "   Back", false, Hit::Back, true);
        let c = if pen.hovered(Hit::Back) { o.ink } else { o.ink2 };
        pen.s.glyph(Glyph::ChevronLeft, r.x + 8.0, cy, 9.0, c);
    }
    let mut right = WIDTH - 40.0;
    let p = pen.primary(right, cy, u.primary_title(), u.primary_enabled());
    right = p.x - 14.0;
    if u.flow.can_skip() {
        let w = pen.width("Skip", BODY_MEDIUM) + 8.0;
        let r = pen.text_button(right - w, cy, "Skip", false, Hit::Skip, true);
        right = r.x - 14.0;
    }
    let note = match u.flow.step {
        Step::Permissions => Some(format!("{} of 3 allowed", u.grants.iter().filter(|g| **g).count())),
        Step::Practice if !u.flow.can_finish(u.consent) => Some("Agree to what is sent first".to_string()),
        _ => None,
    };
    if let Some(t) = note {
        let t = t.as_str();
        let w = pen.width(t, Font::ui(12.0, 500));
        pen.s.text(
            Rect::new(right - w, cy - 10.0, w, 20.0),
            t,
            Font::ui(12.0, 500),
            o.ink2,
            Align::Trailing,
        );
    }
}

// ---- Agent ----

fn agent_page(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    let chosen = u.chosen();
    let manual = MANUAL.iter().any(|(v, _)| *v == chosen.name);
    // The card: provider, key, model, who gets the data.
    let card_top = y;
    let first_op = pen.s.ops.len();
    let (ix, iw) = (x + 14.0, w - 28.0);
    let options: Vec<(&str, bool, Hit)> = MANUAL
        .iter()
        .enumerate()
        .map(|(i, (v, t))| (*t, *v == chosen.name, Hit::Provider(i)))
        .collect();
    let mut cy = pen.segments(ix, card_top + 14.0, &options);
    if manual {
        cy += 10.0;
        if chosen.name == "Local" {
            cy = pen.para(
                ix,
                cy,
                iw,
                "Ollama on this PC. No key, no cloud. Install Ollama and pull the model once; Freefall never downloads it for you.",
                CALLOUT,
                o.ink2,
            );
        } else {
            cy = key_row(pen, u, ix, cy, iw);
        }
        cy += 10.0;
        // The model id, as typed; the default is fine.
        pen.s.text(
            Rect::new(ix, cy, 60.0, 28.0),
            "Model",
            CALLOUT_SEMI,
            o.ink2,
            Align::Leading,
        );
        let lw = pen.width("Model", CALLOUT_SEMI) + 10.0;
        pen.field(
            Rect::new(ix + lw, cy, 220.0, 28.0),
            FieldId::Model,
            false,
            true,
            "Model",
            u.model,
        );
        cy += 28.0 + 10.0;
        let line = super::disclosure::data_line(u.recipients);
        cy = pen.para(ix, cy, iw, &line, CALLOUT_SEMI, o.ink);
    }
    let card = Rect::new(x, card_top, w, cy + 14.0 - card_top);
    pen.s.ops.insert(
        first_op,
        Op::RoundRect {
            rect: card,
            radius: 14.0,
            fill: Some(Paint::Solid(o.card)),
            stroke: None,
        },
    );
    let mut y = card.bottom() + 16.0;
    if chosen.scripted() {
        let tag = pen.status_tag(x, y + 13.0, true, "Demo model");
        let bottom = pen.para(
            tag.right() + 10.0,
            y + 4.0,
            w - tag.w - 10.0,
            choice::DEMO_LINE,
            CALLOUT,
            o.ink2,
        );
        y = bottom.max(y + 26.0);
    } else {
        pen.text_button(
            x - 4.0,
            y + 13.0,
            "Just looking? Use the Demo model",
            true,
            Hit::UseDemo,
            true,
        );
        y += 26.0;
    }
    y
}

fn key_row(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    let chosen = u.chosen();
    let Some(account) = chosen.key_account else {
        return y;
    };
    let mut y = y;
    let has_key = (u.key_saved)(account);
    if has_key && !u.draft.replacing {
        let text = if u.check == Phase::Done(Verdict::NotVerified) {
            "Key saved, not verified"
        } else {
            "Key saved in Credential Manager"
        };
        let tag = pen.status_tag(x, y + 15.0, true, text);
        pen.text_button(tag.right() + 6.0, y + 15.0, "Replace", true, Hit::ReplaceKey, true);
    } else {
        let checking = u.check == Phase::Checking;
        let title = if checking { "Checking" } else { "Check and save" };
        let bw = pen.width(title, BODY_SEMI) + 32.0;
        let field = Rect::new(x, y + 1.0, w - bw - 10.0, 28.0);
        pen.field(
            field,
            FieldId::Key,
            true,
            false,
            &format!("Paste your {} key", chosen.name),
            "",
        );
        pen.secondary(
            field.right() + 10.0,
            y + 15.0,
            title,
            None,
            Hit::CheckKey,
            u.draft.can_save() && !checking,
        );
    }
    y += 30.0;
    if let Phase::Done(v) = u.check {
        y += 8.0;
        let can_skip_check = matches!(v, Verdict::Unreachable | Verdict::Refused) && u.draft.can_save();
        let lw = if can_skip_check {
            pen.width("Save without checking", BODY_MEDIUM) + 18.0
        } else {
            0.0
        };
        if v.saves() {
            pen.check_circle(x + 6.5, y + 8.0, true, o.ok);
        } else {
            pen.s.glyph(Glyph::Warning, x + 6.5, y + 8.0, 12.0, o.ink);
        }
        let bottom = pen.para(
            x + 20.0,
            y,
            w - 20.0 - lw,
            v.message(),
            CALLOUT,
            if v.saves() { o.ok } else { o.ink },
        );
        if can_skip_check {
            pen.text_button(
                x + w - lw + 6.0,
                y + 8.0,
                "Save without checking",
                true,
                Hit::SaveUnchecked,
                true,
            );
        }
        y = bottom;
    }
    if u.draft.save_failed {
        y += 6.0;
        pen.s.glyph(Glyph::Warning, x + 6.5, y + 8.0, 12.0, o.ink);
        y = pen.para(
            x + 20.0,
            y,
            w - 20.0,
            "Could not save to Credential Manager. Try again.",
            CALLOUT,
            o.ink,
        );
    }
    y += 8.0;
    pen.para(
        x,
        y,
        w,
        &format!(
            "Get one at {}. Kept as {account} in Windows Credential Manager.",
            chosen.key_hint
        ),
        CALLOUT,
        o.ink2,
    )
}

// ---- What is sent ----

fn share_page(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    // The disclosure itself, word for word, on a card with an accent bar.
    let th = pen.text_h(u.disclosure, TITLE3, w - 32.0);
    let card = Rect::new(x, y, w, th + 32.0);
    pen.s.fill(card, 14.0, o.card);
    pen.s
        .fill(Rect::new(card.x, card.y + 14.0, 4.0, card.h - 28.0), 2.0, o.action);
    pen.s
        .wrapped(Rect::new(x + 16.0, y + 16.0, w - 32.0, th), u.disclosure, TITLE3, o.ink);
    let mut y = card.bottom() + 14.0;
    if let Some(new) = u.disclosure_new {
        pen.s.circle(x + 7.0, y + 9.0, 7.0, Some(o.ink), None);
        pen.s.glyph(Glyph::Exclaim, x + 7.0, y + 9.0, 8.0, o.surface);
        y = pen.para(x + 22.0, y, w - 22.0, new, BODY_SEMI, o.ink) + 14.0;
    }
    pen.para(
        x,
        y,
        w,
        "Dry-run and Guide send your whole screen. Background sends only the app you were in when you opened Freefall (Private mode). Freefall's own windows are never in the pictures.",
        CALLOUT,
        o.ink2,
    )
}

// ---- Permissions ----

fn permissions_page(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    let rows = focus(u.grants);
    let mut y = y;
    for (i, p) in PERMISSIONS.iter().enumerate() {
        if rows[i] == Focus::Done {
            // Folded to one line.
            let r = Rect::new(x, y, w, 40.0);
            pen.s.fill(r, 12.0, o.card);
            pen.s.stroke(r.inset(0.75, 0.75), 11.25, o.ok, 1.5);
            pen.s.glyph(p.glyph, x + 14.0 + 14.0, r.mid_y(), 14.0, o.ink2);
            pen.s.text(
                Rect::new(x + 54.0, r.y, w - 180.0, r.h),
                p.name,
                BODY_SEMI,
                o.ink,
                Align::Leading,
            );
            let tw = pen.width("Allowed", CALLOUT_SEMI) + 38.0;
            pen.status_tag(r.right() - 14.0 - tw, r.mid_y(), true, "Allowed");
            y = r.bottom() + 10.0;
            continue;
        }
        let current = rows[i] == Focus::Current;
        let button = "Open Settings";
        let bw = match (p.settings, current) {
            (None, _) => 0.0,
            (Some(_), true) => pen.width(button, BODY_BOLD) + 40.0,
            (Some(_), false) => pen.width(button, BODY_SEMI) + 32.0,
        };
        let tag = if current { "Next" } else { "Not yet" };
        let tw = pen.width(tag, CALLOUT_SEMI) + 38.0;
        let text_w = w - 28.0 - 54.0 - tw - bw - 24.0;
        let wh = pen.text_h(p.why, CALLOUT, text_w);
        let h = (14.0 + 20.0 + 3.0 + wh + 14.0).max(68.0);
        let r = Rect::new(x, y, w, h);
        pen.s.fill(r, 14.0, if current { o.card_on } else { o.card });
        if current {
            pen.s.stroke(r.inset(1.0, 1.0), 13.0, o.action, 2.0);
        } else {
            pen.s.stroke(r.inset(0.5, 0.5), 13.5, o.line, 1.0);
        }
        let icon = Rect::new(x + 14.0, r.mid_y() - 20.0, 40.0, 40.0);
        pen.s.fill(icon, 10.0, o.surface);
        pen.s.glyph(p.glyph, icon.mid_x(), icon.mid_y(), 17.0, o.ink);
        let tx = icon.right() + 14.0;
        pen.s.text(
            Rect::new(tx, y + 14.0, text_w, 20.0),
            p.name,
            TITLE3_SEMI,
            o.ink,
            Align::Leading,
        );
        pen.s
            .wrapped(Rect::new(tx, y + 37.0, text_w, wh), p.why, CALLOUT, o.ink2);
        let bx = r.right() - 14.0 - bw;
        if p.settings.is_some() {
            if current {
                // The page's main action, in the primary look, with its own hit.
                let b = pen.primary(r.right() - 14.0, r.mid_y(), button, true);
                pen.s.hits.pop();
                pen.s.hit_area(b, Hit::OpenPermission(i));
            } else {
                pen.secondary(bx, r.mid_y(), button, None, Hit::OpenPermission(i), true);
            }
        }
        pen.status_tag(bx - 10.0 - tw, r.mid_y(), false, tag);
        y = r.bottom() + 10.0;
    }
    if u.grants.iter().any(|g| !g) {
        y = pen.para(
            x,
            y + 2.0,
            w,
            "Not now? Continue, and turn them on later in Windows Settings > Privacy & security.",
            CALLOUT,
            o.ink2,
        );
    }
    y
}

fn permissions_art(pen: &mut Pen, band: Rect, granted: [bool; 3]) {
    let paper = Rgba::WHITE;
    let ink = hex(0x15171C, 1.0);
    let ink2 = hex(0x50555F, 1.0);
    let green = hex(0x137A50, 1.0);
    let tile = 78.0;
    let gap = 26.0;
    let total = tile * 3.0 + gap * 2.0;
    let mut x = band.mid_x() - total / 2.0;
    let top = band.y + 14.0;
    for (i, p) in PERMISSIONS.iter().enumerate() {
        let r = Rect::new(x, top, tile, tile);
        pen.s.push(Op::Shadow {
            rect: r.offset(0.0, 5.0),
            radius: 20.0,
            color: Rgba::BLACK.opacity(0.14),
            blur: 10.0,
            dy: 0.0,
        });
        pen.s.fill(r, 20.0, paper);
        pen.s.glyph(p.glyph, r.mid_x(), r.mid_y(), 30.0, ink);
        // The badge on the corner: a check, or a dashed circle.
        let (bx, by) = (r.right() - 3.0, r.y + 3.0);
        pen.s.circle(bx, by, 11.0, Some(paper), None);
        if granted[i] {
            pen.s.circle(bx, by, 9.0, Some(green), None);
            pen.s.glyph(Glyph::Check, bx, by, 9.0, Rgba::WHITE);
        } else {
            pen.s.circle(bx, by, 8.0, None, Some((ink2, 1.5)));
        }
        let font = Font::ui(13.0, 700);
        let ww = pen.width(p.word, font) + 18.0;
        let c = Rect::new(r.mid_x() - ww / 2.0, r.bottom() + 8.0, ww, 22.0);
        pen.s.fill(c, 11.0, paper.opacity(0.9));
        pen.s.text(c, p.word, font, ink, Align::Center);
        x += tile + gap;
    }
}

// ---- Voice ----

fn voice_page(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    let card_top = y;
    let inner = w - 32.0;
    let mut cy = card_top + 16.0;
    pen.s.glyph(Glyph::Mic, x + 16.0 + 10.0, cy + 10.0, 18.0, o.ink2);
    pen.s.text(
        Rect::new(x + 16.0 + 30.0, cy, inner - 30.0, 20.0),
        "Voice isn't on Windows yet",
        TITLE3_SEMI,
        o.ink,
        Align::Leading,
    );
    cy += 28.0;
    cy = pen.para(
        x + 16.0,
        cy,
        inner,
        "On a Mac you hold a shortcut to talk and pick a speech model here. On Windows this comes later; nothing is recorded and no speech model is downloaded.",
        CALLOUT,
        o.ink2,
    ) + 16.0;
    let card = Rect::new(x, card_top, w, cy - card_top);
    // The card goes under what was just drawn.
    let at = pen
        .s
        .ops
        .iter()
        .rposition(|op| matches!(op, Op::Glyph { glyph: Glyph::Mic, .. }))
        .unwrap_or(pen.s.ops.len());
    pen.s.ops.insert(
        at,
        Op::RoundRect {
            rect: card,
            radius: 14.0,
            fill: Some(Paint::Solid(o.card)),
            stroke: None,
        },
    );
    let mut y = card.bottom() + 18.0;
    // How to ask instead: the shortcut, as keycaps.
    let row = 30.0;
    let mut kx = x;
    let lead = "Type instead:";
    let lw = pen.width(lead, TITLE3_SEMI);
    pen.s.text(
        Rect::new(kx, y, lw + 2.0, row),
        lead,
        TITLE3_SEMI,
        o.ink,
        Align::Leading,
    );
    kx += lw + 10.0;
    kx += pen.keycap(kx, y + row / 2.0, u.hotkey, false) + 8.0;
    let tail = "opens Freefall in any app.";
    pen.s.text(
        Rect::new(kx, y, x + w - kx, row),
        tail,
        TITLE3_SEMI,
        o.ink,
        Align::Leading,
    );
    y += row + 10.0;
    pen.para(
        x,
        y,
        w,
        "Answers appear written on screen. Skip this step, or continue to the practice run.",
        CALLOUT,
        o.ink2,
    )
}

/// A small app window on the sky; returns its content rect.
fn mini_window(pen: &mut Pen, r: Rect) -> Rect {
    let paper = Rgba::WHITE;
    pen.s.push(Op::Shadow {
        rect: r.offset(0.0, 6.0),
        radius: 10.0,
        color: Rgba::BLACK.opacity(0.16),
        blur: 12.0,
        dy: 2.0,
    });
    pen.s.fill(r, 10.0, paper);
    // Windows caption buttons, drawn small: minimise, maximise, close.
    let ink2 = hex(0x50555F, 1.0);
    let cy = r.y + 11.0;
    let right = r.right() - 12.0;
    pen.s.glyph(Glyph::Cross, right - 3.0, cy, 7.0, ink2);
    pen.s
        .stroke(Rect::new(right - 24.0, cy - 3.5, 7.0, 7.0), 1.0, ink2, 1.0);
    pen.s.push(Op::Line {
        from: (right - 44.0, cy),
        to: (right - 37.0, cy),
        color: ink2,
        width: 1.0,
    });
    Rect::new(r.x, r.y + 20.0, r.w, r.h - 20.0)
}

fn sky_chip(pen: &mut Pen, x: f32, cy: f32, text: &str, on: bool) -> f32 {
    let orange = hex(0xC93C12, 1.0);
    let font = Font::ui(13.0, 600);
    let w = pen.width(text, font) + 26.0 + if on { 18.0 } else { 0.0 };
    let r = Rect::new(x, cy - 16.0, w, 32.0);
    pen.s.push(Op::Shadow {
        rect: r.offset(0.0, 3.0),
        radius: 16.0,
        color: Rgba::BLACK.opacity(0.12),
        blur: 6.0,
        dy: 0.0,
    });
    pen.s.fill(r, 16.0, Rgba::WHITE.opacity(if on { 1.0 } else { 0.88 }));
    if on {
        pen.s.stroke(r.inset(1.0, 1.0), 15.0, orange, 2.0);
        pen.s.circle(r.right() - 13.0 - 6.0, cy, 6.0, Some(orange), None);
        pen.s.glyph(Glyph::Check, r.right() - 13.0 - 6.0, cy, 6.0, Rgba::WHITE);
    }
    pen.s.text(
        Rect::new(r.x + 13.0, r.y, w - 26.0, r.h),
        text,
        font,
        hex(0x15171C, 1.0),
        Align::Leading,
    );
    w
}

fn share_art(pen: &mut Pen, band: Rect, recipients: &[String]) {
    let chips: Vec<String> = if recipients.is_empty() {
        vec!["This PC only".into()]
    } else {
        recipients.iter().take(3).cloned().collect()
    };
    let font = Font::ui(13.0, 600);
    let chip_w = chips
        .iter()
        .map(|c| pen.width(c, font) + 26.0 + if recipients.is_empty() { 18.0 } else { 0.0 })
        .fold(0.0, f32::max);
    let arrow_w = 5.0 * 5.0 + 5.0 * 6.0 + 10.0;
    let total = 190.0 + 22.0 + arrow_w + 22.0 + chip_w;
    let x0 = (WIDTH - total) / 2.0;
    let cy = band.mid_y();
    // The screen.
    let win = Rect::new(x0, cy - 56.0 - 8.0, 190.0, 112.0);
    let content = mini_window(pen, win);
    let tile = Rect::new(content.x + 10.0, content.y + 2.0, 56.0, 62.0);
    pen.s.fill(tile, 5.0, Rgba::BLACK.opacity(0.06));
    for (i, lw) in [96.0, 80.0, 104.0, 60.0].iter().enumerate() {
        pen.s.fill(
            Rect::new(tile.right() + 8.0, content.y + 6.0 + i as f32 * 12.0, *lw, 5.0),
            2.5,
            Rgba::BLACK.opacity(0.10),
        );
    }
    let label = "Your screen";
    let lf = Font::ui(12.0, 700);
    let lw = pen.width(label, lf) + 18.0;
    let pill = Rect::new(win.mid_x() - lw / 2.0, win.bottom() - 6.0, lw, 22.0);
    pen.s.fill(pill, 11.0, Rgba::WHITE);
    pen.s.stroke(pill.inset(0.5, 0.5), 10.5, hex(0xD5D8DE, 1.0), 1.0);
    pen.s.text(pill, label, lf, hex(0x15171C, 1.0), Align::Center);
    // Dots and an arrow to the companies.
    let mut ax = win.right() + 22.0;
    for _ in 0..5 {
        pen.s.circle(ax + 2.5, cy, 2.5, Some(Rgba::WHITE.opacity(0.9)), None);
        ax += 11.0;
    }
    pen.s.glyph(Glyph::Play, ax + 4.0, cy, 11.0, Rgba::WHITE);
    let cx = win.right() + 22.0 + arrow_w + 22.0;
    let n = chips.len() as f32;
    let top = cy - (n * 32.0 + (n - 1.0) * 8.0) / 2.0 + 16.0;
    for (i, c) in chips.iter().enumerate() {
        sky_chip(pen, cx, top + i as f32 * 40.0, c, recipients.is_empty());
    }
}

// ---- Try it ----

fn practice_page(pen: &mut Pen, u: &Setup, x: f32, y: f32, w: f32) -> f32 {
    let o = pen.o;
    let mut y = y;
    // The scripted search in the picture above.
    let title = if u.guide == Guide::Idle { "Show me" } else { "Run again" };
    let b = pen.secondary(x, y + 18.0, title, Some(Glyph::Play), Hit::ShowMe, !u.guide.running());
    pen.s.text(
        Rect::new(b.right() + 12.0, y, w - b.w - 12.0, 36.0),
        u.guide.caption(),
        BODY_MEDIUM,
        o.ink2,
        Align::Leading,
    );
    y += 36.0 + 12.0;
    // A dry run on the real screen: needs the consent at that moment.
    let label = if u.real_demo() {
        "Or try a dry run on your own screen".to_string()
    } else {
        format!("Or try \u{201C}{INSTANT_DEMO}\u{201D} on your screen")
    };
    let enabled = u.flow.may_send(u.consent) && *u.demo != Demo::Running;
    let r = pen.text_button(x - 4.0, y + 13.0, &label, true, Hit::TryDryRun, enabled);
    if let Some(line) = u.demo_line() {
        pen.s.text(
            Rect::new(r.right() + 10.0, y, w - r.w - 10.0, 26.0),
            line,
            CALLOUT,
            o.ink2,
            Align::Leading,
        );
    }
    y += 26.0 + 12.0;
    pen.s.text(
        Rect::new(x, y, 50.0, 30.0),
        "Mode",
        CALLOUT_SEMI,
        o.ink2,
        Align::Leading,
    );
    let mx = x + pen.width("Mode", CALLOUT_SEMI) + 12.0;
    pen.segments(
        mx,
        y,
        &[
            (
                "Background: acts for you",
                u.mode == Mode::Background,
                Hit::Mode(Mode::Background),
            ),
            (
                "Guide: points, you click",
                u.mode == Mode::Guide,
                Hit::Mode(Mode::Guide),
            ),
        ],
    );
    y += 30.0 + 12.0;
    // Safety.
    let lead = 78.0;
    let k1 = pen.keycap(x, y + 13.0, "Esc", true);
    pen.keycap(x + k1 + 4.0, y + 13.0, "Esc", true);
    pen.s.text(
        Rect::new(x + lead + 12.0, y, w - lead - 12.0, 26.0),
        "Press Esc twice to stop everything, any time.",
        BODY_SEMI,
        o.ink,
        Align::Leading,
    );
    y += 26.0 + 6.0;
    pen.s.glyph(Glyph::Hand, x + 9.0, y + 10.0, 17.0, o.ink);
    y = pen
        .para(
            x + lead + 12.0,
            y + 2.0,
            w - lead - 12.0,
            "It never sends, deletes, pays or types a password on its own: on Windows it declines those for now.",
            BODY_SEMI,
            o.ink,
        )
        .max(y + 20.0)
        + 12.0;
    // Switches on a card.
    let top = y;
    let first = pen.s.ops.len();
    let mut sy = pen.switch(
        x + 12.0,
        top + 12.0,
        w - 24.0,
        "Open Freefall at sign-in",
        None,
        u.open_at_sign_in,
        Setting::OpenAtSignIn,
    );
    sy = pen.switch(
        x + 12.0,
        sy + 10.0,
        w - 24.0,
        "Show the companion",
        Some("The Drop beside your pointer, with what Freefall is doing."),
        u.show_companion,
        Setting::Companion,
    );
    let card = Rect::new(x, top, w, sy + 12.0 - top);
    pen.s.ops.insert(
        first,
        Op::RoundRect {
            rect: card,
            radius: 14.0,
            fill: Some(Paint::Solid(o.card)),
            stroke: None,
        },
    );
    y = card.bottom() + 12.0;
    // How to open it later.
    let kw = pen.keycap(x, y + 20.0, u.hotkey, false);
    let text = "opens Freefall from any app, even when its taskbar icon is hidden.";
    let bottom = pen.para(x + kw + 10.0, y + 11.0, w - kw - 10.0, text, BODY_SEMI, o.ink);
    y = bottom.max(y + 40.0);
    if let Some(note) = u.hotkey_note {
        y += 6.0;
        pen.s.glyph(Glyph::Warning, x + 6.5, y + 8.0, 12.0, o.ink);
        y = pen.para(x + 20.0, y, w - 20.0, note, CALLOUT, o.ink);
    }
    y
}

/// The practice directory, with the Drop doing the search (stage
/// coordinates as on macOS: 720 x 168).
fn practice_stage(pen: &mut Pen, band: Rect, phase: Guide) {
    let (ox, oy) = (band.x, band.y);
    let paper = Rgba::WHITE;
    let ink = hex(0x15171C, 1.0);
    let ink2 = hex(0x50555F, 1.0);
    let line = hex(0xD5D8DE, 1.0);
    let orange = hex(0xC93C12, 1.0);
    let card = Rect::new(ox + 150.0, oy + 22.0, 380.0, 126.0);
    pen.s.push(Op::Shadow {
        rect: card.offset(0.0, 8.0),
        radius: 12.0,
        color: Rgba::BLACK.opacity(0.18),
        blur: 16.0,
        dy: 2.0,
    });
    pen.s.fill(card, 12.0, paper);
    let (cx, mut cy) = (card.x + 16.0, card.y + 14.0);
    pen.s.text(
        Rect::new(cx, cy, 250.0, 17.0),
        "Practice: Directory",
        Font::ui(13.0, 600),
        ink,
        Align::Leading,
    );
    let right = card.right() - 16.0;
    pen.s.glyph(Glyph::Cross, right - 4.0, cy + 8.5, 8.0, ink2);
    cy += 17.0 + 10.0;
    let typing = matches!(phase, Guide::ClickField | Guide::Typing);
    let field = Rect::new(cx, cy, 230.0, 28.0);
    pen.s.fill(field, 7.0, paper);
    pen.s.stroke(
        field.inset(0.5, 0.5),
        7.0,
        if typing { orange } else { line },
        if typing { 2.0 } else { 1.0 },
    );
    // A magnifier: a ring and a handle.
    pen.s
        .circle(field.x + 13.0, field.mid_y() - 1.0, 4.0, None, Some((ink2, 1.3)));
    pen.s.push(Op::Line {
        from: (field.x + 16.0, field.mid_y() + 2.0),
        to: (field.x + 19.0, field.mid_y() + 5.0),
        color: ink2,
        width: 1.3,
    });
    let query = phase as u8 >= Guide::Typing as u8;
    pen.s.text(
        Rect::new(field.x + 26.0, field.y, 190.0, field.h),
        if query { "Jev" } else { "Search people" },
        Font::ui(13.0, 400),
        if query { ink } else { ink2 },
        Align::Leading,
    );
    let button = Rect::new(field.right() + 8.0, cy, 76.0, 28.0);
    let pressing = phase == Guide::PressSearch;
    pen.s.fill(button, 7.0, hex(0xEEF0F3, 1.0));
    pen.s.stroke(
        button.inset(0.5, 0.5),
        7.0,
        if pressing { orange } else { line },
        if pressing { 2.0 } else { 1.0 },
    );
    pen.s.text(button, "Search", Font::ui(13.0, 600), ink, Align::Center);
    cy += 28.0 + 10.0;
    let mut rx = cx;
    if phase == Guide::Done {
        pen.s.circle(rx + 6.0, cy + 8.0, 6.0, Some(hex(0x137A50, 1.0)), None);
        pen.s.glyph(Glyph::Check, rx + 6.0, cy + 8.0, 6.0, paper);
        rx += 18.0;
    }
    pen.s.text(
        Rect::new(rx, cy, 300.0, 16.0),
        if phase == Guide::Done {
            "Results for Jev: Jev Lindqvist"
        } else {
            "No search yet"
        },
        MONO_SMALL,
        ink2,
        Align::Leading,
    );
    if phase == Guide::Asked {
        let t = "\u{201C}Search the directory for Jev\u{201D}";
        let f = Font::ui(13.0, 600);
        let w = pen.width(t, f) + 24.0;
        let r = Rect::new(ox + 470.0, oy + 64.0, w, 32.0);
        pen.s.push(Op::Shadow {
            rect: r.offset(0.0, 4.0),
            radius: 16.0,
            color: Rgba::BLACK.opacity(0.14),
            blur: 8.0,
            dy: 0.0,
        });
        pen.s.fill(r, 16.0, paper);
        pen.s.text(r, t, f, ink, Align::Center);
    }
    // The Drop's tip sits on the target.
    let (tx, ty) = match phase {
        Guide::Idle | Guide::Asked => (610.0, 116.0),
        Guide::ClickField | Guide::Typing => (150.0 + 16.0 + 150.0, 22.0 + 14.0 + 17.0 + 10.0 + 14.0),
        Guide::PressSearch | Guide::Done => (150.0 + 16.0 + 230.0 + 8.0 + 66.0, 22.0 + 14.0 + 17.0 + 10.0 + 20.0),
    };
    let state = match phase {
        Guide::Idle => BuddyState::Idle,
        Guide::Asked => BuddyState::Thinking,
        Guide::Done => BuddyState::Done,
        _ => BuddyState::Working,
    };
    let size = 28.0 * 1.4;
    let k = size / 28.0;
    pen.s.push(Op::Drop {
        x: ox + tx - 3.0 * k,
        y: oy + ty - 3.0 * k,
        size,
        state,
        shimmer: None,
    });
    if phase.running() && phase != Guide::Asked {
        let t = phase.caption();
        let f = Font::ui(12.0, 600);
        let w = pen.width(t, f) + 20.0;
        let r = Rect::new(ox + tx + 30.0, oy + ty + 22.0 - 13.0, w, 26.0);
        pen.s.fill(r, 13.0, orange);
        pen.s.text(r, t, f, Rgba::WHITE, Align::Center);
    }
}

#[cfg(test)]
mod tests {
    use super::super::draw::Estimate;
    use super::*;

    #[test]
    fn skip_never_passes_the_disclosure() {
        let mut f = Flow::default();
        assert!(f.can_skip() && !f.can_go_back());
        assert_eq!(f.skip_target(), Some(Step::Share));
        assert!(f.skip(false));
        assert_eq!(f.step, Step::Share);
        assert!(!f.can_skip());
        assert!(!f.next(false), "no consent, no way on");
        assert!(!f.may_send(false));
        assert!(f.next(true));
        assert_eq!(f.step, Step::Permissions);
        assert!(!f.can_skip(), "the permissions page is a gate");
        assert!(f.may_send(true) && !f.may_send(false));
        assert!(f.back());
        assert_eq!(f.step, Step::Share);
        assert!(!f.may_send(true), "nothing is sent from the disclosure page itself");
        assert!(f.next(true) && f.next(true));
        assert_eq!(f.step, Step::Voice);
        assert_eq!(f.skip_target(), Some(Step::Practice));
        assert!(f.skip(true));
        assert_eq!(f.step, Step::Practice);
        assert!(f.can_finish(true) && !f.can_finish(false));
        assert!(f.next(true));
        assert!(f.finished);
        assert!(!f.next(true));
    }

    #[test]
    fn the_steps_match_macos() {
        assert_eq!(TABS, ["Agent", "Permissions", "Voice"]);
        let pages: Vec<_> = Step::ALL.iter().map(|s| (s.key(), s.tab())).collect();
        assert_eq!(
            pages,
            [
                ("agent", Some(0)),
                ("share", Some(0)),
                ("permissions", Some(1)),
                ("voice", Some(2)),
                ("practice", None)
            ]
        );
        assert!(Step::Share.is_gate() && Step::Permissions.is_gate());
        // Done needs the permissions page shown.
        let mut f = Flow::default();
        f.skip(true);
        f.next(true);
        assert!(f.can_finish(true));
        let mut g = Flow::default();
        g.skip(true);
        assert!(!g.can_finish(true));
    }

    #[test]
    fn permission_rows_fold_and_focus() {
        assert_eq!(focus([true, true, true]), [Focus::Done; 3]);
        assert_eq!(
            focus([true, false, false]),
            [Focus::Done, Focus::Current, Focus::Waiting]
        );
        assert_eq!(
            focus([false, true, false]),
            [Focus::Current, Focus::Done, Focus::Waiting]
        );
    }

    #[test]
    fn resume_goes_through_the_gates() {
        assert_eq!(Flow::resume(Some("practice"), false).step, Step::Share);
        assert_eq!(Flow::resume(Some("practice"), true).step, Step::Practice);
        assert_eq!(Flow::resume(Some("voice"), true).step, Step::Voice);
        assert_eq!(Flow::resume(Some("nonsense"), true).step, Step::Agent);
        assert_eq!(Flow::resume(None, true).step, Step::Agent);
    }

    #[test]
    fn the_guide_script() {
        assert_eq!(Guide::at(-1.0), Guide::Idle);
        assert_eq!(Guide::at(0.0), Guide::Asked);
        assert_eq!(Guide::at(2.3), Guide::Typing);
        assert_eq!(Guide::at(100.0), Guide::Done);
        assert!(Guide::Typing.running() && !Guide::Done.running());
    }

    fn setup<'a>(
        flow: &'a Flow,
        provider: &'a str,
        draft: &'a Draft,
        demo: &'a Demo,
        saved: &'a dyn Fn(&str) -> bool,
    ) -> Setup<'a> {
        Setup {
            flow,
            provider,
            model: brain::provider(provider).default_model,
            key_saved: saved,
            recipients: &[],
            disclosure: "Freefall sends your screen and the text of the app you are using to OpenAI, while it is running.",
            disclosure_new: None,
            consent: false,
            draft,
            grants: [true, true, false],
            check: Phase::Idle,
            mode: Mode::Background,
            open_at_sign_in: false,
            show_companion: true,
            hotkey: "Ctrl+Space",
            hotkey_note: None,
            guide: Guide::Idle,
            demo,
            demo_note: None,
            hover: None,
            scroll: 0.0,
            height: HEIGHT,
        }
    }

    #[test]
    fn the_agent_page_asks_for_a_key() {
        let flow = Flow::default();
        let draft = Draft::default();
        let demo = Demo::Idle;
        let none = |_: &str| false;
        let u = setup(&flow, "Anthropic", &draft, &demo, &none);
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        let t = s.texts();
        assert!(t.contains(&"Pick your agent"));
        assert!(t.contains(&"Continue") && t.contains(&"Skip"));
        assert!(t.contains(&"Just looking? Use the Demo model"));
        assert!(s.inputs.iter().any(|i| i.id == FieldId::Key && i.secret));
        assert!(
            s.inputs
                .iter()
                .any(|i| i.id == FieldId::Model && i.value == "claude-haiku-5-5")
        );
        assert!(!s.hits.iter().any(|(_, h)| *h == Hit::CheckKey), "nothing typed yet");
        assert_eq!(s.hits.iter().filter(|(_, h)| matches!(h, Hit::Provider(_))).count(), 6);
        // A key typed: Check and save is offered. A saved key: Replace.
        let draft = Draft {
            value: "sk-x".into(),
            ..Draft::default()
        };
        let u = setup(&flow, "Anthropic", &draft, &demo, &none);
        assert!(
            layout(&u, Ob::new(Appearance::Dark), &Estimate)
                .0
                .hits
                .iter()
                .any(|(_, h)| *h == Hit::CheckKey)
        );
        let saved = |a: &str| a == "ANTHROPIC_API_KEY";
        let draft = Draft::default();
        let u = setup(&flow, "Anthropic", &draft, &demo, &saved);
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&"Key saved in Credential Manager"));
        assert!(s.inputs.iter().all(|i| i.id != FieldId::Key));
        // The Demo model hides the key and the model.
        let u = setup(&flow, "Demo", &draft, &demo, &none);
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&choice::DEMO_LINE));
        assert!(s.inputs.is_empty());
    }

    #[test]
    fn the_share_and_practice_pages() {
        let mut flow = Flow::default();
        flow.skip(false);
        let draft = Draft::default();
        let demo = Demo::Idle;
        let none = |_: &str| false;
        let mut u = setup(&flow, "OpenAI", &draft, &demo, &none);
        u.disclosure_new = Some("New since you last agreed: OpenAI.");
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&"I understand"));
        assert!(s.texts().contains(&"New since you last agreed: OpenAI."));
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::Back));
        flow.next(true);
        let mut u = setup(&flow, "OpenAI", &draft, &demo, &none);
        u.consent = true;
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&"Let Freefall see, hear and act"));
        assert!(s.texts().contains(&"2 of 3 allowed"));
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::OpenPermission(2)));
        assert!(!s.hits.iter().any(|(_, h)| *h == Hit::Skip));
        u.grants = [true; 3];
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&"All allowed"));
        assert!(!s.hits.iter().any(|(_, h)| matches!(h, Hit::OpenPermission(_))));
        flow.next(true);
        let mut u = setup(&flow, "OpenAI", &draft, &demo, &none);
        u.consent = true;
        let (s, _) = layout(&u, Ob::new(Appearance::Light), &Estimate);
        assert!(s.texts().contains(&"Talk to it"));
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::Skip));
        flow.next(true);
        let mut u = setup(&flow, "OpenAI", &draft, &demo, &none);
        u.consent = true;
        let (s, max) = layout(&u, Ob::new(Appearance::Dark), &Estimate);
        assert!(s.texts().contains(&"Done"));
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::TryDryRun));
        assert!(s.hits.iter().any(|(_, h)| *h == Hit::Toggle(Setting::OpenAtSignIn)));
        assert!(max >= 0.0);
        // A short window scrolls, and what is out of view cannot be clicked.
        u.height = 480.0;
        let (s, max) = layout(&u, Ob::new(Appearance::Dark), &Estimate);
        assert!(max > 0.0);
        assert!(s.hits.iter().all(|(r, _)| r.y < 480.0));
    }
}
