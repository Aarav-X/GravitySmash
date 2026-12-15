//! Microphone samples to the protocol's `audio_in` format: PCM16 little
//! endian, 24 kHz, mono. PipeWire is asked for exactly that, but a server may
//! hand back its own rate or channel count, so this converts any interleaved
//! float or 16-bit input, keeping state across buffers.

pub const OUT_RATE: u32 = 24_000;

pub fn f32_to_i16(s: f32) -> i16 {
    if s.is_nan() {
        return 0;
    }
    (s.clamp(-1.0, 1.0) * 32767.0).round() as i16
}

pub fn i16_to_f32(s: i16) -> f32 {
    s as f32 / 32768.0
}

/// Interleaved F32LE bytes to floats. A trailing partial sample is dropped.
pub fn f32le_samples(bytes: &[u8]) -> Vec<f32> {
    bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect()
}

/// Interleaved S16LE bytes to floats.
pub fn s16le_samples(bytes: &[u8]) -> Vec<f32> {
    bytes.chunks_exact(2).map(|b| i16_to_f32(i16::from_le_bytes([b[0], b[1]]))).collect()
}

pub fn to_le_bytes(samples: &[i16]) -> Vec<u8> {
    samples.iter().flat_map(|s| s.to_le_bytes()).collect()
}

/// Down-mix to mono and resample to 24 kHz with linear interpolation. Good
/// enough for speech to text; keeps its position between buffers so chunk
/// edges do not click.
#[derive(Debug, Clone)]
pub struct Converter {
    in_rate: u32,
    channels: usize,
    /// Position of the next output sample, in input frames, relative to `prev`.
    pos: f64,
    /// The last input frame of the previous buffer (mono), if any.
    prev: Option<f32>,
}

impl Converter {
    pub fn new(in_rate: u32, channels: u32) -> Converter {
        Converter { in_rate: in_rate.max(1), channels: channels.max(1) as usize, pos: 0.0, prev: None }
    }

    /// Feed interleaved samples; returns the 24 kHz mono output so far.
    pub fn push(&mut self, interleaved: &[f32]) -> Vec<i16> {
        let mono: Vec<f32> =
            interleaved.chunks_exact(self.channels).map(|f| f.iter().sum::<f32>() / self.channels as f32).collect();
        if mono.is_empty() {
            return Vec::new();
        }
        if self.in_rate == OUT_RATE {
            return mono.into_iter().map(f32_to_i16).collect();
        }
        // Frame 0 of `frames` is the previous buffer's last frame when we have one.
        let mut frames = Vec::with_capacity(mono.len() + 1);
        let carried = self.prev.is_some();
        if let Some(p) = self.prev {
            frames.push(p);
        }
        frames.extend_from_slice(&mono);
        if !carried {
            self.pos = 0.0;
        }
        let step = self.in_rate as f64 / OUT_RATE as f64;
        let mut out = Vec::with_capacity((mono.len() as f64 / step) as usize + 2);
        let last = (frames.len() - 1) as f64;
        while self.pos <= last {
            let i = self.pos.floor() as usize;
            let frac = (self.pos - i as f64) as f32;
            let a = frames[i];
            // pos <= last, so frac is 0 whenever i is the last frame.
            let b = frames.get(i + 1).copied().unwrap_or(a);
            out.push(f32_to_i16(a + (b - a) * frac));
            self.pos += step;
        }
        // Re-base on the last frame, which becomes frame 0 next time.
        self.pos -= last;
        self.prev = frames.last().copied();
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sample_conversion_clamps() {
        assert_eq!(f32_to_i16(0.0), 0);
        assert_eq!(f32_to_i16(1.0), 32767);
        assert_eq!(f32_to_i16(2.0), 32767);
        assert_eq!(f32_to_i16(-3.0), -32767);
        assert_eq!(f32_to_i16(f32::NAN), 0);
        assert_eq!(to_le_bytes(&[1, -2]), vec![1, 0, 0xfe, 0xff]);
        assert_eq!(s16le_samples(&[0, 0x40, 0xff]), vec![0.5]);
        assert_eq!(f32le_samples(&0.25f32.to_le_bytes()), vec![0.25]);
    }

    #[test]
    fn passes_24k_mono_through() {
        let mut c = Converter::new(24_000, 1);
        assert_eq!(c.push(&[0.0, 0.5, -0.5]), vec![0, 16384, -16384]);
    }

    #[test]
    fn downmixes_and_halves_48k_stereo_across_buffers() {
        let mut c = Converter::new(48_000, 2);
        let mut n = 0;
        for _ in 0..10 {
            // 480 stereo frames (10 ms) of L=0.5, R=0.0 -> mono 0.25.
            let buf: Vec<f32> = (0..480).flat_map(|_| [0.5, 0.0]).collect();
            let out = c.push(&buf);
            assert!(out.iter().all(|&s| s == f32_to_i16(0.25)));
            n += out.len();
        }
        // 100 ms in -> 2400 samples out, give or take one at the edge.
        assert!((2399..=2401).contains(&n), "{n}");
    }

    #[test]
    fn upsampling_keeps_a_tone_and_its_length() {
        let mut c = Converter::new(16_000, 1);
        let tone: Vec<f32> = (0..16_000).map(|i| (i as f32 * 2.0 * std::f32::consts::PI * 440.0 / 16_000.0).sin() * 0.5).collect();
        let mut out = Vec::new();
        for chunk in tone.chunks(333) {
            out.extend(c.push(chunk));
        }
        assert!((23_990..=24_001).contains(&out.len()), "{}", out.len());
        // Zero crossings of a 440 Hz tone over one second: about 880.
        let crossings = out.windows(2).filter(|w| (w[0] < 0) != (w[1] < 0)).count();
        assert!((870..=890).contains(&crossings), "{crossings}");
        let peak = out.iter().map(|s| s.unsigned_abs()).max().unwrap();
        assert!((16_000..=16_400).contains(&peak), "{peak}");
    }
}
