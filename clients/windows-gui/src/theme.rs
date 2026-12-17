//! Freefall design tokens and small widgets, ported from the macOS Swift UI
//! (`app/Sources/FreefallClient/UI/Theme.swift` and `Components.swift`).

use egui::{
    Color32, CornerRadius, FontId, Frame, Margin, Pos2, Response, RichText, Sense, Shape, Stroke,
    StrokeKind, Ui, Vec2,
};

// The full design-token set, ported from the macOS Swift UI; a few colours
// are for views this build does not draw yet.
#[allow(dead_code)]
#[derive(Clone, Copy)]
pub struct Pal {
    pub dark: bool,
    pub canopy: Color32,
    pub canopy_hi: Color32,
    pub canopy_deep: Color32,
    pub canopy_soft: Color32,
    pub sky: Color32,
    pub hold: Color32,
    pub cutaway: Color32,
    pub landed: Color32,
    pub ink: Color32,
    pub ink2: Color32,
    pub ink3: Color32,
    pub hairline: Color32,
    pub hairline_strong: Color32,
    pub surface: Color32,
    pub surface_sunken: Color32,
    pub window_bg: Color32,
}

fn rgb(hex: u32) -> Color32 {
    Color32::from_rgb(((hex >> 16) & 0xFF) as u8, ((hex >> 8) & 0xFF) as u8, (hex & 0xFF) as u8)
}

fn rgba(hex: u32, a: u8) -> Color32 {
    Color32::from_rgba_unmultiplied(((hex >> 16) & 0xFF) as u8, ((hex >> 8) & 0xFF) as u8, (hex & 0xFF) as u8, a)
}

impl Pal {
    pub fn of(ui: &Ui) -> Pal {
        let dark = ui.visuals().dark_mode;
        if dark {
            Pal {
                dark,
                canopy: rgb(0xFF7246),
                canopy_hi: rgb(0xFF9C73),
                canopy_deep: rgb(0xF0582B),
                canopy_soft: rgba(0xFF7246, 0x29),
                sky: rgb(0x7EAFFF),
                hold: rgb(0xFFBB2E),
                cutaway: rgb(0xFF5577),
                landed: rgb(0x38C98B),
                ink: rgb(0xF3F4F7),
                ink2: rgb(0xA4A9B5),
                ink3: rgb(0x6D7380),
                hairline: Color32::from_rgba_unmultiplied(255, 255, 255, 23),
                hairline_strong: Color32::from_rgba_unmultiplied(255, 255, 255, 41),
                surface: rgb(0x1D1F26),
                surface_sunken: rgb(0x15171C),
                window_bg: rgb(0x1D1F26),
            }
        } else {
            Pal {
                dark,
                canopy: rgb(0xFF6233),
                canopy_hi: rgb(0xFF8F61),
                canopy_deep: rgb(0xE34A1C),
                canopy_soft: rgba(0xFF6233, 0x1F),
                sky: rgb(0x5E9BFF),
                hold: rgb(0xF2A600),
                cutaway: rgb(0xE3365A),
                landed: rgb(0x1FA971),
                ink: rgb(0x15171C),
                ink2: rgb(0x5A606C),
                ink3: rgb(0x8C919C),
                hairline: Color32::from_rgba_unmultiplied(0x15, 0x17, 0x1C, 26),
                hairline_strong: Color32::from_rgba_unmultiplied(0x15, 0x17, 0x1C, 41),
                surface: rgb(0xFFFFFF),
                surface_sunken: rgb(0xF2F3F5),
                window_bg: rgb(0xFFFFFF),
            }
        }
    }
}

pub fn body(size: f32) -> FontId {
    FontId::proportional(size)
}

pub fn doc(size: f32) -> FontId {
    FontId::monospace(size)
}

pub fn primary_button(ui: &mut Ui, pal: &Pal, text: &str) -> Response {
    let btn = egui::Button::new(RichText::new(text).size(12.5).strong().color(Color32::WHITE))
        .fill(pal.canopy)
        .stroke(Stroke::new(1.0, pal.canopy_hi))
        .corner_radius(CornerRadius::same(7))
        .min_size(Vec2::new(0.0, 28.0));
    ui.add(btn)
}

