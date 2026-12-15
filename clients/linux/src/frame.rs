//! Pixels to a frame: crop to the plan's region, black out everything outside
//! `keep` (Private mode), scale to the wire size, encode JPEG. Shared by the
//! X11 and the portal capture backends. Pure, so it is tested on any OS.

/// Longest frame edge sent to the brain, as the macOS client does.
pub const MAX_EDGE: u32 = 1280;
pub const JPEG_QUALITY: u8 = 70;

/// Tightly packed RGB pixels of one image.
#[derive(Debug, Clone, PartialEq)]
pub struct Rgb {
    pub width: u32,
    pub height: u32,
    pub data: Vec<u8>,
}

impl Rgb {
    /// From 32-bit pixels laid out B, G, R, x (X11 ZPixmap on little-endian,
    /// PipeWire BGRx/BGRA). `stride` is bytes per row.
    pub fn from_bgrx(width: u32, height: u32, stride: usize, src: &[u8]) -> Result<Rgb, String> {
        Self::from_32(width, height, stride, src, [2, 1, 0])
    }

    /// From R, G, B, x pixels (PipeWire RGBx/RGBA).
    pub fn from_rgbx(width: u32, height: u32, stride: usize, src: &[u8]) -> Result<Rgb, String> {
        Self::from_32(width, height, stride, src, [0, 1, 2])
    }

    fn from_32(width: u32, height: u32, stride: usize, src: &[u8], rgb: [usize; 3]) -> Result<Rgb, String> {
        let (w, h) = (width as usize, height as usize);
        if stride < w * 4 || src.len() < stride * h.saturating_sub(1) + w * 4 {
            return Err(format!("short pixel buffer: {} bytes for {width}x{height} stride {stride}", src.len()));
        }
        let mut data = Vec::with_capacity(w * h * 3);
        for y in 0..h {
            let row = &src[y * stride..y * stride + w * 4];
            for px in row.chunks_exact(4) {
                data.extend_from_slice(&[px[rgb[0]], px[rgb[1]], px[rgb[2]]]);
            }
        }
        Ok(Rgb { width, height, data })
    }

    /// Black out every pixel outside `keep` (rects in this image's pixels).
    pub fn mask(&mut self, keep: &[[i64; 4]]) {
        let (w, h) = (self.width as i64, self.height as i64);
        for y in 0..h {
            for x in 0..w {
                let inside = keep.iter().any(|r| x >= r[0] && y >= r[1] && x < r[0] + r[2] && y < r[1] + r[3]);
                if !inside {
                    let i = ((y * w + x) * 3) as usize;
                    self.data[i..i + 3].fill(0);
                }
            }
        }
    }

    /// Nearest-neighbour downscale so the longest edge is at most `max_edge`.
    pub fn fit(self, max_edge: u32) -> Rgb {
        let long = self.width.max(self.height);
        if long <= max_edge || long == 0 {
            return self;
        }
        let nw = ((self.width as u64 * max_edge as u64) / long as u64).max(1) as u32;
        let nh = ((self.height as u64 * max_edge as u64) / long as u64).max(1) as u32;
        let mut data = Vec::with_capacity((nw * nh * 3) as usize);
        for y in 0..nh {
            let sy = (y as u64 * self.height as u64 / nh as u64) as usize;
            for x in 0..nw {
                let sx = (x as u64 * self.width as u64 / nw as u64) as usize;
                let i = (sy * self.width as usize + sx) * 3;
                data.extend_from_slice(&self.data[i..i + 3]);
            }
        }
        Rgb { width: nw, height: nh, data }
    }

    pub fn jpeg(&self, quality: u8) -> Result<Vec<u8>, String> {
        let mut out = Vec::new();
        let enc = jpeg_encoder::Encoder::new(&mut out, quality);
        let (w, h) = (u16::try_from(self.width), u16::try_from(self.height));
        let (Ok(w), Ok(h)) = (w, h) else { return Err("frame too large for JPEG".into()) };
        enc.encode(&self.data, w, h, jpeg_encoder::ColorType::Rgb).map_err(|e| e.to_string())?;
        Ok(out)
    }
}

/// Global-point rects to pixel rects of an image that shows `region` at
/// `size` pixels. Used to turn `CapturePlan::keep` into a mask.
pub fn to_pixels(rects: &[[f64; 4]], region: [f64; 4], size: [u32; 2]) -> Vec<[i64; 4]> {
    let sx = size[0] as f64 / region[2];
    let sy = size[1] as f64 / region[3];
    rects
        .iter()
        .map(|r| {
            let x0 = ((r[0] - region[0]) * sx).floor() as i64;
            let y0 = ((r[1] - region[1]) * sy).floor() as i64;
            let x1 = ((r[0] + r[2] - region[0]) * sx).ceil() as i64;
            let y1 = ((r[1] + r[3] - region[1]) * sy).ceil() as i64;
            [x0, y0, x1 - x0, y1 - y0]
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_masks_scales_and_encodes() {
        // 4x2 BGRx with a 20-byte stride (4 bytes padding per row).
        let mut src = vec![0u8; 40];
        for i in 0..8 {
            let o = (i / 4) * 20 + (i % 4) * 4;
            src[o..o + 4].copy_from_slice(&[10, 20, 30, 255]);
        }
        let mut img = Rgb::from_bgrx(4, 2, 20, &src).unwrap();
        assert_eq!(&img.data[..3], &[30, 20, 10]);
        img.mask(&[[0, 0, 2, 2]]);
        assert_eq!(&img.data[3 * 2..3 * 3], &[0, 0, 0]);
        assert_eq!(&img.data[..3], &[30, 20, 10]);
        let small = img.clone().fit(2);
        assert_eq!((small.width, small.height), (2, 1));
        assert!(img.jpeg(JPEG_QUALITY).unwrap().starts_with(&[0xFF, 0xD8]));
        assert!(Rgb::from_bgrx(4, 2, 8, &src).is_err());
        assert_eq!(to_pixels(&[[110.0, 20.0, 50.0, 10.0]], [100.0, 0.0, 200.0, 100.0], [400, 200]), vec![[20, 40, 100, 20]]);
    }
}
