//! The on-screen companion: the Drop beside the pointer and, while a task
//! runs, the label pill under it (state dot, words, stop), as the macOS
//! overlay draws them (`BuddyViews.swift`). The window is a fixed box; the
//! Drop's tip is at [`TIP`] inside it.

use super::draw::{Align, Glyph, Hit, Measure, Op, Rect, Scene};
use super::theme::{BuddyState, Font, Palette, Rgba, buddy};

pub const WIDTH: f32 = 320.0;
pub const HEIGHT: f32 = 100.0;
/// Where the Drop's box sits in the window.
pub const DROP_BOX: (f32, f32) = (WIDTH / 2.0 - 16.0, 22.0);
/// The Drop's tip (its hotspot) in window coordinates.
pub const TIP: (f32, f32) = (DROP_BOX.0 + buddy::TIP.0, DROP_BOX.1 + buddy::TIP.1);

/// Where the window goes so the tip rests beside the pointer (both in DIPs).
pub fn origin_for_pointer(px: f32, py: f32) -> (f32, f32) {
    (px + buddy::REST_OFFSET.0 - TIP.0, py + buddy::REST_OFFSET.1 - TIP.1)
}

/// Does the companion follow the pointer in this state? Not while it works
/// or waits, so its pill (and the stop button) can be reached, as on macOS.
pub fn follows(s: BuddyState) -> bool {
    !matches!(s, BuddyState::Working | BuddyState::Waiting)
}

/// `t` is seconds since the state changed; `clock` the app clock.
pub fn layout(
    state: BuddyState,
    text: &str,
    t: f64,
    clock: f64,
    p: &Palette,
    ms: &dyn Measure,
    hover_stop: bool,
) -> Scene {
    let mut s = Scene {
        width: WIDTH,
        height: HEIGHT,
        ..Scene::default()
    };
    let (bx, by) = DROP_BOX;
    let (cx, cy) = (bx + 16.0, by + 16.0);
    // Idle breathing 2 s after the last change.
    let breath = if t > 2.0 {
        ((1.0 - (2.0 * std::f64::consts::PI * (t - 2.0) / buddy::BREATH_PERIOD).cos()) / 2.0) as f32
    } else {
        0.0
    };
    if state == BuddyState::Listening {
        let lv = (0.5 + 0.5 * (clock * 5.0).sin()) as f32 * 0.4;
        s.circle(
            cx,
            cy,
            11.0 * (1.0 + lv * 0.9),
            None,
            Some((p.canopy.opacity(0.55), 1.6)),
        );
        s.circle(
            cx,
            cy,
            11.0 * (1.3 + lv * 1.3),
            None,
            Some((p.canopy.opacity(0.22), 1.2)),
        );
    }
    if state == BuddyState::Done && t < 0.6 {
        let b = (t / 0.6) as f32;
        s.circle(
            cx,
            cy,
            11.0 * (0.6 + 1.6 * b),
            None,
            Some((p.landed.opacity(0.5 * (1.0 - b)), 2.0)),
        );
    }
    let (glow, blur) = match state {
        BuddyState::Waiting | BuddyState::Paused => (p.hold.opacity(0.45), 7.0),
        BuddyState::Error => (p.cutaway.opacity(0.4), 6.0),
        BuddyState::Working => (p.canopy.opacity(0.55), 10.0),
        _ => (p.canopy.opacity(0.40), 6.0),
    };
    s.push(Op::Shadow {
        rect: Rect::new(cx - 9.0, cy - 9.0, 18.0, 18.0),
        radius: 9.0,
        color: glow,
        blur,
        dy: 4.0,
    });
    // Error: one shake, 6 DIPs, 0.4 s.
    let shake = if state == BuddyState::Error && t < 0.4 {
        (6.0 * (t / 0.4 * 3.0 * 2.0 * std::f64::consts::PI).sin() * (1.0 - t / 0.4)) as f32
    } else {
        0.0
    };
    let grow = 1.0 + 0.035 * breath;
    let size = buddy::SIZE * grow;
    s.push(Op::Drop {
        x: bx + shake - (size - buddy::SIZE) * (16.0 / 28.0),
        y: by - 1.5 * breath - (size - buddy::SIZE) * (16.0 / 28.0),
        size,
        state,
        shimmer: (state == BuddyState::Thinking).then(|| ((clock % 1.1) / 1.1) as f32),
    });
    if state != BuddyState::Idle && !text.is_empty() {
        pill(
            &mut s,
            state,
            text,
            clock,
            p,
            ms,
            cx,
            cy + buddy::PILL_GAP + 15.0,
            hover_stop,
        );
    }
    s
}

#[allow(clippy::too_many_arguments)]
fn pill(
    s: &mut Scene,
    state: BuddyState,
    text: &str,
    clock: f64,
    p: &Palette,
    ms: &dyn Measure,
    cx: f32,
    cy: f32,
    hover: bool,
) {
    let tw = ms.width(text, Font::LABEL).ceil().min(WIDTH - 60.0);
    let w = 10.0 + 6.0 + 7.0 + tw + 7.0 + 18.0 + 4.0;
    let r = Rect::new((cx - w / 2.0).max(1.0), cy - 13.0, w, 26.0);
    s.push(Op::Shadow {
        rect: r,
        radius: 13.0,
        color: Rgba::BLACK.opacity(0.16),
        blur: 9.0,
        dy: 6.0,
    });
    s.fill(r, 13.0, p.surface.opacity(0.96));
    s.stroke(r.inset(0.25, 0.25), 13.0, p.hairline, 0.5);
    let dot_a = if state == BuddyState::Listening {
        0.55 + 0.45 * (2.0 * std::f64::consts::PI * clock / 1.2).cos() as f32
    } else {
        1.0
    };
    s.circle(r.x + 13.0, r.mid_y(), 3.0, Some(p.dot(state).opacity(dot_a)), None);
    let label = Rect::new(r.x + 23.0, r.y, tw + 2.0, 26.0);
    s.text(label, text, Font::LABEL, p.ink, Align::Leading);
    let (sx, sy) = (r.right() - 4.0 - 9.0, r.mid_y());
    s.circle(sx, sy, 9.0, Some(p.ink.opacity(if hover { 0.18 } else { 0.10 })), None);
    s.glyph(Glyph::Square, sx, sy, 7.0, p.ink);
    s.hit_area(Rect::new(sx - 11.0, sy - 11.0, 22.0, 22.0), Hit::Stop);
}

#[cfg(test)]
mod tests {
    use super::super::draw::Estimate;
    use super::*;

    #[test]
    fn idle_shows_only_the_drop() {
        let s = layout(BuddyState::Idle, "", 0.0, 0.0, &Palette::light(), &Estimate, false);
        assert!(s.ops.iter().any(|o| matches!(o, Op::Drop { .. })));
        assert!(s.hits.is_empty());
        assert!(s.texts().is_empty());
    }

    #[test]
    fn a_working_drop_has_a_pill_with_stop() {
        let s = layout(
            BuddyState::Working,
            "Working",
            0.5,
            0.5,
            &Palette::dark(),
            &Estimate,
            false,
        );
        assert_eq!(s.texts(), vec!["Working"]);
        let stop = s.hits[0].0;
        assert!(stop.right() <= WIDTH && stop.bottom() <= HEIGHT);
        assert!(!follows(BuddyState::Working));
        assert!(follows(BuddyState::Thinking));
    }

    #[test]
    fn the_tip_rests_beside_the_pointer() {
        let (x, y) = origin_for_pointer(500.0, 300.0);
        assert_eq!((x + TIP.0, y + TIP.1), (524.0, 320.0));
    }
}