pub fn secondary_button(ui: &mut Ui, pal: &Pal, text: &str) -> Response {
    let btn = egui::Button::new(RichText::new(text).size(12.5).color(pal.ink))
        .fill(pal.surface)
        .stroke(Stroke::new(0.5, pal.hairline_strong))
        .corner_radius(CornerRadius::same(7))
        .min_size(Vec2::new(0.0, 28.0));
    ui.add(btn)
}

pub fn link_button(ui: &mut Ui, pal: &Pal, text: &str) -> Response {
    let resp = ui.add(
        egui::Button::new(RichText::new(text).size(12.0).color(pal.ink2))
            .fill(Color32::TRANSPARENT)
            .stroke(Stroke::NONE)
            .corner_radius(CornerRadius::same(4)),
    );
    resp
}

/// A pill switch (like the mac CanopySwitch).
pub fn switch(ui: &mut Ui, pal: &Pal, on: bool) -> Response {
    let desired = Vec2::new(32.0, 19.0);
    let (rect, resp) = ui.allocate_exact_size(desired, Sense::click());
    let track = if on { pal.canopy } else { Color32::from_rgba_unmultiplied(0x15, 0x17, 0x1C, 40) };
    ui.painter().rect_filled(rect, CornerRadius::same(10), track);
    let r = 8.5;
    let cx = if on { rect.right() - r - 1.5 } else { rect.left() + r + 1.5 };
    ui.painter().circle_filled(Pos2::new(cx, rect.center().y), r, Color32::WHITE);
    resp
}

pub fn keycap(ui: &mut Ui, pal: &Pal, text: &str) {
    let galley = ui.painter().layout_no_wrap(text.to_string(), doc(11.0), pal.ink2);
    let size = Vec2::new(galley.size().x + 12.0, 20.0);
    let (rect, _) = ui.allocate_exact_size(size, Sense::hover());
    ui.painter().rect_filled(rect, CornerRadius::same(5), pal.surface);
    ui.painter().rect_stroke(rect, CornerRadius::same(5), Stroke::new(0.5, pal.hairline_strong), StrokeKind::Inside);
    let pos = rect.center() - galley.size() / 2.0;
    ui.painter().galley(pos, galley, pal.ink2);
}

pub fn section_header(ui: &mut Ui, pal: &Pal, text: &str) {
    ui.label(RichText::new(text).size(11.0).color(pal.ink3));
}

/// The drop as a brand mark, drawn as a filled teardrop.
pub fn drop_mark(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    paint_drop(ui.painter(), rect.center(), size);
}

pub fn paint_drop(painter: &egui::Painter, center: Pos2, size: f32) {
    let s = size;
    // Apex at the top, round belly below: 48 points around the outline.
    let mut points = Vec::with_capacity(48);
    points.push(Pos2::new(center.x, center.y - 0.48 * s));
    let belly = Pos2::new(center.x, center.y + 0.14 * s);
    let r = 0.34 * s;
    // From 210 degrees to -30 degrees (going through the bottom) on the circle.
    for i in 0..=28 {
        let t = i as f32 / 28.0;
        let ang = std::f32::consts::PI * (1.17 + t * 1.67);
        points.push(Pos2::new(belly.x + r * ang.cos(), belly.y + r * ang.sin()));
    }
    let fill = Color32::from_rgb(0xFF, 0x6E, 0x3E);
    painter.add(Shape::convex_polygon(points, fill, Stroke::new(1.0, Color32::from_white_alpha(220))));
}

/// 16 pt step glyph: done (check), active (pulsing dot), waiting (amber ring),
/// todo (grey ring), failed (x).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum StepStatus {
    Todo,
    Active,
    Waiting,
    Done,
    Failed,
}

