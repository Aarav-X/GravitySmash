//! The Freefall droplet as RGBA pixels: the window icon, the tray icon and
//! the companion glyph all draw from the same shape. No image file ships.

/// An RGBA image, straight (not premultiplied) alpha.
pub struct Rgba {
    pub size: u32,
    pub pixels: Vec<u8>,
}

/// The Freefall drop: an orange teardrop with a soft white rim.
pub fn drop_rgba(size: u32) -> Rgba {
    let mut pixels = vec![0u8; (size * size * 4) as usize];
    let s = size as f32;
    for y in 0..size {
        for x in 0..size {
            // Normalized to [-1, 1], y up.
            let px = (x as f32 + 0.5) / s * 2.0 - 1.0;
            let py = 1.0 - (y as f32 + 0.5) / s * 2.0;
            // A circle for the round belly plus a cone narrowing to the top.
            let belly = vector_dist(px, py + 0.18, 0.0, 0.0);
            let in_belly = belly <= 0.62;
            // Teardrop: a circle whose top is pulled into a point at (0, 0.95).
            let top = 0.95;
            let tip = if py > -0.2 {
                // Half-width narrows linearly toward the tip.
                let t = ((py + 0.2) / (top + 0.2)).clamp(0.0, 1.0);
                let w = 0.62 * (1.0 - t).powf(1.35);
                let lateral = px.abs();
                lateral <= w && py <= top
            } else {
                false
            };
            let inside = in_belly || tip;
            if !inside {
                continue;
            }
            // Rim: darker at the edge, brighter toward the top-left.
            let shade = ((1.0 - belly / 0.8) * 0.35 + (0.35 - 0.25 * px + 0.35 * py).clamp(0.0, 1.0) * 0.4).clamp(0.0, 1.0);
            let r = lerp(0.78, 1.0, shade);
            let g = lerp(0.26, 0.55, shade);
            let b = lerp(0.10, 0.30, shade);
            let a = if in_belly {
                ((0.62 - belly) * s * 0.9 + 0.5).clamp(0.0, 1.0)
            } else {
                1.0
            };
            let i = ((y * size + x) * 4) as usize;
            pixels[i] = (r * 255.0) as u8;
            pixels[i + 1] = (g * 255.0) as u8;
            pixels[i + 2] = (b * 255.0) as u8;
            pixels[i + 3] = (a * 255.0) as u8;
        }
    }
    Rgba { size, pixels }
}

fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

fn vector_dist(x: f32, y: f32, cx: f32, cy: f32) -> f32 {
    ((x - cx).powi(2) + (y - cy).powi(2)).sqrt()
}

#[cfg(windows)]
pub fn egui_icon(size: u32) -> egui::IconData {
    let img = drop_rgba(size);
    egui::IconData {
        rgba: img.pixels,
        width: img.size,
        height: img.size,
    }
}

/// An RT_ICON resource (BITMAPINFOHEADER + bottom-up BGRA + AND mask) that
/// `CreateIconFromResourceEx` accepts. `size` must be 32 (or any square).
#[cfg(windows)]
pub fn ico_resource(size: u32) -> Vec<u8> {
    let img = drop_rgba(size);
    let w = img.size as i32;
    let h = img.size as i32;
    let mask_row = ((w + 31) / 32 * 4) as usize;
    let xor_len = (w * h * 4) as usize;
    let and_len = mask_row * h as usize;
    let mut out = Vec::with_capacity(40 + xor_len + and_len);

    // BITMAPINFOHEADER
    out.extend_from_slice(&40u32.to_le_bytes()); // biSize
    out.extend_from_slice(&w.to_le_bytes()); // biWidth
    out.extend_from_slice(&(h * 2).to_le_bytes()); // biHeight: XOR + AND
    out.extend_from_slice(&1u16.to_le_bytes()); // biPlanes
    out.extend_from_slice(&32u16.to_le_bytes()); // biBitCount
    out.extend_from_slice(&0u32.to_le_bytes()); // biCompression BI_RGB
    out.extend_from_slice(&((xor_len + and_len) as u32).to_le_bytes());
    out.extend_from_slice(&[0u8; 16]); // resolution, colors

    // XOR bitmap, bottom-up, BGRA premultiplied by alpha.
    for row in (0..h).rev() {
        for col in 0..w {
            let i = ((row * w + col) * 4) as usize;
            let a = img.pixels[i + 3] as u32;
            let r = (img.pixels[i] as u32 * a / 255) as u8;
            let g = (img.pixels[i + 1] as u32 * a / 255) as u8;
            let b = (img.pixels[i + 2] as u32 * a / 255) as u8;
            out.extend_from_slice(&[b, g, r, a as u8]);
        }
    }
    // AND mask: all zeros (alpha defines the shape).
    out.extend(std::iter::repeat_n(0u8, and_len));
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_drop_has_an_opaque_orange_centre_and_transparent_corners() {
        let img = drop_rgba(32);
        assert_eq!(img.pixels.len(), 32 * 32 * 4);
        let at = |x: usize, y: usize| {
            let i = (y * 32 + x) * 4;
            [img.pixels[i], img.pixels[i + 1], img.pixels[i + 2], img.pixels[i + 3]]
        };
        let corner = at(0, 0);
        assert_eq!(corner[3], 0, "corner is transparent");
        let centre = at(16, 22);
        assert!(centre[3] > 200, "belly is opaque: {centre:?}");
        assert!(centre[0] > centre[2], "the drop is orange: {centre:?}");
    }
}
