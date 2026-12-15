//! X11 capture on any EWMH window manager (GNOME/Xorg, KDE Plasma X11, Xfce,
//! i3, ...).
//!
//! Full screen reads the plan's region from the root window. Private mode
//! never reads the screen: every top-level window is redirected with
//! XComposite (automatic, so nothing on screen changes), and each of the bound
//! process's windows is read from its own offscreen pixmap. Windows of other
//! processes that overlap the target therefore never reach the frame. The
//! frame is then masked to `plan.keep` as a second line of defence, and the
//! windows' ownership (XRes pid plus /proc start time) is checked again after
//! the pixels are read.

use crate::frame::{self, Rgb};
use crate::proc::ProcProbe;
use crate::x11::WindowList;
use freefall_client_core::backend::{Capture, Frame};
use freefall_client_core::privacy::{CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use freefall_client_core::protocol::DisplayInfo;
use std::sync::Arc;
use x11rb::connection::Connection;
use x11rb::protocol::composite::{ConnectionExt as _, Redirect};
use x11rb::protocol::randr::ConnectionExt as _;
use x11rb::protocol::xproto::{ConnectionExt as _, Drawable, ImageFormat, ImageOrder, Window};
use x11rb::rust_connection::RustConnection;

type Conn = Arc<RustConnection>;

/// How the server lays out ZPixmap pixels.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PixelLayout {
    pub bits_per_pixel: u8,
    pub scanline_pad: u8,
    pub msb_first: bool,
}

/// ZPixmap bytes of a depth-24 or depth-32 drawable to RGB. Both depths use
/// 32 bits per pixel; the red, green and blue masks are 0xff0000, 0xff00 and
/// 0xff (checked at connect).
pub fn zpixmap_to_rgb(data: &[u8], width: u32, height: u32, layout: PixelLayout) -> Result<Rgb, String> {
    if layout.bits_per_pixel != 32 {
        return Err(format!("unsupported X11 pixel format: {} bits per pixel", layout.bits_per_pixel));
    }
    let pad = u32::from(layout.scanline_pad.max(8));
    let stride = ((width * 32).div_ceil(pad) * pad / 8) as usize;
    if layout.msb_first {
        // x, R, G, B in memory: reverse each pixel to B, G, R, x.
        let mut swapped = data.to_vec();
        for px in swapped.chunks_exact_mut(4) {
            px.reverse();
        }
        Rgb::from_bgrx(width, height, stride, &swapped)
    } else {
        Rgb::from_bgrx(width, height, stride, data)
    }
}

/// Global-point region to whole root pixels `[x, y, w, h]`, clipped to the
/// root window. None when nothing is left.
pub fn pixel_rect(region: [f64; 4], root: [u32; 2]) -> Option<[i64; 4]> {
    let x0 = (region[0].floor() as i64).max(0);
    let y0 = (region[1].floor() as i64).max(0);
    let x1 = ((region[0] + region[2]).ceil() as i64).min(root[0] as i64);
    let y1 = ((region[1] + region[3]).ceil() as i64).min(root[1] as i64);
    (x1 > x0 && y1 > y0).then_some([x0, y0, x1 - x0, y1 - y0])
}

fn intersect_i(a: [i64; 4], b: [i64; 4]) -> Option<[i64; 4]> {
    let x0 = a[0].max(b[0]);
    let y0 = a[1].max(b[1]);
    let x1 = (a[0] + a[2]).min(b[0] + b[2]);
    let y1 = (a[1] + a[3]).min(b[1] + b[3]);
    (x1 > x0 && y1 > y0).then_some([x0, y0, x1 - x0, y1 - y0])
}

fn intersect_f(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let x1 = a[0].max(b[0]);
    let y1 = a[1].max(b[1]);
    let x2 = (a[0] + a[2]).min(b[0] + b[2]);
    let y2 = (a[1] + a[3]).min(b[1] + b[3]);
    (x2 > x1 && y2 > y1).then_some([x1, y1, x2 - x1, y2 - y1])
}

/// Copy `src` into `dst` with its top-left corner at `at`, clipped to `dst`.
pub fn blit(dst: &mut Rgb, src: &Rgb, at: [i64; 2]) {
    let (dw, dh) = (dst.width as i64, dst.height as i64);
    let x0 = at[0].max(0);
    let x1 = (at[0] + src.width as i64).min(dw);
    if x1 <= x0 {
        return;
    }
    let n = ((x1 - x0) * 3) as usize;
    for sy in 0..src.height as i64 {
        let y = at[1] + sy;
        if !(0..dh).contains(&y) {
            continue;
        }
        let s = ((sy * src.width as i64 + (x0 - at[0])) * 3) as usize;
        let d = ((y * dw + x0) * 3) as usize;
        dst.data[d..d + n].copy_from_slice(&src.data[s..s + n]);
    }
}

