//! The window and the Live pill as drawing operations and hit areas, built
//! from the [`Model`]: layout and look are decided here, OS-neutral and
//! tested; `win::ui` only paints the operations with Direct2D and routes
//! clicks to the [`Hit`] under the pointer.

use freefall_client_core::protocol::Mode;

use super::model::{Confirm, Conn, Live, Model, Mood, Role, StatusKind, Task, Turn, Update, mode_note, mode_title};
use super::settings::{Settings, short_device_name};
use super::theme::{Color, Palette, Text, glyph, size};

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub const fn new(x: f32, y: f32, w: f32, h: f32) -> Rect {
        Rect { x, y, w, h }
    }
    pub fn contains(&self, x: f32, y: f32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }
    pub fn right(&self) -> f32 {
        self.x + self.w
    }
    pub fn bottom(&self) -> f32 {
        self.y + self.h
    }
    pub fn cx(&self) -> f32 {
        self.x + self.w / 2.0
    }
    pub fn cy(&self) -> f32 {
        self.y + self.h / 2.0
    }
    pub fn inset(&self, dx: f32, dy: f32) -> Rect {
        Rect::new(
            self.x + dx,
            self.y + dy,
            (self.w - 2.0 * dx).max(0.0),
            (self.h - 2.0 * dy).max(0.0),
        )
    }
    pub fn overlaps(&self, o: &Rect) -> bool {
        self.x < o.right() && o.x < self.right() && self.y < o.bottom() && o.y < self.bottom()
    }
    pub fn intersect(&self, o: &Rect) -> Option<Rect> {
        let (x, y) = (self.x.max(o.x), self.y.max(o.y));
        let (r, b) = (self.right().min(o.right()), self.bottom().min(o.bottom()));
        (r > x && b > y).then(|| Rect::new(x, y, r - x, b - y))
    }
    pub fn union(&self, o: &Rect) -> Rect {
        let (x, y) = (self.x.min(o.x), self.y.min(o.y));
        Rect::new(x, y, self.right().max(o.right()) - x, self.bottom().max(o.bottom()) - y)
    }
    /// The pixels the rectangle touches at `scale` pixels per DIP, inside a
    /// `w` x `h` surface: `[left, top, right, bottom]`.
    pub fn pixels(&self, scale: f32, w: i32, h: i32) -> [i32; 4] {
        let at = |v: f32, max: i32, up: bool| {
            let v = v * scale;
            (if up { v.ceil() } else { v.floor() } as i32).clamp(0, max)
        };
        [
            at(self.x, w, false),
            at(self.y, h, false),
            at(self.right(), w, true),
            at(self.bottom(), h, true),
        ]
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Paint {
    Solid(Color),
    /// Top to bottom.
    Vertical(Color, Color),
    /// From the centre out.
    Radial(Color, Color),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Align {
    Leading,
    Center,
    Trailing,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Op {
    Fill {
        r: Rect,
        radius: f32,
        paint: Paint,
    },
    Stroke {
        r: Rect,
        radius: f32,
        color: Color,
        width: f32,
    },
    Circle {
        cx: f32,
        cy: f32,
        r: f32,
        paint: Paint,
    },
    /// Part of a circle's outline, angles in degrees clockwise from 3 o'clock.
    Arc {
        cx: f32,
        cy: f32,
        r: f32,
        start: f32,
        sweep: f32,
        color: Color,
        width: f32,
    },
    /// Text in `r`: one line cut with an ellipsis, or wrapped to `r.w`.
    Text {
        r: Rect,
        text: String,
        style: Text,
        color: Color,
        align: Align,
        wrap: bool,
    },
    /// The Freefall drop, the brand mark, in a square.
    Drop {
        r: Rect,
        from: Color,
        to: Color,
    },
    Clip(Rect),
    Unclip,
}

impl Op {
    /// The area the op paints, with room for anti-aliasing; None for the
    /// clips, which change what the ops after them paint.
    pub fn bounds(&self) -> Option<Rect> {
        const AA: f32 = 1.0;
        let square = |cx: f32, cy: f32, e: f32| Rect::new(cx - e, cy - e, 2.0 * e, 2.0 * e);
        Some(match self {
            Op::Fill { r, .. } | Op::Stroke { r, .. } => r.inset(-AA, -AA),
            Op::Circle { cx, cy, r, .. } => square(*cx, *cy, r + AA),
            // Round caps reach half the width past the ends.
            Op::Arc { cx, cy, r, width, .. } => square(*cx, *cy, r + width / 2.0 + AA),
            // Glyphs can reach a little past their box (accents, wrapped lines).
            Op::Text { r, .. } => r.inset(-4.0, -4.0),
            Op::Drop { r, .. } => r.inset(-2.0, -2.0),
            Op::Clip(_) | Op::Unclip => return None,
        })
    }
}

/// What has to be painted again between two frames of a scene.
#[derive(Debug, Clone, PartialEq)]
pub enum Damage {
    None,
    /// Paint these again, each with every op that reaches into it.
    Rects(Vec<Rect>),
    Full,
}

/// At most this many rectangles are painted separately.
const MAX_RECTS: usize = 6;
/// Rectangles closer than this are painted as one (the voice's bars).
const NEAR: f32 = 4.0;

/// The damage from the ops `old` to `new` in a surface of `area`. Ops at
/// the same place in both lists are compared one by one; when ops come or
/// go, everything between the common start and the common end counts.
/// Outside the damage every op that paints a pixel is the same in both, in
/// the same order, so the pixel is too. A clip that changes is everything.
pub fn damage(old: &[Op], new: &[Op], area: Rect) -> Damage {
    let mut changed: Vec<&Op> = Vec::new();
    if old.len() == new.len() {
        for (a, b) in old.iter().zip(new) {
            if a != b {
                changed.extend([a, b]);
            }
        }
    } else {
        let same = |(a, b): &(&Op, &Op)| a == b;
        let start = old.iter().zip(new).take_while(same).count();
        let room = old.len().min(new.len()) - start;
        let end = old
            .iter()
            .rev()
            .zip(new.iter().rev())
            .take(room)
            .take_while(same)
            .count();
        changed.extend(&old[start..old.len() - end]);
        changed.extend(&new[start..new.len() - end]);
    }
    if changed.len() > 64 {
        return Damage::Full;
    }
    let mut rects = Vec::new();
    for op in changed {
        let Some(b) = op.bounds() else { return Damage::Full };
        rects.extend(b.intersect(&area));
    }
    if rects.is_empty() {
        return Damage::None;
    }
    // Rectangles that overlap or nearly touch become one, until none do.
    let mut i = 0;
    while i < rects.len() {
        let near = rects[i].inset(-NEAR, -NEAR);
        match (i + 1..rects.len()).find(|j| near.overlaps(&rects[*j])) {
            Some(j) => {
                let r = rects.swap_remove(j);
                rects[i] = rects[i].union(&r);
                i = 0;
            }
            None => i += 1,
        }
    }
    // Too many: join the two that add the least area, until few enough.
    let area_of = |r: &Rect| r.w * r.h;
    while rects.len() > MAX_RECTS {
        let mut best = (f32::MAX, 0, 1);
        for a in 0..rects.len() {
            for b in a + 1..rects.len() {
                let extra = area_of(&rects[a].union(&rects[b])) - area_of(&rects[a]) - area_of(&rects[b]);
                if extra < best.0 {
                    best = (extra, a, b);
                }
            }
        }
        let r = rects.swap_remove(best.2);
        rects[best.1] = rects[best.1].union(&r);
    }
    let painted: f32 = rects.iter().map(|r| r.w * r.h).sum();
    if painted > area.w * area.h * 0.5 {
        Damage::Full
    } else {
        Damage::Rects(rects)
    }
}

/// What a click lands on.
#[derive(Debug, Clone, PartialEq)]
pub enum Hit {
    /// The title bar: drags the window.
    Drag,
    Minimize,
    Close,
    LiveSwitch,
    SpeakSwitch,
    Mode(Mode),
    Field,
    Send,
    Allow(String),
    Deny(String),
    Stop,
    Sharing,
    /// The Drive consent card.
    AllowDrive,
    DenyDrive,
    /// Stop sharing one app: share the full screen.
    FullScreen,
    /// The microphone and speaker pickers.
    Microphone,
    Speaker,
    Retry,
    Clear,
    /// The pill: opens the window.
    Open,
}

/// What the window adds to the model: pointer, focus, scroll.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct View {
    pub hover: Option<Hit>,
    pub pressed: Option<Hit>,
    pub focused: bool,
    pub caret_on: bool,
    /// Conversation scroll, DIPs up from the newest turn.
    pub scroll: f32,
    /// The field's horizontal scroll, DIPs.
    pub field_scroll: f32,
}

/// Text measurement: DirectWrite on Windows, an approximation in tests.
pub trait Measure {
    /// Width and height of `text`, wrapped at `max_w` when `wrap`.
    fn size(&self, text: &str, style: Text, max_w: f32, wrap: bool) -> (f32, f32);
    /// x of the caret before UTF-16 index `at`, from the text's start.
    fn caret_x(&self, text: &str, style: Text, at: usize) -> f32;
    /// UTF-16 index nearest to `x` from the text's start.
    fn index_at(&self, text: &str, style: Text, x: f32) -> usize;
}

#[derive(Debug, Clone, Default)]
pub struct Scene {
    pub ops: Vec<Op>,
    hits: Vec<(Rect, Hit)>,
    /// Where the field's text starts and how wide it is (for clicks and the IME).
    pub field_text: Rect,
    pub caret: Option<Rect>,
    /// Height of the whole conversation, to clamp the scroll.
    pub conversation: f32,
    /// Height of the conversation's visible area.
    pub conversation_view: f32,
}

impl Scene {
    /// The topmost hit area under a point.
    pub fn hit(&self, x: f32, y: f32) -> Option<&Hit> {
        self.hits.iter().rev().find(|(r, _)| r.contains(x, y)).map(|(_, h)| h)
    }
    pub fn hit_rect(&self, hit: &Hit) -> Option<Rect> {
        self.hits.iter().find(|(_, h)| h == hit).map(|(r, _)| *r)
    }
    pub fn texts(&self) -> impl Iterator<Item = &str> {
        self.ops.iter().filter_map(|o| match o {
            Op::Text { text, .. } => Some(text.as_str()),
            _ => None,
        })
    }
    fn hit_area(&mut self, r: Rect, h: Hit) {
        self.hits.push((r, h));
    }
    fn fill(&mut self, r: Rect, radius: f32, paint: Paint) {
        self.ops.push(Op::Fill { r, radius, paint });
    }
    fn solid(&mut self, r: Rect, radius: f32, c: Color) {
        self.fill(r, radius, Paint::Solid(c));
    }
    fn stroke(&mut self, r: Rect, radius: f32, color: Color, width: f32) {
        self.ops.push(Op::Stroke {
            r,
            radius,
            color,
            width,
        });
    }
    fn circle(&mut self, cx: f32, cy: f32, r: f32, paint: Paint) {
        self.ops.push(Op::Circle { cx, cy, r, paint });
    }
    fn text(&mut self, r: Rect, text: impl Into<String>, style: Text, color: Color, align: Align) {
        self.ops.push(Op::Text {
            r,
            text: text.into(),
            style,
            color,
            align,
            wrap: false,
        });
    }
    fn wrapped(&mut self, r: Rect, text: impl Into<String>, style: Text, color: Color) {
        self.ops.push(Op::Text {
            r,
            text: text.into(),
            style,
            color,
            align: Align::Leading,
            wrap: true,
        });
    }
    fn glyph(&mut self, cx: f32, cy: f32, ch: char, style: Text, color: Color) {
        let s = style.size() * 1.6;
        self.text(
            Rect::new(cx - s / 2.0, cy - s / 2.0, s, s),
            ch.to_string(),
            style,
            color,
            Align::Center,
        );
    }
}

const W: f32 = size::WIDTH;
const H: f32 = size::HEIGHT;
const PAD: f32 = size::PAD;

/// The colours of the orb and the drop for a mood.
pub fn mood_colors(p: &Palette, mood: Mood) -> (Color, Color) {
    match mood {
        Mood::Idle => (p.ink3.mix(p.surface, 0.25), p.ink3.mix(p.ink, 0.35)),
        Mood::Waiting => (p.hold.mix(p.on_accent, 0.25), p.hold),
        Mood::Error => (p.cutaway.mix(p.on_accent, 0.25), p.cutaway),
        Mood::Thinking | Mood::Working => (p.canopy_hi, p.canopy_deep.mix(p.sky, 0.25)),
        _ => (p.canopy_hi, p.canopy_deep),
    }
}

/// The orb: a glowing sphere whose halo follows the voice.
fn orb(s: &mut Scene, p: &Palette, m: &Model, cx: f32, cy: f32, r: f32) {
    let mood = m.mood();
    let (hi, deep) = mood_colors(p, mood);
    // At rest while nothing animates, so a repaint for anything else (the
    // caret, a hover) never moves it.
    let t = if m.animating() { m.now as f32 } else { 0.0 };
    let level = match mood {
        Mood::Hearing => m.mic_level,
        Mood::Speaking => m.out_level,
        _ => 0.0,
    };
    // Halo: breathes while listening, swells with the voice.
    let breathe = if mood == Mood::Idle {
        0.0
    } else {
        (t * 2.2).sin() * 0.5 + 0.5
    };
    let halo = r * (1.18 + 0.10 * breathe + 0.45 * level.min(1.0));
    let glow = if mood == Mood::Idle {
        0.0
    } else {
        0.30 + 0.25 * level.min(1.0)
    };
    if glow > 0.0 {
        s.circle(
            cx,
            cy,
            halo + r * 0.25,
            Paint::Radial(deep.alpha(glow), deep.alpha(0.0)),
        );
    }
    // Thinking: a bright arc runs round the sphere.
    if matches!(mood, Mood::Thinking | Mood::Working) {
        s.ops.push(Op::Arc {
            cx,
            cy,
            r: r + 6.0,
            start: (t * 220.0) % 360.0,
            sweep: 90.0,
            color: p.sky.alpha(0.9),
            width: 2.5,
        });
    }
    s.circle(cx, cy, r, Paint::Radial(hi, deep));
    // A soft highlight up and to the left, so it reads as a sphere.
    s.circle(
        cx - r * 0.28,
        cy - r * 0.34,
        r * 0.55,
        Paint::Radial(Color::hexa(0xFFFFFF, 0.42), Color::hexa(0xFFFFFF, 0.0)),
    );
    let ch = match mood {
        Mood::Idle if m.live == Live::Off => glyph::MIC_OFF,
        Mood::Speaking => glyph::VOLUME,
        Mood::Error => glyph::WARNING,
        Mood::Waiting => glyph::SHIELD,
        _ => glyph::MIC,
    };
    let style = if r > 24.0 { Text::Icon } else { Text::IconSmall };
    let s_ = style.size() * if r > 24.0 { 1.5 } else { 1.0 };
    s.text(
        Rect::new(cx - s_, cy - s_, s_ * 2.0, s_ * 2.0),
        ch.to_string(),
        style,
        p.on_accent.alpha(0.95),
        Align::Center,
    );
}

fn switch(s: &mut Scene, p: &Palette, r: Rect, on: bool, hit: Hit) {
    let track = if on {
        Paint::Vertical(p.canopy_hi, p.canopy)
    } else {
        Paint::Solid(if p.dark {
            Color::hexa(0xFFFFFF, 0.16)
        } else {
            Color::hexa(0x15171C, 0.14)
        })
    };
    s.fill(r, r.h / 2.0, track);
    let k = r.h - 6.0;
    let kx = if on { r.right() - 3.0 - k } else { r.x + 3.0 };
    s.circle(
        kx + k / 2.0,
        r.cy() + 0.6,
        k / 2.0 + 0.6,
        Paint::Solid(Color::hexa(0x000000, 0.12)),
    );
    s.circle(kx + k / 2.0, r.cy(), k / 2.0, Paint::Solid(Color::hex(0xFFFFFF)));
    s.hit_area(r.inset(-4.0, -4.0), hit);
}

fn hovered(v: &View, h: &Hit) -> bool {
    v.hover.as_ref() == Some(h)
}

fn button(s: &mut Scene, p: &Palette, v: &View, r: Rect, label: &str, primary: bool, hit: Hit) {
    let hover = hovered(v, &hit);
    let pressed = v.pressed.as_ref() == Some(&hit);
    if primary {
        let top = if hover {
            p.canopy_hi.mix(p.on_accent, 0.1)
        } else {
            p.canopy_hi
        };
        let bottom = if pressed { p.canopy_deep } else { p.canopy };
        s.fill(r, size::BUTTON_RADIUS, Paint::Vertical(top, bottom));
        s.text(r, label, Text::Headline, p.on_accent, Align::Center);
    } else {
        s.solid(
            r,
            size::BUTTON_RADIUS,
            if hover { p.surface.mix(p.ink, 0.04) } else { p.surface },
        );
        s.stroke(r, size::BUTTON_RADIUS, p.hairline_strong, 1.0);
        s.text(r, label, Text::Headline, p.ink, Align::Center);
    }
    s.hit_area(r, hit);
}

/// The whole window, `W` x `H` DIPs.
pub fn window(m: &Model, v: &View, p: &Palette, measure: &dyn Measure, backdrop: bool) -> Scene {
    let mut s = Scene::default();
    if !backdrop {
        s.solid(Rect::new(0.0, 0.0, W, H), 0.0, p.window);
    }
    title_bar(&mut s, m, v, p, measure);
    let mut y = live_card(&mut s, m, v, p, measure, size::TITLE_BAR + 4.0);
    y += 12.0;
    y = notices(&mut s, m, v, p, measure, y);
    let bottom = bottom_block(&mut s, m, v, p, measure);
    conversation(&mut s, m, v, p, measure, y, bottom - 12.0);
    s
}

fn title_bar(s: &mut Scene, m: &Model, v: &View, p: &Palette, measure: &dyn Measure) {
    s.hit_area(Rect::new(0.0, 0.0, W, size::TITLE_BAR), Hit::Drag);
    let (from, to) = mood_colors(p, if m.ready() { Mood::Listening } else { m.mood() });
    s.ops.push(Op::Drop {
        r: Rect::new(PAD, 16.0, 20.0, 20.0),
        from,
        to,
    });
    s.text(
        Rect::new(PAD + 28.0, 14.0, 120.0, 24.0),
        "Freefall",
        Text::Title,
        p.ink,
        Align::Leading,
    );

    // Window buttons, Windows 11 style: hover tint, red on Close.
    let close = Rect::new(W - 46.0, 8.0, 38.0, 36.0);
    let min = Rect::new(W - 86.0, 8.0, 38.0, 36.0);
    for (r, ch, hit) in [(min, glyph::MINIMIZE, Hit::Minimize), (close, glyph::CLOSE, Hit::Close)] {
        let hover = hovered(v, &hit);
        if hover {
            let tint = if hit == Hit::Close {
                p.cutaway
            } else {
                p.ink.alpha(0.07)
            };
            s.solid(r, 8.0, tint);
        }
        let ink = if hover && hit == Hit::Close {
            p.on_accent
        } else {
            p.ink2
        };
        s.glyph(r.cx(), r.cy(), ch, Text::IconSmall, ink);
        s.hit_area(r, hit);
    }

    // Status chip.
    let (word, kind) = m.status();
    let dot = match kind {
        StatusKind::Good => p.landed,
        StatusKind::Busy => p.canopy,
        StatusKind::Hold => p.hold,
        StatusKind::Bad => p.cutaway,
    };
    let (tw, _) = measure.size(word, Text::Caption, 200.0, false);
    let chip = Rect::new(min.x - 10.0 - (tw + 30.0), 15.0, tw + 30.0, 22.0);
    s.solid(chip, 11.0, p.sunken);
    s.circle(chip.x + 12.0, chip.cy(), 3.5, Paint::Solid(dot));
    s.text(
        Rect::new(chip.x + 21.0, chip.y, tw + 4.0, chip.h),
        word,
        Text::Caption,
        p.ink2,
        Align::Leading,
    );
}

fn card(s: &mut Scene, p: &Palette, r: Rect) {
    s.solid(r, size::CARD_RADIUS, p.card);
    s.stroke(r, size::CARD_RADIUS, p.hairline, 1.0);
}

/// The Live card: the orb, its state and the switch. Returns its bottom.
fn live_card(s: &mut Scene, m: &Model, v: &View, p: &Palette, measure: &dyn Measure, y: f32) -> f32 {
    let r = Rect::new(PAD, y, W - 2.0 * PAD, 124.0);
    card(s, p, r);
    let orb_r = size::ORB / 2.0;
    orb(s, p, m, r.x + 18.0 + orb_r, r.cy(), orb_r);
    let tx = r.x + 18.0 + size::ORB + 18.0;
    let sw = Rect::new(r.right() - 18.0 - 48.0, r.y + 24.0, 48.0, 26.0);
    s.text(
        Rect::new(tx, r.y + 18.0, sw.x - tx, 32.0),
        "Live",
        Text::Display,
        p.ink,
        Align::Leading,
    );
    s.text(
        Rect::new(tx, r.y + 50.0, r.right() - 18.0 - tx, 20.0),
        m.live_hint(),
        Text::Callout,
        p.ink2,
        Align::Leading,
    );
    let on = m.live != Live::Off;
    switch(s, p, sw, on, Hit::LiveSwitch);

    // Voice replies, as a chip: on, the agent answers aloud.
    let speak = m.settings.speak;
    let label = if speak { "Voice replies on" } else { "Voice replies off" };
    let (lw, _) = measure.size(label, Text::Caption, 200.0, false);
    let chip = Rect::new(tx - 2.0, r.y + 82.0, lw + 40.0, 26.0);
    let hover = hovered(v, &Hit::SpeakSwitch);
    let fill = match (speak, hover) {
        (true, _) => p.canopy_soft,
        (false, true) => p.ink.alpha(0.07),
        (false, false) => p.sunken,
    };
    s.solid(chip, 13.0, fill);
    let ink = if speak { p.canopy_deep } else { p.ink2 };
    let ink = if p.dark && speak { p.canopy_hi } else { ink };
    s.glyph(
        chip.x + 15.0,
        chip.cy(),
        if speak { glyph::VOLUME } else { glyph::MUTE },
        Text::IconSmall,
        ink,
    );
    s.text(
        Rect::new(chip.x + 28.0, chip.y, lw + 6.0, chip.h),
        label,
        Text::Caption,
        ink,
        Align::Leading,
    );
    s.hit_area(chip, Hit::SpeakSwitch);

    // The voice as five bars while Live is on.
    if on {
        let level = if m.hearing {
            m.mic_level
        } else {
            m.out_level.max(m.mic_level * 0.5)
        };
        let bx = r.right() - 18.0 - 5.0 * 7.0;
        for i in 0..5 {
            let phase = (m.now as f32 * 7.0 + i as f32 * 1.3).sin() * 0.5 + 0.5;
            let h = 4.0 + 18.0 * (level * (0.55 + 0.45 * phase)).min(1.0);
            let bar = Rect::new(bx + i as f32 * 7.0, chip.cy() - h / 2.0, 4.0, h);
            s.solid(bar, 2.0, p.canopy.alpha(0.35 + 0.65 * level.min(1.0)));
        }
    }
    r.bottom()
}

/// Notices, confirmations and the running task, stacked. Returns the next y.
fn notices(s: &mut Scene, m: &Model, v: &View, p: &Palette, measure: &dyn Measure, mut y: f32) -> f32 {
    let w = W - 2.0 * PAD;
    if let Conn::Unreachable(why) = &m.conn {
        let text = format!("Cannot reach the brain at {}. {why}", m.settings.brain);
        let (_, th) = measure.size(&text, Text::Callout, w - 120.0, true);
        let r = Rect::new(PAD, y, w, th.max(20.0) + 24.0);
        s.solid(r, size::CARD_RADIUS, p.cutaway.alpha(0.10));
        s.stroke(r, size::CARD_RADIUS, p.cutaway.alpha(0.35), 1.0);
        s.glyph(r.x + 20.0, r.y + 22.0, glyph::WARNING, Text::IconSmall, p.cutaway);
        s.wrapped(
            Rect::new(r.x + 38.0, r.y + 12.0, w - 120.0, th),
            text,
            Text::Callout,
            p.ink,
        );
        button(
            s,
            p,
            v,
            Rect::new(r.right() - 76.0, r.cy() - 15.0, 64.0, 30.0),
            "Retry",
            false,
            Hit::Retry,
        );
        y = r.bottom() + 10.0;
    } else if let Conn::NoApp(_) = &m.conn {
        let app = m.settings.private.clone().unwrap_or_else(|| "The shared app".into());
        let text = format!(
            "{app} is not open on screen, so Freefall has nothing to see. Open its window (a minimized one \
             cannot be shared), or share the full screen."
        );
        let (_, th) = measure.size(&text, Text::Callout, w - 52.0, true);
        let r = Rect::new(PAD, y, w, th.max(18.0) + 24.0 + 44.0);
        s.solid(r, size::CARD_RADIUS, p.hold.alpha(0.10));
        s.stroke(r, size::CARD_RADIUS, p.hold.alpha(0.45), 1.0);
        s.glyph(r.x + 20.0, r.y + 22.0, glyph::APP, Text::IconSmall, p.hold);
        s.wrapped(
            Rect::new(r.x + 38.0, r.y + 12.0, w - 52.0, th),
            text,
            Text::Callout,
            p.ink,
        );
        let by = r.bottom() - 42.0;
        button(
            s,
            p,
            v,
            Rect::new(r.x + 38.0, by, 120.0, 30.0),
            "Full screen",
            true,
            Hit::FullScreen,
        );
        button(
            s,
            p,
            v,
            Rect::new(r.x + 166.0, by, 120.0, 30.0),
            "Other app",
            false,
            Hit::Sharing,
        );
        y = r.bottom() + 10.0;
    } else if let Some(n) = &m.notice {
        let (_, th) = measure.size(&n.text, Text::Callout, w - 52.0, true);
        let r = Rect::new(PAD, y, w, th.max(18.0) + 20.0);
        let tint = if n.error { p.cutaway } else { p.sky };
        s.solid(r, size::CARD_RADIUS, tint.alpha(0.10));
        s.stroke(r, size::CARD_RADIUS, tint.alpha(0.30), 1.0);
        s.glyph(r.x + 20.0, r.y + 19.0, glyph::WARNING, Text::IconSmall, tint);
        s.wrapped(
            Rect::new(r.x + 38.0, r.y + 10.0, w - 52.0, th),
            n.text.clone(),
            Text::Callout,
            p.ink,
        );
        y = r.bottom() + 10.0;
    }
    if m.drive_prompt {
        let place = match &m.settings.private {
            Some(app) => format!("only in {app}"),
            None => "anywhere on your main screen".into(),
        };
        let text = format!(
            "In Drive, Freefall moves your real pointer and types with your keyboard, {place}. \
             Move the mouse or press a key to take over at any moment, and Esc twice stops everything. \
             Sending, deleting and paying still ask you first."
        );
        let (_, th) = measure.size(&text, Text::Callout, w - 32.0, true);
        let r = Rect::new(PAD, y, w, 40.0 + th + 54.0);
        s.solid(r, size::CARD_RADIUS, p.card);
        s.stroke(r, size::CARD_RADIUS, p.canopy.alpha(0.7), 1.5);
        s.glyph(r.x + 22.0, r.y + 21.0, glyph::SHIELD, Text::IconSmall, p.canopy);
        s.text(
            Rect::new(r.x + 40.0, r.y + 10.0, w - 56.0, 22.0),
            "Let Freefall use your mouse and keyboard?",
            Text::Headline,
            p.ink,
            Align::Leading,
        );
        s.wrapped(
            Rect::new(r.x + 16.0, r.y + 38.0, w - 32.0, th),
            text,
            Text::Callout,
            p.ink2,
        );
        let by = r.bottom() - 46.0;
        button(
            s,
            p,
            v,
            Rect::new(r.x + 16.0, by, 124.0, 32.0),
            "Allow Drive",
            true,
            Hit::AllowDrive,
        );
        button(
            s,
            p,
            v,
            Rect::new(r.x + 148.0, by, 96.0, 32.0),
            "Not now",
            false,
            Hit::DenyDrive,
        );
        y = r.bottom() + 10.0;
    }
    for c in &m.confirms {
        let (_, th) = measure.size(&c.summary, Text::Body, w - 32.0, true);
        let r = Rect::new(PAD, y, w, 34.0 + th + 50.0);
        s.solid(r, size::CARD_RADIUS, p.card);
        s.stroke(r, size::CARD_RADIUS, p.hold.alpha(0.75), 1.5);
        s.glyph(r.x + 22.0, r.y + 21.0, glyph::SHIELD, Text::IconSmall, p.hold);
        s.text(
            Rect::new(r.x + 40.0, r.y + 10.0, w - 120.0, 22.0),
            "Freefall asks first",
            Text::Headline,
            p.ink,
            Align::Leading,
        );
        let left = (c.deadline - m.now).max(0.0).ceil() as i64;
        s.text(
            Rect::new(r.right() - 76.0, r.y + 10.0, 60.0, 22.0),
            format!("{left} s"),
            Text::Mono,
            p.hold,
            Align::Trailing,
        );
        s.wrapped(
            Rect::new(r.x + 16.0, r.y + 36.0, w - 32.0, th),
            c.summary.clone(),
            Text::Body,
            p.ink,
        );
        // Live asks aloud too, where it can hear the answer: by voice or here.
        if m.live == Live::On && m.voice_answers {
            s.text(
                Rect::new(r.x + 228.0, r.bottom() - 44.0, w - 244.0, 32.0),
                "or say \u{201C}go ahead\u{201D}",
                Text::Caption,
                p.ink3,
                Align::Leading,
            );
        }
        let by = r.bottom() - 44.0;
        button(
            s,
            p,
            v,
            Rect::new(r.x + 16.0, by, 96.0, 32.0),
            "Allow",
            true,
            Hit::Allow(c.id.clone()),
        );
        button(
            s,
            p,
            v,
            Rect::new(r.x + 120.0, by, 96.0, 32.0),
            "Deny",
            false,
            Hit::Deny(c.id.clone()),
        );
        y = r.bottom() + 10.0;
    }
    if let Some(t) = &m.task {
        let r = Rect::new(PAD, y, w, 50.0);
        card(s, p, r);
        s.ops.push(Op::Arc {
            cx: r.x + 24.0,
            cy: r.cy(),
            r: 8.0,
            start: (m.now as f32 * 300.0) % 360.0,
            sweep: 260.0,
            color: p.canopy,
            width: 2.2,
        });
        let stop = Rect::new(r.right() - 82.0, r.cy() - 14.0, 70.0, 28.0);
        let el = (m.now - t.started).max(0.0) as i64;
        let clock = format!("{}:{:02}", el / 60, el % 60);
        s.text(
            Rect::new(stop.x - 56.0, r.y, 48.0, r.h),
            clock,
            Text::Mono,
            p.ink2,
            Align::Trailing,
        );
        s.text(
            Rect::new(r.x + 42.0, r.y, stop.x - 56.0 - (r.x + 46.0), r.h),
            t.title.clone(),
            Text::Headline,
            p.ink,
            Align::Leading,
        );
        let hover = hovered(v, &Hit::Stop);
        s.solid(stop, 14.0, if hover { p.cutaway.alpha(0.14) } else { p.surface });
        s.stroke(stop, 14.0, p.hairline_strong, 1.0);
        s.solid(Rect::new(stop.x + 14.0, stop.cy() - 4.0, 8.0, 8.0), 2.0, p.cutaway);
        s.text(
            Rect::new(stop.x + 28.0, stop.y, 36.0, stop.h),
            "Stop",
            Text::Caption,
            p.ink,
            Align::Leading,
        );
        s.hit_area(stop, Hit::Stop);
        y = r.bottom() + 10.0;
    }
    y
}

/// The field, the modes and the footer, from the bottom up. Returns its top.
fn bottom_block(s: &mut Scene, m: &Model, v: &View, p: &Palette, measure: &dyn Measure) -> f32 {
    let w = W - 2.0 * PAD;
    let footer = Rect::new(PAD, H - PAD - 22.0, w, 22.0);
    let devices = Rect::new(PAD, footer.y - 8.0 - 22.0, w, 22.0);
    let note_y = devices.y - 10.0 - 16.0;
    let seg = Rect::new(PAD, note_y - 8.0 - 34.0, w, 34.0);
    let field = Rect::new(PAD, seg.y - 12.0 - 48.0, w, 48.0);

    // Ask field.
    let focus = v.focused;
    if focus {
        s.stroke(
            field.inset(-3.0, -3.0),
            size::FIELD_RADIUS + 3.0,
            p.canopy.alpha(0.22),
            3.0,
        );
    }
    s.solid(
        field,
        size::FIELD_RADIUS,
        if p.dark { Color::hexa(0x0E0F13, 0.55) } else { p.surface },
    );
    s.stroke(
        field,
        size::FIELD_RADIUS,
        if focus { p.canopy.alpha(0.8) } else { p.hairline_strong },
        if focus { 1.5 } else { 1.0 },
    );
    s.hit_area(field, Hit::Field);
    // Mic: Live on and off from the field too.
    let mic = (field.x + 25.0, field.cy());
    let live = m.live != Live::Off;
    let mic_hover = hovered(v, &Hit::LiveSwitch);
    if live {
        s.circle(mic.0, mic.1, 15.0, Paint::Vertical(p.canopy_hi, p.canopy));
    } else {
        s.circle(
            mic.0,
            mic.1,
            15.0,
            Paint::Solid(if mic_hover { p.canopy_soft } else { Color::hexa(0, 0.0) }),
        );
    }
    s.glyph(
        mic.0,
        mic.1,
        glyph::MIC,
        Text::IconSmall,
        if live { p.on_accent } else { p.canopy },
    );
    s.hit_area(Rect::new(field.x + 6.0, field.y + 6.0, 38.0, 36.0), Hit::LiveSwitch);
    // Send.
    let can_send = !m.draft.is_empty() && m.ready();
    let send = (field.right() - 25.0, field.cy());
    if can_send {
        s.circle(send.0, send.1, 15.0, Paint::Vertical(p.canopy_hi, p.canopy));
        s.glyph(send.0, send.1, glyph::SEND, Text::IconSmall, p.on_accent);
        s.hit_area(Rect::new(field.right() - 44.0, field.y + 6.0, 38.0, 36.0), Hit::Send);
    }
    // The text, scrolled so the caret stays in view.
    let text_r = Rect::new(field.x + 48.0, field.y, field.w - 48.0 - 48.0, field.h);
    s.field_text = text_r;
    s.ops.push(Op::Clip(text_r));
    let text = m.draft.text();
    if text.is_empty() {
        let hint = if live {
            "Or type a request"
        } else {
            "Ask Freefall to do something"
        };
        s.text(text_r, hint, Text::Body, p.ink3, Align::Leading);
    } else {
        let x0 = text_r.x - v.field_scroll;
        if let Some((a, b)) = m.draft.selection() {
            let xa = measure.caret_x(text, Text::Body, m.draft.utf16_at(a));
            let xb = measure.caret_x(text, Text::Body, m.draft.utf16_at(b));
            let sel = if focus { p.canopy.alpha(0.28) } else { p.ink.alpha(0.12) };
            s.solid(Rect::new(x0 + xa, field.cy() - 10.0, xb - xa, 20.0), 3.0, sel);
        }
        let (tw, _) = measure.size(text, Text::Body, 10_000.0, false);
        s.text(
            Rect::new(x0, field.y, tw + 8.0, field.h),
            text,
            Text::Body,
            p.ink,
            Align::Leading,
        );
    }
    if focus {
        let cx = text_r.x - v.field_scroll + measure.caret_x(text, Text::Body, m.draft.utf16_at(m.draft.caret()));
        let caret = Rect::new(cx.round(), field.cy() - 10.0, 1.5, 20.0);
        s.caret = Some(caret);
        if v.caret_on {
            s.solid(caret, 0.5, p.canopy);
        }
    }
    s.ops.push(Op::Unclip);

    // Modes, as segments.
    s.solid(seg, 10.0, p.sunken);
    let modes = Model::modes();
    let sw = (seg.w - 4.0) / modes.len() as f32;
    for (i, mode) in modes.iter().enumerate() {
        let r = Rect::new(seg.x + 2.0 + i as f32 * sw, seg.y + 2.0, sw, seg.h - 4.0);
        let on = m.settings.mode == *mode;
        let hit = Hit::Mode(*mode);
        if on {
            s.solid(Rect::new(r.x, r.y + 1.0, r.w, r.h), 8.0, Color::hexa(0x000000, 0.06));
            s.solid(r, 8.0, p.surface);
        } else if hovered(v, &hit) {
            s.solid(r, 8.0, p.ink.alpha(0.05));
        }
        s.text(
            r,
            mode_title(*mode),
            if on { Text::Headline } else { Text::Callout },
            if on { p.ink } else { p.ink2 },
            Align::Center,
        );
        s.hit_area(r, hit);
    }
    s.text(
        Rect::new(PAD + 2.0, note_y, w, 16.0),
        mode_note(m.settings.mode),
        Text::Caption,
        p.ink3,
        Align::Leading,
    );

    // The microphone and the speaker, then what is shared and how to stop.
    let mic = short_device_name(&Settings::device_name(&m.settings.mic));
    let speaker = short_device_name(&Settings::device_name(&m.settings.speaker));
    let half = (w - 8.0) / 2.0;
    let mic_r = Rect::new(devices.x - 6.0, devices.y, half, devices.h);
    picker(s, p, v, measure, mic_r, glyph::MIC, &mic, Hit::Microphone);
    let speaker_r = Rect::new(devices.x + half + 2.0, devices.y, half, devices.h);
    picker(s, p, v, measure, speaker_r, glyph::VOLUME, &speaker, Hit::Speaker);
    let sharing = m.settings.sharing();
    let (sw_, _) = measure.size(&sharing, Text::Caption, 240.0, false);
    let icon = if m.settings.private.is_some() {
        glyph::APP
    } else {
        glyph::SCREEN
    };
    let share = Rect::new(footer.x - 6.0, footer.y - 2.0, sw_ + 54.0, footer.h + 4.0);
    picker(s, p, v, measure, share, icon, &sharing, Hit::Sharing);
    let hint = "stops everything";
    let (hw, _) = measure.size(hint, Text::Caption, 200.0, false);
    let hx = footer.right() - hw;
    s.text(
        Rect::new(hx, footer.y, hw + 2.0, footer.h),
        hint,
        Text::Caption,
        p.ink3,
        Align::Leading,
    );
    let mut kx = hx - 6.0;
    for _ in 0..2 {
        let k = Rect::new(kx - 30.0, footer.cy() - 10.0, 30.0, 20.0);
        s.solid(k, 5.0, p.surface);
        s.stroke(k, 5.0, p.hairline_strong, 1.0);
        s.text(k, "Esc", Text::Mono, p.ink2, Align::Center);
        kx = k.x - 4.0;
    }
    field.y
}

/// A small menu button: icon, label (cut to fit), chevron.
#[allow(clippy::too_many_arguments)]
fn picker(s: &mut Scene, p: &Palette, v: &View, measure: &dyn Measure, r: Rect, icon: char, label: &str, hit: Hit) {
    if hovered(v, &hit) {
        s.solid(r, 8.0, p.ink.alpha(0.06));
    }
    s.glyph(r.x + 14.0, r.cy(), icon, Text::IconSmall, p.ink2);
    let (lw, _) = measure.size(label, Text::Caption, r.w, false);
    let lw = lw.min(r.w - 26.0 - 24.0);
    s.text(
        Rect::new(r.x + 26.0, r.y, lw + 2.0, r.h),
        label,
        Text::Caption,
        p.ink2,
        Align::Leading,
    );
    s.glyph(
        r.x + 26.0 + lw + 12.0,
        r.cy() + 1.0,
        glyph::CHEVRON_DOWN,
        Text::IconSmall,
        p.ink3,
    );
    s.hit_area(r, hit);
}

/// The conversation between `top` and `bottom`, newest at the bottom.
fn conversation(s: &mut Scene, m: &Model, v: &View, p: &Palette, measure: &dyn Measure, top: f32, bottom: f32) {
    let w = W - 2.0 * PAD;
    let head = Rect::new(PAD + 2.0, top, w, 18.0);
    s.text(head, "Conversation", Text::Caption, p.ink3, Align::Leading);
    if !m.turns.is_empty() {
        let r = Rect::new(W - PAD - 44.0, top - 3.0, 44.0, 24.0);
        let hover = hovered(v, &Hit::Clear);
        s.text(
            r,
            "Clear",
            Text::Caption,
            if hover { p.ink } else { p.ink3 },
            Align::Trailing,
        );
        s.hit_area(r, Hit::Clear);
    }
    let area = Rect::new(0.0, top + 24.0, W, (bottom - top - 24.0).max(0.0));
    s.conversation_view = area.h;
    if m.turns.is_empty() {
        let lines = if m.live == Live::Off {
            [
                "Turn on Live and just talk.",
                "Freefall listens, answers out loud and stops when you talk over it.",
            ]
        } else {
            ["Listening.", "Ask for something, or ask a question about your screen."]
        };
        let cy = area.cy();
        let (from, to) = mood_colors(p, Mood::Listening);
        s.ops.push(Op::Drop {
            r: Rect::new(W / 2.0 - 22.0, cy - 92.0, 44.0, 44.0),
            from: from.alpha(0.35),
            to: to.alpha(0.35),
        });
        s.text(
            Rect::new(PAD, cy - 30.0, w, 22.0),
            lines[0],
            Text::Headline,
            p.ink2,
            Align::Center,
        );
        let (_, th) = measure.size(lines[1], Text::Callout, w - 60.0, true);
        s.ops.push(Op::Text {
            r: Rect::new(PAD + 30.0, cy - 4.0, w - 60.0, th),
            text: lines[1].into(),
            style: Text::Callout,
            color: p.ink3,
            align: Align::Center,
            wrap: true,
        });
        return;
    }
    // Lay the turns out from the bottom up, then shift by the scroll.
    let max_w = (w * 0.80).round();
    let mut laid = Vec::new();
    let mut total = 0.0;
    for t in m.turns.iter().rev() {
        let text = if t.cut {
            format!("{} \u{2014}", t.text)
        } else {
            t.text.clone()
        };
        let (tw, th) = measure.size(&text, Text::Body, max_w - 26.0, true);
        let bw = (tw + 26.0).min(max_w).max(44.0);
        let bh = th + 18.0;
        total += bh + 8.0;
        laid.push((t, text, bw, bh, total));
    }
    s.conversation = total;
    let scroll = v.scroll.clamp(0.0, (total - area.h).max(0.0));
    s.ops.push(Op::Clip(area));
    for (t, text, bw, bh, from_bottom) in laid {
        let y = area.bottom() - from_bottom + 8.0 + scroll;
        if y > area.bottom() || y + bh < area.y {
            continue;
        }
        let x = if t.role == Role::User { W - PAD - bw } else { PAD };
        let r = Rect::new(x, y, bw, bh);
        let ink = if t.cut {
            p.ink3
        } else if t.partial {
            p.ink2
        } else {
            p.ink
        };
        // Dark: the user's turns in solid Freefall orange (a tint reads as
        // brown on near-black); light: a soft peach.
        let ink = if t.role == Role::User && p.dark && !t.cut {
            p.on_accent
        } else {
            ink
        };
        match t.role {
            Role::User if p.dark => {
                s.fill(
                    r,
                    size::BUBBLE_RADIUS,
                    Paint::Vertical(p.canopy.mix(p.canopy_deep, 0.35), p.canopy_deep.mix(p.window, 0.12)),
                );
            }
            Role::User => {
                s.solid(r, size::BUBBLE_RADIUS, p.canopy_soft);
            }
            Role::Agent => {
                s.solid(r, size::BUBBLE_RADIUS, p.card);
                s.stroke(r, size::BUBBLE_RADIUS, p.hairline, 1.0);
            }
        }
        s.wrapped(
            Rect::new(r.x + 13.0, r.y + 9.0, bw - 26.0, bh - 18.0),
            text,
            Text::Body,
            ink,
        );
    }
    s.ops.push(Op::Unclip);
}

/// The floating Live pill, shown while Live is on and the window is not.
/// The pill's lines: what it says on top (the mood, or the question) and
/// under it (the last turn, or how to answer).
fn pill_lines(m: &Model) -> (String, String) {
    match m.confirms.first() {
        // The window may be hidden (Drive gets out of the way), so the
        // question and how to answer it are here. In Drive the pill lets
        // clicks through: no buttons, the tray opens the window.
        Some(c) => {
            let left = (c.deadline - m.now).max(0.0).ceil() as i64;
            let how = if m.live == Live::On && m.voice_answers {
                "Say \u{201C}go ahead\u{201D} or \u{201C}no\u{201D}"
            } else if m.settings.mode == Mode::Drive {
                "Open Freefall from the tray"
            } else {
                "Click here to answer"
            };
            (format!("Allow: {}", c.summary), format!("{how} \u{00b7} {left} s"))
        }
        None => (
            m.mood().word().to_string(),
            m.turns
                .last()
                .map(|t| t.text.clone())
                .unwrap_or_else(|| "Just talk. Esc twice stops everything.".into()),
        ),
    }
}

/// Lines the pill gives its top line (a question can be long) and the
/// line under it (a whole reply, while the window is hidden).
const PILL_HEAD_LINES: f32 = 3.0;
const PILL_TEXT_LINES: f32 = 6.0;
/// Where the pill's text goes, and how wide it is.
const PILL_TEXT_X: f32 = 54.0;
const PILL_TEXT_W: f32 = size::PILL_WIDTH - 6.0 - 40.0 - 6.0 - PILL_TEXT_X;

/// `text` as it fits in `lines` lines of `style`, wrapped: whole, or its
/// end after "…" when it is longer (a reply grows at its end), or its
/// start before "…" (`keep_start`, a question). With its height.
fn fit(measure: &dyn Measure, text: &str, style: Text, lines: f32, keep_start: bool) -> (String, f32) {
    let one = measure.size("Ag", style, PILL_TEXT_W, true).1.max(1.0);
    let room = one * lines + 0.5;
    let (_, h) = measure.size(text, style, PILL_TEXT_W, true);
    if h <= room {
        return (text.to_string(), h.max(one));
    }
    let words: Vec<&str> = text.split_whitespace().collect();
    for n in (1..words.len()).rev() {
        let t = if keep_start {
            format!("{}\u{2026}", words[..n].join(" "))
        } else {
            format!("\u{2026}{}", words[words.len() - n..].join(" "))
        };
        let (_, h) = measure.size(&t, style, PILL_TEXT_W, true);
        if h <= room {
            return (t, h);
        }
    }
    (text.chars().take(40).collect(), one)
}

/// The pill's height: it grows upward with what it has to say.
pub fn pill_height(m: &Model, measure: &dyn Measure) -> f32 {
    pill_layout(m, measure).4
}

/// The pill's top line and its height, the line under it and its height,
/// and the whole pill's height.
fn pill_layout(m: &Model, measure: &dyn Measure) -> (String, f32, String, f32, f32) {
    let (head, line) = pill_lines(m);
    let (head, hh) = fit(measure, &head, Text::Headline, PILL_HEAD_LINES, true);
    let (line, lh) = fit(measure, &line, Text::Caption, PILL_TEXT_LINES, false);
    // One line of each is the pill as it always was: 60 high.
    let one_head = measure.size("Ag", Text::Headline, PILL_TEXT_W, true).1;
    let one_line = measure.size("Ag", Text::Caption, PILL_TEXT_W, true).1;
    let grow = (hh - one_head).max(0.0) + (lh - one_line).max(0.0);
    (head, hh, line, lh, (size::PILL_HEIGHT + grow).ceil())
}

pub fn pill(m: &Model, v: &View, p: &Palette, measure: &dyn Measure) -> Scene {
    let mut s = Scene::default();
    let (head, hh, line, lh, height) = pill_layout(m, measure);
    let r = Rect::new(0.0, 0.0, size::PILL_WIDTH, height);
    let shell = r.inset(6.0, 6.0);
    // Round at the ends while it is one line high, a card once it grows.
    let radius = (shell.h / 2.0).min(24.0);
    s.solid(shell.inset(-1.0, -1.0), radius + 1.0, Color::hexa(0x000000, 0.10));
    s.solid(shell, radius, p.surface.alpha(0.96));
    s.stroke(shell, radius, p.hairline_strong, 1.0);
    s.hit_area(shell, Hit::Open);
    // The orb and the button stay where they are on a one-line pill.
    let cy = shell.y + 24.0;
    orb(&mut s, p, m, shell.x + 24.0, cy, 15.0);
    let tx = PILL_TEXT_X;
    let close = Rect::new(shell.right() - 40.0, cy - 14.0, 28.0, 28.0);
    let head_y = shell.y + 4.0;
    let line_y = head_y + hh.max(20.0) - 1.0;
    s.wrapped(
        Rect::new(tx, head_y, PILL_TEXT_W, hh.max(20.0)),
        head,
        Text::Headline,
        p.ink,
    );
    s.wrapped(
        Rect::new(tx, line_y, PILL_TEXT_W, lh.max(18.0)),
        line,
        Text::Caption,
        p.ink2,
    );
    // Live on: the button turns it off. A task alone: the button stops it.
    let (hit, ch) = if m.live == Live::Off {
        (Hit::Stop, glyph::STOP)
    } else {
        (Hit::LiveSwitch, glyph::MIC_OFF)
    };
    if hovered(v, &hit) {
        s.circle(close.cx(), close.cy(), 14.0, Paint::Solid(p.ink.alpha(0.08)));
    }
    let tint = if hit == Hit::Stop { p.cutaway } else { p.ink2 };
    s.glyph(close.cx(), close.cy(), ch, Text::IconSmall, tint);
    s.hit_area(close, hit);
    s
}

/// A believable window for `--shot` and the tests: a conversation, a task
/// and a confirmation with Live on; nothing yet with it off.
pub fn demo(live: bool) -> Model {
    let mut m = Model::new(Settings::default());
    m.apply(Update::Connected {
        brain: "freefall/0.2".into(),
    });
    m.now = 12.0;
    if live {
        m.live = Live::On;
        m.turns = vec![
            Turn {
                role: Role::User,
                text: "What's on my screen right now?".into(),
                partial: false,
                cut: false,
            },
            Turn {
                role: Role::Agent,
                text: "A text editor with a draft email to the team. Want me to read it to you, or send it?".into(),
                partial: false,
                cut: true,
            },
            Turn {
                role: Role::User,
                text: "Send it".into(),
                partial: false,
                cut: false,
            },
        ];
        m.task = Some(Task {
            id: "1".into(),
            title: "Send the draft email".into(),
            started: 4.0,
        });
        m.confirms.push(Confirm {
            id: "c1".into(),
            summary: "press return (send) in Mail".into(),
            deadline: 50.0,
        });
        m.speaking = true;
        m.out_level = 0.6;
        m.voice_answers = true;
    }
    m
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::app::model::{Turn, Update};

    /// Monospace stand-in for DirectWrite: 0.55 em per char, 1.4 em lines.
    pub struct Mono;

    impl Measure for Mono {
        fn size(&self, text: &str, style: Text, max_w: f32, wrap: bool) -> (f32, f32) {
            let cw = style.size() * 0.55;
            let line = style.size() * 1.4;
            let w = text.chars().count() as f32 * cw;
            if wrap && w > max_w {
                let per = (max_w / cw).floor().max(1.0);
                let lines = (text.chars().count() as f32 / per).ceil();
                (max_w, lines * line)
            } else {
                (w, line)
            }
        }
        fn caret_x(&self, _: &str, style: Text, at: usize) -> f32 {
            at as f32 * style.size() * 0.55
        }
        fn index_at(&self, text: &str, style: Text, x: f32) -> usize {
            ((x / (style.size() * 0.55)).round().max(0.0) as usize).min(text.encode_utf16().count())
        }
    }

    #[test]
    fn the_window_shows_live_the_conversation_and_the_controls() {
        let p = Palette::new(false);
        let m = demo(true);
        let s = window(&m, &View::default(), &p, &Mono, true);
        let texts: Vec<&str> = s.texts().collect();
        for want in [
            "Freefall",
            "Live",
            "Waiting for you",
            "Voice replies on",
            "Freefall asks first",
            "Allow",
            "Deny",
            "Send the draft email",
            "Stop",
            "Send it",
            "Dry-run",
            "Background",
            "Guide",
            "Drive",
            "Full screen",
            "stops everything",
        ] {
            assert!(texts.contains(&want), "{want:?} missing from {texts:?}");
        }
        assert!(
            texts.iter().any(|t| t.ends_with('\u{2014}')),
            "the cut-off reply shows that it was cut"
        );
        // Every control can be clicked where it is drawn.
        for hit in [
            Hit::LiveSwitch,
            Hit::SpeakSwitch,
            Hit::Allow("c1".into()),
            Hit::Deny("c1".into()),
            Hit::Stop,
            Hit::Mode(Mode::Guide),
            Hit::Sharing,
            Hit::Microphone,
            Hit::Speaker,
            Hit::Close,
            Hit::Minimize,
            Hit::Field,
        ] {
            let r = s.hit_rect(&hit).unwrap_or_else(|| panic!("{hit:?} has no area"));
            assert_eq!(s.hit(r.cx(), r.cy()), Some(&hit), "{hit:?}");
            assert!(
                r.x >= 0.0 && r.right() <= W && r.y >= 0.0 && r.bottom() <= H,
                "{hit:?} {r:?}"
            );
        }
        assert_eq!(s.hit(W / 2.0, 20.0), Some(&Hit::Drag));
        assert!(s.hit_rect(&Hit::Send).is_none(), "nothing to send");
    }

    #[test]
    fn idle_shows_the_way_in_and_problems_say_what_to_do() {
        let p = Palette::new(true);
        let mut m = demo(false);
        let s = window(&m, &View::default(), &p, &Mono, false);
        assert!(s.texts().any(|t| t == "Turn on Live and just talk."));
        assert!(s.texts().any(|t| t == "Turn on to talk hands-free"));
        assert!(matches!(s.ops[0], Op::Fill { .. }), "a solid window without Mica");
        m.apply(Update::Unreachable("connection refused".into()));
        let s = window(&m, &View::default(), &p, &Mono, true);
        assert!(s.texts().any(|t| t.starts_with("Cannot reach the brain")));
        assert!(s.hit_rect(&Hit::Retry).is_some());
        m.apply(Update::Connected { brain: "b".into() });
        m.draft.insert("type Ada");
        let v = View {
            focused: true,
            caret_on: true,
            ..View::default()
        };
        let s = window(&m, &v, &p, &Mono, true);
        assert!(s.hit_rect(&Hit::Send).is_some());
        let caret = s.caret.expect("a focused field has a caret");
        assert!(caret.x > s.field_text.x, "after the text");
    }

    #[test]
    fn a_shared_app_that_is_not_open_says_so_and_offers_the_full_screen() {
        let p = Palette::new(false);
        let mut m = demo(false);
        m.settings.private = Some("chrome".into());
        m.apply(Update::NoApp("no visible window of an app named \"chrome\"".into()));
        let s = window(&m, &View::default(), &p, &Mono, true);
        assert!(s.texts().any(|t| t.starts_with("chrome is not open on screen")));
        assert!(
            !s.texts().any(|t| t.starts_with("Cannot reach the brain")),
            "the brain is fine"
        );
        assert!(s.texts().any(|t| t == "App not open"));
        for hit in [Hit::FullScreen, Hit::Sharing] {
            let r = s.hit_rect(&hit).unwrap();
            assert_eq!(s.hit(r.cx(), r.cy()), Some(&hit));
        }
    }

    #[test]
    fn drive_asks_first_in_the_window() {
        let p = Palette::new(false);
        let mut m = demo(false);
        m.settings.private = Some("notepad".into());
        m.drive_prompt = true;
        let s = window(&m, &View::default(), &p, &Mono, true);
        assert!(s.texts().any(|t| t == "Let Freefall use your mouse and keyboard?"));
        assert!(
            s.texts()
                .any(|t| t.contains("only in notepad") && t.contains("Esc twice"))
        );
        m.settings.private = None;
        let s = window(&m, &View::default(), &p, &Mono, true);
        assert!(s.texts().any(|t| t.contains("anywhere on your main screen")));
        for hit in [Hit::AllowDrive, Hit::DenyDrive, Hit::Mode(Mode::Drive)] {
            let r = s.hit_rect(&hit).unwrap();
            assert_eq!(s.hit(r.cx(), r.cy()), Some(&hit), "{hit:?}");
        }
    }

    #[test]
    fn the_conversation_scrolls_within_its_area() {
        let p = Palette::new(false);
        let mut m = demo(true);
        m.confirms.clear();
        for i in 0..40 {
            m.turns.push(Turn {
                role: if i % 2 == 0 { Role::User } else { Role::Agent },
                text: format!("turn {i} with a few words in it"),
                partial: false,
                cut: false,
            });
        }
        let s = window(&m, &View::default(), &p, &Mono, true);
        assert!(s.conversation > s.conversation_view);
        assert!(s.texts().any(|t| t == "turn 39 with a few words in it"));
        assert!(
            !s.texts().any(|t| t == "turn 0 with a few words in it"),
            "old turns are off view"
        );
        let up = View {
            scroll: 1e6,
            ..View::default()
        };
        let s = window(&m, &up, &p, &Mono, true);
        assert!(
            s.texts().any(|t| t == "What's on my screen right now?"),
            "scrolled to the top"
        );
    }

    #[test]
    fn the_pill_says_what_live_is_doing() {
        let p = Palette::new(false);
        let mut m = demo(true);
        m.confirms.clear();
        let s = pill(&m, &View::default(), &p, &Mono);
        assert!(s.texts().any(|t| t == "Speaking"));
        assert!(s.texts().any(|t| t == "Send it"));
        let r = s.hit_rect(&Hit::LiveSwitch).unwrap();
        assert_eq!(s.hit(r.cx(), r.cy()), Some(&Hit::LiveSwitch));
        assert_eq!(s.hit(60.0, 30.0), Some(&Hit::Open));
        let mut task_only = demo(true);
        task_only.live = Live::Off;
        task_only.confirms.clear();
        let s = pill(&task_only, &View::default(), &p, &Mono);
        assert!(s.hit_rect(&Hit::Stop).is_some() && s.hit_rect(&Hit::LiveSwitch).is_none());
        assert!(s.texts().any(|t| t == "Thinking"));
    }

    #[test]
    fn the_pill_asks_the_question_and_says_how_to_answer() {
        let p = Palette::new(false);
        let mut m = demo(true);
        m.settings.mode = Mode::Drive;
        let texts =
            |m: &Model| -> Vec<String> { pill(m, &View::default(), &p, &Mono).texts().map(String::from).collect() };
        // 38 s left of the demo's countdown.
        let t = texts(&m);
        assert!(t.contains(&"Allow: press return (send) in Mail".to_string()), "{t:?}");
        assert!(
            t.contains(&"Say \u{201C}go ahead\u{201D} or \u{201C}no\u{201D} \u{00b7} 38 s".to_string()),
            "{t:?}"
        );
        // Live off in Drive: the pill lets clicks through, the tray opens the window.
        m.live = Live::Off;
        let t = texts(&m);
        assert!(
            t.contains(&"Open Freefall from the tray \u{00b7} 38 s".to_string()),
            "{t:?}"
        );
        let s = pill(&m, &View::default(), &p, &Mono);
        assert!(s.hit_rect(&Hit::Allow("c1".into())).is_none() && s.hit_rect(&Hit::Deny("c1".into())).is_none());
        m.settings.mode = Mode::Guide;
        assert!(texts(&m).contains(&"Click here to answer \u{00b7} 38 s".to_string()));
    }

    #[test]
    fn only_a_backend_that_listens_is_offered_a_spoken_answer() {
        let p = Palette::new(false);
        let say = |t: &str| t.contains("go ahead");
        let mut m = demo(true);
        assert!(window(&m, &View::default(), &p, &Mono, true).texts().any(say));
        // Gemini (the default) and every other remote backend take no spoken answer.
        m.voice_answers = false;
        assert!(
            !window(&m, &View::default(), &p, &Mono, true).texts().any(say),
            "the card"
        );
        let pill_texts =
            |m: &Model| -> Vec<String> { pill(m, &View::default(), &p, &Mono).texts().map(String::from).collect() };
        assert!(pill_texts(&m).contains(&"Click here to answer \u{00b7} 38 s".to_string()));
        m.settings.mode = Mode::Drive;
        let t = pill_texts(&m);
        assert!(
            t.contains(&"Open Freefall from the tray \u{00b7} 38 s".to_string()),
            "{t:?}"
        );
        assert!(!t.iter().any(|t| say(t)));
    }

    /// Every point where the ops that paint it differ between two scenes
    /// lies in the damage. Checked on a grid of points, with the clips.
    fn assert_damage_covers(old: &Scene, new: &Scene, d: &Damage) {
        let area = Rect::new(0.0, 0.0, W, H);
        let at = |ops: &[Op], x: f32, y: f32| -> Vec<Op> {
            let mut clips: Vec<Rect> = Vec::new();
            let mut out = Vec::new();
            for op in ops {
                match op {
                    Op::Clip(r) => clips.push(*r),
                    Op::Unclip => {
                        clips.pop();
                    }
                    _ => {
                        let inside = op.bounds().is_some_and(|b| b.contains(x, y));
                        if inside && clips.iter().all(|c| c.contains(x, y)) {
                            out.push(op.clone());
                        }
                    }
                }
            }
            out
        };
        let mut y = 0.5;
        while y < H {
            let mut x = 0.5;
            while x < W {
                if at(&old.ops, x, y) != at(&new.ops, x, y) {
                    let covered = match d {
                        Damage::Full => true,
                        Damage::None => false,
                        Damage::Rects(rs) => rs.iter().any(|r| r.contains(x, y)),
                    };
                    assert!(covered, "({x}, {y}) changed but is not in {d:?}");
                }
                x += 3.0;
            }
            y += 3.0;
        }
        let _ = area;
    }

    fn many_turns(m: &mut Model, n: usize) {
        for i in 0..n {
            m.turns.push(Turn {
                role: if i % 2 == 0 { Role::User } else { Role::Agent },
                text: format!("turn {i}: I can see your browser with three tabs open."),
                partial: false,
                cut: false,
            });
        }
    }

    #[test]
    fn only_what_moves_is_painted_again() {
        let p = Palette::new(true);
        let area = Rect::new(0.0, 0.0, W, H);
        let mut m = demo(true);
        many_turns(&mut m, 57);
        m.hearing = true;
        let v = View::default();
        let a = window(&m, &v, &p, &Mono, true);
        assert_eq!(damage(&a.ops, &a.ops, area), Damage::None);
        // A 60th of a second later, the voice a little louder.
        m.now += 1.0 / 60.0;
        m.mic_level = 0.4;
        let b = window(&m, &v, &p, &Mono, true);
        let d = damage(&a.ops, &b.ops, area);
        assert_damage_covers(&a, &b, &d);
        let Damage::Rects(rs) = &d else { panic!("{d:?}") };
        let painted: f32 = rs.iter().map(|r| r.w * r.h).sum();
        assert!(painted < 0.2 * W * H, "{painted} of {}: {rs:?}", W * H);
        // The orb, its bars and the task's arc; never the conversation.
        let top = a.hit_rect(&Hit::Clear).unwrap().bottom();
        let orb = Rect::new(PAD, size::TITLE_BAR, size::ORB + 36.0, 124.0);
        assert!(rs.iter().any(|r| r.overlaps(&orb)));
        assert!(
            rs.iter().all(|r| r.bottom() <= top || r.y >= a.field_text.bottom()),
            "{rs:?}"
        );
    }

    #[test]
    fn the_damage_holds_whatever_changes() {
        let p = Palette::new(false);
        let area = Rect::new(0.0, 0.0, W, H);
        let mut m = demo(true);
        many_turns(&mut m, 12);
        let focused = View {
            focused: true,
            caret_on: true,
            ..View::default()
        };
        let mut steps: Vec<(Model, View)> = vec![(m.clone(), View::default())];
        let mut next = |f: &dyn Fn(&mut Model, &mut View)| {
            let (mut m, mut v) = steps.last().unwrap().clone();
            f(&mut m, &mut v);
            steps.push((m, v));
        };
        next(&|_, v| *v = focused.clone());
        next(&|_, v| v.caret_on = false);
        next(&|m, _| m.draft.insert("open the menu"));
        next(&|_, v| v.hover = Some(Hit::Allow("c1".into())));
        next(&|m, _| m.confirms.clear());
        next(&|m, _| m.note("No speech heard", true));
        next(&|m, _| {
            m.turns.push(Turn {
                role: Role::Agent,
                text: "Done.".into(),
                partial: true,
                cut: false,
            })
        });
        next(&|m, _| m.turns.last_mut().unwrap().text.push_str(" It is sent."));
        next(&|_, v| v.scroll = 120.0);
        next(&|m, _| {
            m.task = None;
            m.live = Live::Off;
        });
        let mut rects = 0;
        for pair in steps.windows(2) {
            let a = window(&pair[0].0, &pair[0].1, &p, &Mono, true);
            let b = window(&pair[1].0, &pair[1].1, &p, &Mono, true);
            let d = damage(&a.ops, &b.ops, area);
            assert_damage_covers(&a, &b, &d);
            rects += matches!(d, Damage::Rects(_)) as usize;
        }
        assert!(rects >= 4, "small changes stay small");
        // The caret blinking repaints the caret, not the window.
        let a = window(&steps[1].0, &steps[1].1, &p, &Mono, true);
        let b = window(&steps[2].0, &steps[2].1, &p, &Mono, true);
        let Damage::Rects(rs) = damage(&a.ops, &b.ops, area) else {
            panic!()
        };
        let caret = a.caret.unwrap();
        assert!(rs.len() == 1 && rs[0].overlaps(&caret) && rs[0].w < 10.0, "{rs:?}");
    }

    #[test]
    fn a_clip_that_changes_repaints_what_it_held() {
        let area = Rect::new(0.0, 0.0, W, H);
        let x = Op::Fill {
            r: Rect::new(0.0, 0.0, 200.0, 200.0),
            radius: 0.0,
            paint: Paint::Solid(Color::hex(0x336699)),
        };
        let clipped = |r: Rect| Scene {
            ops: vec![Op::Clip(r), x.clone(), Op::Unclip],
            ..Scene::default()
        };
        let (a, b) = (
            clipped(Rect::new(0.0, 0.0, 50.0, 50.0)),
            clipped(Rect::new(0.0, 0.0, 100.0, 100.0)),
        );
        let d = damage(&a.ops, &b.ops, area);
        assert_damage_covers(&a, &b, &d);
        assert_eq!(d, Damage::Full);
    }

    #[test]
    fn nothing_moves_while_nothing_animates() {
        let p = Palette::new(false);
        let area = Rect::new(0.0, 0.0, W, H);
        let mut m = demo(false);
        // An error and a notice: the orb shows them but rests.
        m.apply(Update::Unreachable("connection refused".into()));
        m.note("No speech heard", true);
        assert!(!m.animating());
        let a = window(&m, &View::default(), &p, &Mono, true);
        m.now += 0.37;
        let b = window(&m, &View::default(), &p, &Mono, true);
        assert_eq!(damage(&a.ops, &b.ops, area), Damage::None);
        assert_eq!(
            damage(
                &pill(&m, &View::default(), &p, &Mono).ops,
                &pill(&m, &View::default(), &p, &Mono).ops,
                Rect::new(0.0, 0.0, size::PILL_WIDTH, pill_height(&m, &Mono))
            ),
            Damage::None
        );
    }

    #[test]
    fn rectangles_meet_whole_pixels() {
        let r = Rect::new(10.25, 20.0, 5.0, 4.5);
        assert_eq!(r.pixels(1.5, 100, 100), [15, 30, 23, 37]);
        assert_eq!(
            Rect::new(-3.0, 95.0, 20.0, 20.0).pixels(1.0, 100, 100),
            [0, 95, 17, 100]
        );
        assert_eq!(
            r.union(&Rect::new(0.0, 0.0, 1.0, 1.0)),
            Rect::new(0.0, 0.0, 15.25, 24.5)
        );
        assert!(r.intersect(&Rect::new(0.0, 0.0, 10.0, 10.0)).is_none());
    }
}