pub fn step_glyph(ui: &mut Ui, pal: &Pal, status: StepStatus, time: f32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(16.0), Sense::hover());
    let c = rect.center();
    let p = ui.painter();
    match status {
        StepStatus::Done => {
            p.circle_filled(c, 8.0, pal.canopy_soft);
            p.line_segment([c + Vec2::new(-3.2, 0.2), c + Vec2::new(-0.8, 2.8)], Stroke::new(1.6, pal.canopy));
            p.line_segment([c + Vec2::new(-0.8, 2.8), c + Vec2::new(3.6, -2.4)], Stroke::new(1.6, pal.canopy));
        }
        StepStatus::Active => {
            p.circle_filled(c, 8.0, pal.canopy_soft);
            let a = 0.5 + 0.5 * (time * 4.0).cos();
            p.circle_filled(c, 3.0, Color32::from_rgba_unmultiplied(
                pal.canopy.r(),
                pal.canopy.g(),
                pal.canopy.b(),
                (a * 255.0) as u8,
            ));
        }
        StepStatus::Waiting => {
            p.circle_stroke(c, 6.0, Stroke::new(2.0, pal.hold));
        }
        StepStatus::Todo => {
            p.circle_stroke(c, 6.5, Stroke::new(1.0, pal.ink3));
        }
        StepStatus::Failed => {
            p.circle_filled(c, 8.0, Color32::from_rgba_unmultiplied(pal.cutaway.r(), pal.cutaway.g(), pal.cutaway.b(), 36));
            p.line_segment([c + Vec2::new(-3.2, -3.2), c + Vec2::new(3.2, 3.2)], Stroke::new(1.6, pal.cutaway));
            p.line_segment([c + Vec2::new(3.2, -3.2), c + Vec2::new(-3.2, 3.2)], Stroke::new(1.6, pal.cutaway));
        }
    }
}

/// Dry-run | Background | Drive | Guide segments. Drive needs consent and
/// Background needs a bound app (Private mode), so those are disabled until
/// the settings allow them.
pub fn mode_segments(
    ui: &mut Ui,
    pal: &Pal,
    current: &mut freefall_client_core::protocol::Mode,
    drive_allowed: bool,
    background_allowed: bool,
) -> bool {
    use freefall_client_core::protocol::Mode;
    let modes = [(Mode::DryRun, "Dry-run"), (Mode::Background, "Background"), (Mode::Drive, "Drive"), (Mode::Guide, "Guide")];
    let mut changed = false;
    let track = Frame::NONE
        .fill(pal.surface_sunken)
        .corner_radius(CornerRadius::same(9))
        .inner_margin(Margin::same(2));
    track.show(ui, |ui| {
        ui.columns(4, |cols| {
            for (i, (mode, title)) in modes.iter().enumerate() {
                let disabled = (*mode == Mode::Drive && !drive_allowed)
                    || (*mode == Mode::Background && !background_allowed);
                let selected = *current == *mode;
                let ui = &mut cols[i];
                ui.vertical_centered(|ui| {
                    let text = RichText::new(*title)
                        .size(12.0)
                        .strong()
                        .color(if disabled { pal.ink3 } else { pal.ink });
                    let fill = if selected { pal.surface } else { Color32::TRANSPARENT };
                    let btn = egui::Button::new(text)
                        .fill(fill)
                        .stroke(if selected { Stroke::new(0.5, pal.hairline) } else { Stroke::NONE })
                        .corner_radius(CornerRadius::same(7))
                        .min_size(Vec2::new(ui.available_width(), 24.0));
                    let resp = ui.add_enabled(!disabled, btn);
                    if resp.clicked() && !selected {
                        *current = *mode;
                        changed = true;
                    }
                });
            }
        });
    });
    changed
}

pub fn format_duration(s: f64) -> String {
    if s < 10.0 {
        format!("{s:.1} s")
    } else if s < 60.0 {
        format!("{s:.0} s")
    } else if s < 3600.0 {
        format!("{:.0} min", s / 60.0)
    } else {
        format!("{:.0} h", s / 3600.0)
    }
}

/// Draws a rounded card behind `contents` filling the width.
pub fn card_with(ui: &mut Ui, pal: &Pal, contents: impl FnOnce(&mut Ui)) {
    Frame::NONE
        .fill(pal.surface_sunken)
        .corner_radius(CornerRadius::same(10))
        .inner_margin(Margin::same(10))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            contents(ui);
        });
}

/// A horizontal hairline divider.
pub fn hairline(ui: &mut Ui, pal: &Pal) {
    let w = ui.available_width();
    let (rect, _) = ui.allocate_exact_size(Vec2::new(w, 1.0), Sense::hover());
    ui.painter().hline(rect.x_range(), rect.center().y, Stroke::new(1.0, pal.hairline));
}

pub fn status_dot(ui: &mut Ui, color: Color32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(8.0), Sense::hover());
    ui.painter().circle_filled(rect.center(), 3.0, color);
}