/// A process and its windows (id, rect in global points), bottom to top.
pub type TargetWindows<W> = (TargetBinding, Vec<(W, [f64; 4])>);

/// The plan carries no binding, so find the one process whose on-screen
/// windows, clipped to the display, are exactly `keep` (as `plan_capture`
/// built it). Returns that process and its windows in stacking order. None
/// when no process, or more than one, matches: the windows changed since the
/// plan, and no frame may be built.
pub fn match_owner<W: Copy>(
    windows: &[(W, WindowInfo)],
    bounds: [f64; 4],
    keep: &[[f64; 4]],
) -> Option<TargetWindows<W>> {
    let key = |r: [f64; 4]| r.map(f64::to_bits);
    let mut want: Vec<_> = keep.iter().map(|r| key(*r)).collect();
    want.sort_unstable();
    let mut owners: Vec<TargetBinding> = windows.iter().map(|(_, w)| w.owner).collect();
    owners.sort_by_key(|o| (o.pid, o.start_time));
    owners.dedup();
    let mut found = None;
    for owner in owners {
        let mine: Vec<(W, [f64; 4], [f64; 4])> = windows
            .iter()
            .filter(|(_, w)| w.owner == owner && w.on_screen && w.rect[2] > 0.0 && w.rect[3] > 0.0)
            .filter_map(|(id, w)| intersect_f(w.rect, bounds).map(|clip| (*id, w.rect, clip)))
            .collect();
        let mut got: Vec<_> = mine.iter().map(|(_, _, clip)| key(*clip)).collect();
        got.sort_unstable();
        if !got.is_empty() && got == want {
            if found.is_some() {
                return None;
            }
            found = Some((owner, mine.into_iter().map(|(id, rect, _)| (id, rect)).collect()));
        }
    }
    found
}

/// Screen capture for one X11 screen.
pub struct X11Capture {
    conn: Conn,
    root: Window,
    list: WindowList<Conn>,
    root_layout: PixelLayout,
    formats: Vec<(u8, PixelLayout)>,
}

pub fn connect() -> Result<X11Capture, String> {
    X11Capture::connect()
}

fn err<E: std::fmt::Display>(what: &'static str) -> impl FnOnce(E) -> String {
    move |e| format!("{what}: {e}")
}

impl X11Capture {
    pub fn connect() -> Result<Self, String> {
        let (conn, screen) = x11rb::connect(None).map_err(err("X11 connect"))?;
        Self::from_connection(Arc::new(conn), screen)
    }

    /// Use an existing connection (tests start their own X server).
    pub fn from_connection(conn: Conn, screen: usize) -> Result<Self, String> {
        let setup = conn.setup();
        let scr = setup.roots.get(screen).ok_or("no such X11 screen")?;
        let root = scr.root;
        let msb_first = setup.image_byte_order == ImageOrder::MSB_FIRST;
        let formats: Vec<(u8, PixelLayout)> = setup
            .pixmap_formats
            .iter()
            .map(|f| (f.depth, PixelLayout { bits_per_pixel: f.bits_per_pixel, scanline_pad: f.scanline_pad, msb_first }))
            .collect();
        let visual = scr
            .allowed_depths
            .iter()
            .flat_map(|d| d.visuals.iter())
            .find(|v| v.visual_id == scr.root_visual)
            .ok_or("root visual not found")?;
        if (visual.red_mask, visual.green_mask, visual.blue_mask) != (0xff0000, 0xff00, 0xff) {
            return Err("unsupported X11 visual: only 24-bit TrueColor is captured".into());
        }
        let root_layout = formats
            .iter()
            .find(|(d, _)| *d == scr.root_depth)
            .map(|(_, l)| *l)
            .ok_or("no pixmap format for the root depth")?;
        conn.composite_query_version(0, 4).map_err(err("Composite"))?.reply().map_err(err("Composite"))?;
        // Automatic redirection keeps every top-level window's own pixels in
        // an offscreen pixmap; the screen looks the same. Done once here, so
        // windows have repainted their obscured parts before the first frame.
        // The server drops it when this connection closes.
        conn.composite_redirect_subwindows(root, Redirect::AUTOMATIC)
            .map_err(err("Composite redirect"))?
            .check()
            .map_err(err("Composite redirect"))?;
        let list = WindowList::new(conn.clone(), root).map_err(err("XRes"))?;
        Ok(X11Capture { conn, root, list, root_layout, formats })
    }

