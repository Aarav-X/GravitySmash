//! Push-to-talk microphone capture with cpal (WASAPI on Windows).
//!
//! Audio is captured at the device's own rate and channel layout, then
//! downmixed and resampled to the brain's wire format: PCM16 LE, 24 kHz,
//! mono (`clients/core/src/media.rs`).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};

pub const TARGET_RATE: u32 = 24_000;
const MAX_SECONDS: usize = 60;

pub struct Recording {
    stream: cpal::Stream,
    buf: Arc<Mutex<Vec<f32>>>,
    rate: u32,
    channels: u16,
    overflow: Arc<AtomicBool>,
}

impl Recording {
    /// Open the default microphone and start capturing.
    pub fn start() -> Result<Recording, String> {
        let host = cpal::default_host();
        let device = host.default_input_device().ok_or("no microphone found")?;
        let supported = device.default_input_config().map_err(|e| format!("microphone: {e}"))?;
        let format = supported.sample_format();
        let config = supported.config();
        let rate = config.sample_rate;
        let channels = config.channels;
        let buf = Arc::new(Mutex::new(Vec::new()));
        let overflow = Arc::new(AtomicBool::new(false));
        let cap = rate as usize * channels as usize * MAX_SECONDS;

        let b = buf.clone();
        let o = overflow.clone();
        let err_fn = |e| eprintln!("microphone stream error: {e}");
        let stream = match format {
            cpal::SampleFormat::F32 => device
                .build_input_stream::<f32, _, _>(
                    config,
                    move |data, _| {
                        let mut b = b.lock().unwrap_or_else(|e| e.into_inner());
                        if b.len() + data.len() > cap {
                            o.store(true, Ordering::Relaxed);
                            return;
                        }
                        b.extend_from_slice(data);
                    },
                    err_fn,
                    None,
                )
                .map_err(|e| format!("microphone: {e}"))?,
            cpal::SampleFormat::I16 => {
                let b = buf.clone();
                let o = overflow.clone();
                device
                    .build_input_stream::<i16, _, _>(
                        config,
                        move |data, _| {
                            let mut b = b.lock().unwrap_or_else(|e| e.into_inner());
                            if b.len() + data.len() > cap {
                                o.store(true, Ordering::Relaxed);
                                return;
                            }
                            b.extend(data.iter().map(|&s| s as f32 / 32768.0));
                        },
                        err_fn,
                        None,
                    )
                    .map_err(|e| format!("microphone: {e}"))?
            }
            other => return Err(format!("microphone sample format {other:?} is not supported")),
        };
        stream.play().map_err(|e| format!("microphone: {e}"))?;
        Ok(Recording { stream, buf, rate, channels, overflow })
    }

    /// How many seconds have been captured.
    pub fn seconds(&self) -> f32 {
        let b = self.buf.lock().unwrap_or_else(|e| e.into_inner());
        b.len() as f32 / (self.rate as f32 * self.channels as f32)
    }

    pub fn overflowed(&self) -> bool {
        self.overflow.load(Ordering::Relaxed)
    }

    /// Stop capturing and convert to PCM16 LE, 24 kHz, mono.
    pub fn finish(self) -> Vec<u8> {
        // Stop the callback before reading the buffer out.
        drop(self.stream);
        let raw = self.buf.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let pcm = pcm16_24k_mono(&raw, self.rate, self.channels);
        pcm.iter().flat_map(|s| s.to_le_bytes()).collect()
    }
}

/// Downmix to mono and resample linearly to 24 kHz, returning i16 samples.
pub fn pcm16_24k_mono(samples: &[f32], rate: u32, channels: u16) -> Vec<i16> {
    let ch = channels.max(1) as usize;
    let frames = samples.len() / ch;
    if frames == 0 || rate == 0 {
        return Vec::new();
    }
    let mut mono = Vec::with_capacity(frames);
    for i in 0..frames {
        let mut sum = 0.0f32;
        for c in 0..ch {
            sum += samples[i * ch + c];
        }
        mono.push(sum / ch as f32);
    }
    if rate == TARGET_RATE {
        return mono.iter().map(|&x| to_i16(x)).collect();
    }
    let ratio = TARGET_RATE as f64 / rate as f64;
    let out_len = ((mono.len() as f64) * ratio).floor() as usize;
    let mut out = Vec::with_capacity(out_len);
    for j in 0..out_len {
        let src = j as f64 / ratio;
        let i0 = src.floor() as usize;
        let frac = (src - i0 as f64) as f32;
        let a = mono.get(i0).copied().unwrap_or(0.0);
        let b = mono.get(i0 + 1).copied().unwrap_or(a);
        out.push(to_i16(a + (b - a) * frac));
    }
    out
}

fn to_i16(x: f32) -> i16 {
    (x.clamp(-1.0, 1.0) * 32767.0) as i16
}

/// RMS level of a PCM16 buffer, for a simple silence check in tests.
#[cfg(test)]
pub fn rms(pcm16: &[u8]) -> f32 {
    let samples: Vec<i16> = pcm16
        .chunks_exact(2)
        .map(|c| i16::from_le_bytes([c[0], c[1]]))
        .collect();
    if samples.is_empty() {
        return 0.0;
    }
    let sum: f64 = samples.iter().map(|&s| (s as f64 / 32768.0).powi(2)).sum();
    (sum / samples.len() as f64).sqrt() as f32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stereo_48k_is_downmixed_and_resampled_to_half_the_frames() {
        // 0.1 s of stereo 48 kHz: 4800 frames -> 2400 frames at 24 kHz.
        let mut samples = Vec::new();
        for i in 0..4800 {
            let v = (i as f32 / 48.0).sin() * 0.5;
            samples.push(v);
            samples.push(v);
        }
        let pcm = pcm16_24k_mono(&samples, 48_000, 2);
        assert_eq!(pcm.len(), 2400);
        assert!(pcm.iter().any(|&s| s != 0), "signal survives");
    }

    #[test]
    fn a_24k_mono_signal_passes_through_unchanged() {
        let samples = [0.0f32, 0.5, -0.5, 1.0];
        assert_eq!(pcm16_24k_mono(&samples, 24_000, 1), vec![0, 16383, -16383, 32767]);
    }

    #[test]
    fn silence_and_empty_input() {
        assert!(pcm16_24k_mono(&[], 44_100, 1).is_empty());
        assert_eq!(rms(&[0u8; 400]), 0.0);
    }
}
