//! Where the companion marker goes: a planned point in global points (the
//! session's coordinate space, see `freefall_client_core::plan`) to one
//! monitor and a position inside it.

/// A monitor's area in the desktop layout, `[x, y, w, h]` in logical pixels.
pub type Rect = [f64; 4];

/// The monitor holding `(x, y)` and the point relative to that monitor.
/// A point between monitors goes to the nearest one, clamped inside it.
pub fn locate(x: f64, y: f64, monitors: &[Rect]) -> Option<(usize, f64, f64)> {
    if !x.is_finite() || !y.is_finite() {
        return None;
    }
    let inside = |r: &Rect| x >= r[0] && y >= r[1] && x < r[0] + r[2] && y < r[1] + r[3];
    let dist = |r: &Rect| {
        let dx = (r[0] - x).max(0.0).max(x - (r[0] + r[2]));
        let dy = (r[1] - y).max(0.0).max(y - (r[1] + r[3]));
        dx * dx + dy * dy
    };
    let (i, r) = monitors
        .iter()
        .enumerate()
        .find(|(_, r)| inside(r))
        .or_else(|| monitors.iter().enumerate().min_by(|a, b| dist(a.1).total_cmp(&dist(b.1))))?;
    let lx = (x - r[0]).clamp(0.0, (r[2] - 1.0).max(0.0));
    let ly = (y - r[1]).clamp(0.0, (r[3] - 1.0).max(0.0));
    Some((i, lx, ly))
}

/// The point a dry-run result plans to act at: the last `mouse_move X Y` in
/// `observed.planned` (global points).
pub fn planned_point(observed: &serde_json::Value) -> Option<(f64, f64)> {
    observed.get("planned")?.as_array()?.iter().rev().find_map(|p| {
        let mut it = p.as_str()?.split_whitespace();
        if it.next()? != "mouse_move" {
            return None;
        }
        let x = it.next()?.parse().ok()?;
        let y = it.next()?.parse().ok()?;
        Some((x, y))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const TWO: [Rect; 2] = [[0.0, 0.0, 1920.0, 1080.0], [1920.0, -200.0, 1280.0, 1024.0]];

    #[test]
    fn finds_the_monitor_and_local_point() {
        assert_eq!(locate(100.0, 50.0, &TWO), Some((0, 100.0, 50.0)));
        assert_eq!(locate(2000.0, -100.0, &TWO), Some((1, 80.0, 100.0)));
        // In the gap above the first monitor: nearest is monitor 0, clamped.
        assert_eq!(locate(10.0, -150.0, &TWO), Some((0, 10.0, 0.0)));
        // Past the right edge of everything.
        assert_eq!(locate(9999.0, 0.0, &TWO), Some((1, 1279.0, 200.0)));
        assert_eq!(locate(f64::NAN, 0.0, &TWO), None);
        assert_eq!(locate(1.0, 1.0, &[]), None);
    }

    #[test]
    fn reads_the_planned_pointer_target() {
        let obs = json!({"via": "dry-run", "planned": ["mouse_move 640.5 400.5", "mouse_down left", "mouse_up left"]});
        assert_eq!(planned_point(&obs), Some((640.5, 400.5)));
        let drag = json!({"planned": ["mouse_move 1.0 2.0", "mouse_down left", "mouse_move 30.0 40.0", "mouse_up left"]});
        assert_eq!(planned_point(&drag), Some((30.0, 40.0)));
        assert_eq!(planned_point(&json!({"planned": ["key_down a"]})), None);
        assert_eq!(planned_point(&json!({"via": "ax-press"})), None);
    }
}