    fn monitors(&self) -> Vec<[f64; 4]> {
        let mut found: Vec<(bool, [f64; 4])> = self
            .conn
            .randr_get_monitors(self.root, true)
            .ok()
            .and_then(|c| c.reply().ok())
            .map(|r| {
                r.monitors
                    .iter()
                    .filter(|m| m.width > 0 && m.height > 0)
                    .map(|m| (m.primary, [m.x.into(), m.y.into(), m.width.into(), m.height.into()]))
                    .collect()
            })
            .unwrap_or_default();
        if found.is_empty() {
            if let Some([w, h]) = self.root_size() {
                found.push((true, [0.0, 0.0, w as f64, h as f64]));
            }
        }
        // Display 1 is the primary monitor, then left to right, top to bottom.
        found.sort_by(|a, b| b.0.cmp(&a.0).then(a.1[0].total_cmp(&b.1[0])).then(a.1[1].total_cmp(&b.1[1])));
        found.into_iter().map(|(_, r)| r).collect()
    }

    fn root_size(&self) -> Option<[u32; 2]> {
        let g = self.conn.get_geometry(self.root).ok()?.reply().ok()?;
        Some([g.width.into(), g.height.into()])
    }

    fn read(&self, drawable: Drawable, rect: [i64; 4], layout: PixelLayout) -> Result<Rgb, String> {
        let reply = self
            .conn
            .get_image(ImageFormat::Z_PIXMAP, drawable, rect[0] as i16, rect[1] as i16, rect[2] as u16, rect[3] as u16, !0)
            .map_err(err("GetImage"))?
            .reply()
            .map_err(err("GetImage"))?;
        zpixmap_to_rgb(&reply.data, rect[2] as u32, rect[3] as u32, layout)
    }

    fn layout(&self, depth: u8) -> Result<PixelLayout, String> {
        self.formats
            .iter()
            .find(|(d, _)| *d == depth)
            .map(|(_, l)| *l)
            .ok_or_else(|| format!("no pixmap format for depth {depth}"))
    }

    /// The child of the root that holds `w`: the window manager's frame, or
    /// `w` itself without a window manager.
    fn toplevel(&self, mut w: Window) -> Result<Window, String> {
        loop {
            let tree = self.conn.query_tree(w).map_err(err("QueryTree"))?.reply().map_err(err("QueryTree"))?;
            if tree.parent == self.root || tree.parent == x11rb::NONE {
                return Ok(w);
            }
            w = tree.parent;
        }
    }

    /// One window's own pixels for `piece` (root pixels), from the redirected
    /// top-level's offscreen pixmap: windows on top of it never show.
    fn window_pixels(&self, w: Window, origin: [i64; 2], piece: [i64; 4]) -> Result<Rgb, String> {
        let top = self.toplevel(w)?;
        let geo = self.conn.get_geometry(top).map_err(err("GetGeometry"))?.reply().map_err(err("GetGeometry"))?;
        let at = self
            .conn
            .translate_coordinates(w, top, 0, 0)
            .map_err(err("TranslateCoordinates"))?
            .reply()
            .map_err(err("TranslateCoordinates"))?;
        // The pixmap starts at the top-level's outer (border) corner.
        let border = i64::from(geo.border_width);
        let src = [
            piece[0] - origin[0] + i64::from(at.dst_x) + border,
            piece[1] - origin[1] + i64::from(at.dst_y) + border,
            piece[2],
            piece[3],
        ];
        let layout = self.layout(geo.depth)?;
        let pixmap = self.conn.generate_id().map_err(err("XID"))?;
        self.conn
            .composite_name_window_pixmap(top, pixmap)
            .map_err(err("NameWindowPixmap"))?
            .check()
            .map_err(err("NameWindowPixmap"))?;
        let pixels = self.read(pixmap, src, layout);
        if let Ok(c) = self.conn.free_pixmap(pixmap) {
            c.ignore_error();
        }
        pixels
    }

    fn private(&self, display: u32, keep: &[[f64; 4]], area: [i64; 4]) -> Result<(Rgb, TargetBinding), String> {
        let bounds = self.display_bounds(display).ok_or("unknown display")?;
        // A fresh list (XRes pid plus /proc start time), just before reading.
        let listed = self.list.windows().map_err(err("window list"))?;
        let (binding, mine) =
            match_owner(&listed, bounds, keep).ok_or("target windows changed since the plan; no frame")?;
        let (w, h) = (area[2] as u32, area[3] as u32);
        let mut canvas = Rgb { width: w, height: h, data: vec![0; w as usize * h as usize * 3] };
        // Bottom to top, so the target's own windows overlap as on screen.
        for (id, rect) in &mine {
            let wr = [rect[0] as i64, rect[1] as i64, rect[2] as i64, rect[3] as i64];
            let Some(piece) = intersect_i(wr, area) else { continue };
            let pixels = self.window_pixels(*id, [wr[0], wr[1]], piece)?;
            blit(&mut canvas, &pixels, [piece[0] - area[0], piece[1] - area[1]]);
        }
        let canvas_region = area.map(|v| v as f64);
        canvas.mask(&frame::to_pixels(keep, canvas_region, [w, h]));
        // Same windows, same process, after the pixels were read.
        let again = self.list.windows().map_err(err("window list"))?;
        for (id, _) in &mine {
            if !again.iter().any(|(other, info)| other == id && info.owner == binding) {
                return Err("target window changed owner or closed during capture; no frame".into());
            }
        }
        Ok((canvas, binding))
    }

    /// Root-relative pixel rects of this process's own top-level windows.
    fn own_windows(&self) -> Vec<[i64; 4]> {
        let me = std::process::id();
        let Some(start) = ProcProbe.start_time(me) else { return Vec::new() };
        let mine = TargetBinding { pid: me, start_time: start };
        self.list
            .windows()
            .unwrap_or_default()
            .into_iter()
            .filter(|(_, w)| w.owner == mine && w.on_screen)
            .map(|(_, w)| [w.rect[0] as i64, w.rect[1] as i64, w.rect[2].ceil() as i64, w.rect[3].ceil() as i64])
            .collect()
    }

    /// The frame before scaling and encoding.
    pub fn grab_rgb(&self, display: u32, plan: &CapturePlan) -> Result<(Rgb, Option<TargetBinding>), String> {
        let root = self.root_size().ok_or("root window gone")?;
        let area = pixel_rect(plan.region, root).ok_or("capture region is off screen")?;
        match &plan.keep {
            None => {
                let mut rgb = self.read(self.root, area, self.root_layout)?;
                // Freefall's own windows (tray popover, marker) never go to the brain.
                let own = self.own_windows();
                blank(&mut rgb, &own, [area[0], area[1]]);
                Ok((rgb, None))
            }
            Some(keep) if keep.is_empty() => Err("no target window; no frame".into()),
            Some(keep) => {
                let (rgb, binding) = self.private(display, keep, area)?;
                Ok((rgb, Some(binding)))
            }
        }
    }
}

impl Capture for X11Capture {
    fn displays(&self) -> Vec<DisplayInfo> {
        self.monitors()
            .into_iter()
            .enumerate()
            .map(|(i, r)| DisplayInfo { id: i as u32 + 1, width_pt: r[2], height_pt: r[3], scale: 1.0, origin: [r[0], r[1]] })
            .collect()
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        let i = usize::try_from(display).ok()?.checked_sub(1)?;
        self.monitors().get(i).copied()
    }

    fn windows(&self) -> Vec<WindowInfo> {
        self.list.windows().map(|v| v.into_iter().map(|(_, w)| w).collect()).unwrap_or_default()
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let (rgb, owner) = self.grab_rgb(display, plan)?;
        let rgb = rgb.fit(frame::MAX_EDGE);
        let jpeg = rgb.jpeg(frame::JPEG_QUALITY)?;
        Ok(Frame { jpeg, width: rgb.width, height: rgb.height, owner })
    }
}

/// Paint `rects` (root pixels) black in an image whose top-left is `origin`.
pub fn blank(img: &mut Rgb, rects: &[[i64; 4]], origin: [i64; 2]) {
    let (w, h) = (img.width as i64, img.height as i64);
    for r in rects {
        let x0 = (r[0] - origin[0]).clamp(0, w);
        let y0 = (r[1] - origin[1]).clamp(0, h);
        let x1 = (r[0] + r[2] - origin[0]).clamp(0, w);
        let y1 = (r[1] + r[3] - origin[1]).clamp(0, h);
        for y in y0..y1 {
            let row = (y * w) as usize * 3;
            img.data[row + x0 as usize * 3..row + x1 as usize * 3].fill(0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn own_windows_are_blanked_and_clipped() {
        let mut img = Rgb { width: 4, height: 2, data: vec![9; 24] };
        // Root rect [11, 20, 10, 1] in an image at origin [10, 20]: x 1..4, row 0.
        blank(&mut img, &[[11, 20, 10, 1], [-50, -50, 5, 5]], [10, 20]);
        assert_eq!(&img.data[..3], &[9, 9, 9]);
        assert!(img.data[3..12].iter().all(|&v| v == 0));
        assert!(img.data[12..].iter().all(|&v| v == 9));
    }

    const A: TargetBinding = TargetBinding { pid: 10, start_time: 1 };
    const B: TargetBinding = TargetBinding { pid: 11, start_time: 2 };

    #[test]
    fn zpixmap_both_byte_orders_and_padding() {
        // 2x1, LSB first: B G R x per pixel.
        let lsb = PixelLayout { bits_per_pixel: 32, scanline_pad: 32, msb_first: false };
        let rgb = zpixmap_to_rgb(&[1, 2, 3, 0, 4, 5, 6, 0], 2, 1, lsb).unwrap();
        assert_eq!(rgb.data, [3, 2, 1, 6, 5, 4]);
        let msb = PixelLayout { msb_first: true, ..lsb };
        let rgb = zpixmap_to_rgb(&[0, 3, 2, 1, 0, 6, 5, 4], 2, 1, msb).unwrap();
        assert_eq!(rgb.data, [3, 2, 1, 6, 5, 4]);
        // 1x2 with a 64-bit scanline pad: 4 bytes of padding per row.
        let padded = PixelLayout { scanline_pad: 64, ..lsb };
        let rgb = zpixmap_to_rgb(&[9, 8, 7, 0, 0, 0, 0, 0, 1, 1, 1, 0], 1, 2, padded).unwrap();
        assert_eq!(rgb.data, [7, 8, 9, 1, 1, 1]);
        assert!(zpixmap_to_rgb(&[0; 4], 2, 1, lsb).is_err(), "short buffer");
        assert!(zpixmap_to_rgb(&[0; 8], 2, 1, PixelLayout { bits_per_pixel: 16, ..lsb }).is_err());
    }

    #[test]
    fn region_to_root_pixels() {
        assert_eq!(pixel_rect([10.5, 20.2, 100.0, 50.0], [1920, 1080]), Some([10, 20, 101, 51]));
        assert_eq!(pixel_rect([-8.0, -8.0, 100.0, 100.0], [50, 1080]), Some([0, 0, 50, 92]));
        assert_eq!(pixel_rect([2000.0, 0.0, 10.0, 10.0], [1920, 1080]), None);
    }

    #[test]
    fn blit_clips_to_the_canvas() {
        let mut dst = Rgb { width: 3, height: 2, data: vec![0; 18] };
        let src = Rgb { width: 2, height: 2, data: vec![9; 12] };
        blit(&mut dst, &src, [2, 1]);
        assert_eq!(dst.data, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 9, 9, 9]);
        blit(&mut dst, &src, [-1, -1]);
        assert_eq!(&dst.data[..3], &[9, 9, 9]);
        blit(&mut dst, &src, [5, 5]); // fully outside: nothing, no panic
    }

    #[test]
    fn owner_is_the_one_process_whose_windows_are_the_plan() {
        let win = |owner, rect| WindowInfo { owner, rect, on_screen: true };
        let bounds = [0.0, 0.0, 1000.0, 800.0];
        let listed = [
            (1u32, win(A, [-20.0, 10.0, 100.0, 100.0])),
            (2, win(B, [50.0, 50.0, 300.0, 300.0])),
            (3, win(A, [400.0, 10.0, 50.0, 50.0])),
            (4, win(A, [5000.0, 10.0, 50.0, 50.0])), // another display: not in keep
        ];
        let keep = [[0.0, 10.0, 80.0, 100.0], [400.0, 10.0, 50.0, 50.0]];
        let (owner, mine) = match_owner(&listed, bounds, &keep).unwrap();
        assert_eq!(owner, A);
        assert_eq!(mine, vec![(1, [-20.0, 10.0, 100.0, 100.0]), (3, [400.0, 10.0, 50.0, 50.0])]);
        // A window appeared, moved or closed since the plan: no match.
        assert!(match_owner(&listed, bounds, &keep[..1]).is_none());
        assert!(match_owner(&listed[1..], bounds, &keep).is_none());
        // Two processes with the very same windows: ambiguous, fail closed.
        let twins = [(1u32, win(A, [0.0, 0.0, 10.0, 10.0])), (2, win(B, [0.0, 0.0, 10.0, 10.0]))];
        assert!(match_owner(&twins, bounds, &[[0.0, 0.0, 10.0, 10.0]]).is_none());
        assert!(match_owner(&twins, bounds, &[]).is_none());
    }

    /// Size of a JPEG from its start-of-frame marker.
    fn jpeg_size(j: &[u8]) -> Option<(u32, u32)> {
        let mut i = 2;
        while i + 9 < j.len() {
            if j[i] != 0xFF {
                return None;
            }
            let len = u16::from_be_bytes([j[i + 2], j[i + 3]]) as usize;
            if matches!(j[i + 1], 0xC0..=0xC2) {
                let h = u16::from_be_bytes([j[i + 5], j[i + 6]]) as u32;
                let w = u16::from_be_bytes([j[i + 7], j[i + 8]]) as u32;
                return Some((w, h));
            }
            i += 2 + len;
        }
        None
    }

    mod xvfb {
        use super::*;
        use crate::proc::ProcProbe;
        use freefall_client_core::privacy::{CaptureScope, ProcessProbe, plan_capture};
        use std::io::{BufRead, BufReader, Write as _};
        use std::process::{Child, Command, Stdio};
        use std::time::Duration;
        use x11rb::protocol::xproto::{AtomEnum, CreateWindowAux, PropMode, WindowClass};
        use x11rb::wrapper::ConnectionExt as _;

        fn xvfb(geometry: &str) -> (Child, String) {
            // Never the user's DISPLAY: a private server per test.
            let mut server = Command::new("Xvfb")
                .args(["-displayfd", "1", "-nolisten", "tcp", "-terminate", "-screen", "0", geometry])
                .stdout(Stdio::piped())
                .spawn()
                .expect("Xvfb");
            let mut line = String::new();
            BufReader::new(server.stdout.take().unwrap()).read_line(&mut line).unwrap();
            (server, format!(":{}", line.trim()))
        }

        /// A window owned by a separate process: this test binary re-run as
        /// the `window_helper` test, with the window spec in the environment.
        fn helper(display: &str, spec: &str) -> Child {
            let mut child = Command::new(std::env::current_exe().unwrap())
                .args(["--exact", "x11_capture::tests::xvfb::window_helper", "--ignored", "--nocapture", "--test-threads=1"])
                .env("FF_HELPER_DISPLAY", display)
                .env("FF_HELPER_WINDOW", spec)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let mut out = BufReader::new(child.stdout.take().unwrap());
            let mut line = String::new();
            while out.read_line(&mut line).unwrap() > 0 && !line.contains("HELPER READY") {
                line.clear();
            }
            assert!(line.contains("HELPER READY"), "helper did not start");
            // Keep reading, so the helper's last lines never hit a closed pipe.
            std::thread::spawn(move || std::io::copy(&mut out, &mut std::io::sink()));
            child
        }

        /// Not a test on its own: the window-owning process for the test below.
        #[test]
        #[ignore = "helper process for the Xvfb tests"]
        fn window_helper() {
            let (Ok(display), Ok(spec)) = (std::env::var("FF_HELPER_DISPLAY"), std::env::var("FF_HELPER_WINDOW")) else {
                return;
            };
            let v: Vec<i64> = spec.split(',').map(|s| s.parse().unwrap()).collect();
            let (conn, screen) = x11rb::connect(Some(&display)).unwrap();
            let root = conn.setup().roots[screen].root;
            let id = conn.generate_id().unwrap();
            let aux = CreateWindowAux::new().background_pixel(v[4] as u32);
            let (x, y, w, h) = (v[0] as i16, v[1] as i16, v[2] as u16, v[3] as u16);
            conn.create_window(0, id, root, x, y, w, h, 0, WindowClass::INPUT_OUTPUT, 0, &aux).unwrap();
            let atom = |name: &[u8]| conn.intern_atom(false, name).unwrap().reply().unwrap().atom;
            let pid = atom(b"_NET_WM_PID");
            conn.change_property32(PropMode::REPLACE, id, pid, AtomEnum::CARDINAL, &[std::process::id()]).unwrap();
            // USPosition and USSize, so a window manager keeps the overlap.
            let mut hints = [0u32; 18];
            hints[..5].copy_from_slice(&[1 | 2, x as u32, y as u32, w.into(), h.into()]);
            conn.change_property32(PropMode::REPLACE, id, AtomEnum::WM_NORMAL_HINTS, AtomEnum::WM_SIZE_HINTS, &hints)
                .unwrap();
            conn.map_window(id).unwrap();
            conn.sync().unwrap();
            // A window manager maps the frame a little later.
            std::thread::sleep(Duration::from_millis(500));
            println!("HELPER READY");
            std::io::stdout().flush().unwrap();
            // Live until the parent closes stdin.
            let _ = std::io::stdin().read_line(&mut String::new());
        }

        fn at(rgb: &Rgb, x: i64, y: i64) -> [u8; 3] {
            let i = ((y * rgb.width as i64 + x) * 3) as usize;
            [rgb.data[i], rgb.data[i + 1], rgb.data[i + 2]]
        }

        /// A window of this very process (as the tray popover or the marker
        /// would be) is black in a full-screen frame; another app's is not.
        #[test]
        #[ignore = "requires Xvfb"]
        fn own_windows_stay_out_of_full_screen_frames() {
            let (mut server, display) = xvfb("400x300x24");
            let (conn, screen) = x11rb::connect(Some(&display)).unwrap();
            let conn = Arc::new(conn);
            let root = conn.setup().roots[screen].root;
            let mut other = helper(&display, "200,0,100,100,65280");
            let own = conn.generate_id().unwrap();
            let aux = CreateWindowAux::new().background_pixel(0xff0000);
            conn.create_window(0, own, root, 0, 0, 100, 100, 0, WindowClass::INPUT_OUTPUT, 0, &aux).unwrap();
            let pid = conn.intern_atom(false, b"_NET_WM_PID").unwrap().reply().unwrap().atom;
            conn.change_property32(PropMode::REPLACE, own, pid, AtomEnum::CARDINAL, &[std::process::id()]).unwrap();
            conn.map_window(own).unwrap();
            conn.sync().unwrap();
            std::thread::sleep(Duration::from_millis(300));
            let cap = X11Capture::from_connection(conn.clone(), screen).unwrap();
            let windows = cap.windows();
            let bounds = cap.display_bounds(1).unwrap();
            let full = plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &windows).unwrap();
            let (rgb, owner) = cap.grab_rgb(1, &full).unwrap();
            assert_eq!(owner, None);
            assert_eq!(at(&rgb, 50, 50), [0, 0, 0], "own window is blanked");
            assert_eq!(at(&rgb, 250, 50), [0, 255, 0], "other app stays visible");
            drop(other.stdin.take());
            let _ = other.wait();
            drop((cap, conn));
            let _ = server.kill();
            let _ = server.wait();
        }

        /// The test acts as a reparenting window manager: the target sits in a
        /// blue frame with a 3-pixel border and a 20-pixel title bar, which
        /// the frame must not show (the frame belongs to another client).
        #[test]
        #[ignore = "requires Xvfb"]
        fn private_through_a_reparenting_frame() {
            let (mut server, display) = xvfb("800x600x24");
            let (conn, screen) = x11rb::connect(Some(&display)).unwrap();
            let conn = Arc::new(conn);
            let root = conn.setup().roots[screen].root;
            let cap = X11Capture::from_connection(conn.clone(), screen).unwrap();
            let mut target = helper(&display, "0,0,200,150,16711680");
            let mut other = helper(&display, "150,120,200,150,65280");
            let listed = cap.list.windows().unwrap();
            let pid = target.id();
            let binding = TargetBinding { pid, start_time: ProcProbe.start_time(pid).unwrap() };
            let client = listed.iter().find(|(_, w)| w.owner == binding).unwrap().0;
            let green = listed.iter().find(|(_, w)| w.owner != binding).unwrap().0;

            let frame = conn.generate_id().unwrap();
            let aux = CreateWindowAux::new().background_pixel(0x0000ff).border_pixel(0x0000ff);
            conn.create_window(0, frame, root, 40, 30, 210, 175, 3, WindowClass::INPUT_OUTPUT, 0, &aux).unwrap();
            conn.reparent_window(client, frame, 5, 20).unwrap();
            conn.map_window(frame).unwrap();
            conn.configure_window(green, &x11rb::protocol::xproto::ConfigureWindowAux::new().stack_mode(
                x11rb::protocol::xproto::StackMode::ABOVE,
            ))
            .unwrap();
            let stacking = conn.intern_atom(false, b"_NET_CLIENT_LIST_STACKING").unwrap().reply().unwrap().atom;
            conn.change_property32(PropMode::REPLACE, root, stacking, AtomEnum::WINDOW, &[client, green]).unwrap();
            conn.sync().unwrap();
            std::thread::sleep(Duration::from_millis(300));

            let windows = cap.windows();
            // Inside origin: frame 40,30 + border 3 + offset 5,20.
            let t = windows.iter().find(|w| w.owner == binding).unwrap();
            assert_eq!(t.rect, [48.0, 53.0, 200.0, 150.0]);
            let bounds = cap.display_bounds(1).unwrap();
            let full = plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &windows).unwrap();
            let (rgb, _) = cap.grab_rgb(1, &full).unwrap();
            assert_eq!(at(&rgb, 41, 31), [0, 0, 255], "border on screen");
            assert_eq!(at(&rgb, 60, 40), [0, 0, 255], "title bar on screen");
            assert_eq!(at(&rgb, 200, 180), [0, 255, 0], "other window on top");

            let scope = CaptureScope::Private { display: 1, binding, name: "helper".into() };
            let plan = plan_capture(&scope, bounds, &windows).unwrap();
            assert_eq!(plan.region, [40.0, 45.0, 216.0, 166.0]);
            let (rgb, owner) = cap.grab_rgb(1, &plan).unwrap();
            assert_eq!(owner, Some(binding));
            for (x, y) in [(48, 53), (247, 202), (200, 180)] {
                assert_eq!(at(&rgb, x - 40, y - 45), [255, 0, 0], "target pixel at {x},{y}");
            }
            for (x, y) in [(41, 46), (47, 52), (100, 50)] {
                assert_eq!(at(&rgb, x - 40, y - 45), [0, 0, 0], "frame stays black at {x},{y}");
            }
            assert!(!rgb.data.chunks_exact(3).any(|p| p == [0, 255, 0] || p == [0, 0, 255]));

            drop(target.stdin.take());
            drop(other.stdin.take());
            let _ = target.wait();
            let _ = other.wait();
            drop((cap, conn));
            let _ = server.kill();
            let _ = server.wait();
        }

        /// Set FF_TEST_WM to a window manager command (e.g. `openbox`,
        /// `kwin_x11`) to run the same checks with reparenting frames.
        #[test]
        #[ignore = "requires Xvfb"]
        fn full_screen_and_private_on_xvfb() {
            let (mut server, display) = xvfb("1024x768x24");
            let mut wm = std::env::var("FF_TEST_WM").ok().map(|cmd| {
                let wm = Command::new("sh").args(["-c", &format!("exec {cmd}")]).env("DISPLAY", &display).spawn().unwrap();
                std::thread::sleep(Duration::from_secs(2));
                wm
            });
            let (conn, screen) = x11rb::connect(Some(&display)).unwrap();
            let mut cap = X11Capture::from_connection(Arc::new(conn), screen).unwrap();
            // Red target at (50,50) 200x150; a green window of another process on top.
            let mut target = helper(&display, "50,50,200,150,16711680");
            let mut other = helper(&display, "100,100,200,150,65280");
            std::thread::sleep(Duration::from_millis(300));

            let displays = cap.displays();
            assert_eq!(displays.len(), 1);
            let d = &displays[0];
            assert_eq!((d.id, d.width_pt, d.height_pt, d.scale, d.origin), (1, 1024.0, 768.0, 1.0, [0.0, 0.0]));
            let bounds = cap.display_bounds(1).unwrap();
            assert_eq!(bounds, [0.0, 0.0, 1024.0, 768.0]);
            assert!(cap.display_bounds(2).is_none() && cap.display_bounds(0).is_none());

            let pid = target.id();
            let binding = TargetBinding { pid, start_time: ProcProbe.start_time(pid).unwrap() };
            let windows = cap.windows();
            let rect = |mine: bool| {
                let w = windows.iter().find(|w| (w.owner == binding) == mine).expect("helper window listed");
                w.rect.map(|v| v as i64)
            };
            let (t, o) = (rect(true), rect(false));
            assert_eq!(windows.len(), 2, "{windows:?}");
            // A point of the target only, and one where the other window covers it.
            let solo = (t[0] + 4, t[1] + 4);
            let (ox, oy) = (o[0].max(t[0]), o[1].max(t[1]));
            let under = ((ox + (t[0] + t[2]).min(o[0] + o[2])) / 2, (oy + (t[1] + t[3]).min(o[1] + o[3])) / 2);

            // Full screen: the right size, and the green window covers the red one.
            let full = plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &windows).unwrap();
            let (rgb, owner) = cap.grab_rgb(1, &full).unwrap();
            assert_eq!((rgb.width, rgb.height, owner), (1024, 768, None));
            assert_eq!(at(&rgb, solo.0, solo.1), [255, 0, 0]);
            assert_eq!(at(&rgb, under.0, under.1), [0, 255, 0]);
            let frame = cap.grab(1, &full).unwrap();
            assert_eq!((frame.width, frame.height, frame.owner), (1024, 768, None));
            assert_eq!(jpeg_size(&frame.jpeg), Some((1024, 768)));

            // Private: only the target's pixels, even under the other window.
            let scope = CaptureScope::Private { display: 1, binding, name: "helper".into() };
            let plan = plan_capture(&scope, bounds, &cap.windows()).unwrap();
            if wm.is_none() {
                assert_eq!(plan.region, [42.0, 42.0, 216.0, 166.0]);
            }
            let (rgb, owner) = cap.grab_rgb(1, &plan).unwrap();
            assert_eq!(owner, Some(binding));
            let r = plan.region.map(|v| v as i64);
            assert_eq!((rgb.width as i64, rgb.height as i64), (r[2], r[3]));
            let last = (t[0] + t[2] - 1, t[1] + t[3] - 1);
            for (x, y) in [solo, under, last] {
                assert_eq!(at(&rgb, x - r[0], y - r[1]), [255, 0, 0], "target pixel at {x},{y}");
            }
            for (x, y) in [(2, 2), (r[2] - 3, r[3] - 3)] {
                assert_eq!(at(&rgb, x, y), [0, 0, 0], "padding stays black at {x},{y}");
            }
            assert!(!rgb.data.chunks_exact(3).any(|p| p == [0, 255, 0]), "no pixel of the other process");
            let frame = cap.grab(1, &plan).unwrap();
            assert_eq!(frame.owner, Some(binding));
            assert_eq!(jpeg_size(&frame.jpeg), Some((rgb.width, rgb.height)));

            // The target exits: the plan no longer matches anything; no frame.
            drop(target.stdin.take());
            target.wait().unwrap();
            std::thread::sleep(Duration::from_millis(200));
            assert!(cap.grab(1, &plan).is_err());
            drop(other.stdin.take());
            other.wait().unwrap();
            drop(cap);
            if let Some(wm) = wm.as_mut() {
                let _ = wm.kill();
                let _ = wm.wait();
            }
            let _ = server.kill();
            let _ = server.wait();
        }
    }
}
