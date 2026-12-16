//! The newest frame of a capture stream, shared between the thread that
//! receives frames (PipeWire) and the session that grabs them.
//!
//! Pure, so it is tested on any OS. The stream thread [`FrameSlot::put`]s
//! every frame it can read and [`FrameSlot::skip`]s every buffer it cannot,
//! with the reason. The session waits for the first frame before its first
//! grab ([`FrameSlot::wait_first`]): a portal stream needs a moment after it
//! connects before the compositor sends anything (#967), and when nothing
//! arrives the error says why.

use std::sync::{Condvar, Mutex};
use std::time::{Duration, Instant};

use crate::pixels::PixelFormat;

/// One frame in a 32-bit RGB layout, rows `stride` bytes apart.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RawFrame {
    pub width: u32,
    pub height: u32,
    pub stride: usize,
    pub format: PixelFormat,
    pub data: Vec<u8>,
}

/// Why a buffer from the compositor did not become a frame.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Skip {
    /// The stream agreed on no 32-bit RGB format.
    NoFormat,
    /// The buffer has no memory the CPU can read (for example DMA-BUF).
    NotMapped,
    /// The buffer is smaller than the negotiated size says.
    ShortBuffer,
    /// The compositor marked the buffer as corrupted.
    Corrupted,
}

impl Skip {
    fn explain(self) -> &'static str {
        match self {
            Skip::NoFormat => "the compositor offered no 32-bit RGB format (BGRx, BGRA, RGBx, RGBA)",
            Skip::NotMapped => "the compositor sent buffers the CPU cannot read (DMA-BUF instead of shared memory)",
            Skip::ShortBuffer => "the compositor sent buffers smaller than the negotiated frame size",
            Skip::Corrupted => "the compositor marked every buffer as corrupted",
        }
    }
}

#[derive(Default)]
struct State {
    frame: Option<RawFrame>,
    skipped: Option<Skip>,
}

/// The newest frame, and why the last unreadable buffer was dropped.
#[derive(Default)]
pub struct FrameSlot {
    state: Mutex<State>,
    arrived: Condvar,
}

impl FrameSlot {
    pub fn new() -> FrameSlot {
        FrameSlot::default()
    }

    /// Keep `frame` as the newest one.
    pub fn put(&self, frame: RawFrame) {
        if let Ok(mut s) = self.state.lock() {
            s.frame = Some(frame);
        }
        self.arrived.notify_all();
    }

    /// Note that a buffer was dropped, and why.
    pub fn skip(&self, why: Skip) {
        if let Ok(mut s) = self.state.lock() {
            s.skipped = Some(why);
        }
    }

    /// A copy of the newest frame.
    pub fn latest(&self) -> Option<RawFrame> {
        self.state.lock().ok()?.frame.clone()
    }

    /// Wait until the first frame is here, at most `timeout`.
    pub fn wait_first(&self, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        let mut s = self.state.lock().map_err(|_| "frame slot poisoned".to_string())?;
        while s.frame.is_none() {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                let secs = timeout.as_secs_f64();
                return Err(match s.skipped {
                    Some(why) => format!("no frame from the compositor in {secs:.0} s: {}", why.explain()),
                    None => format!("no frame from the compositor in {secs:.0} s (the stream sent no buffers)"),
                });
            }
            s = self
                .arrived
                .wait_timeout(s, left)
                .map_err(|_| "frame slot poisoned".to_string())?
                .0;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::*;

    fn frame() -> RawFrame {
        RawFrame {
            width: 1,
            height: 1,
            stride: 4,
            format: PixelFormat::BGRX,
            data: vec![1, 2, 3, 0],
        }
    }

    #[test]
    fn waits_for_a_frame_that_arrives_after_the_stream_connects() {
        let slot = Arc::new(FrameSlot::new());
        assert_eq!(slot.latest(), None);
        let sender = slot.clone();
        let t = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(50));
            sender.put(frame());
        });
        slot.wait_first(Duration::from_secs(5)).unwrap();
        assert_eq!(slot.latest(), Some(frame()));
        t.join().unwrap();
    }

    #[test]
    fn a_frame_already_here_needs_no_wait() {
        let slot = FrameSlot::new();
        slot.put(frame());
        slot.wait_first(Duration::ZERO).unwrap();
    }

    #[test]
    fn timeout_without_buffers_says_none_came() {
        let err = FrameSlot::new().wait_first(Duration::from_millis(20)).unwrap_err();
        assert!(err.contains("sent no buffers"), "{err}");
    }

    #[test]
    fn timeout_names_why_the_buffers_were_dropped() {
        let slot = FrameSlot::new();
        slot.skip(Skip::NotMapped);
        let err = slot.wait_first(Duration::from_millis(20)).unwrap_err();
        assert!(err.contains("DMA-BUF"), "{err}");
    }

    #[test]
    fn newest_frame_wins() {
        let slot = FrameSlot::new();
        slot.put(frame());
        let mut newer = frame();
        newer.data = vec![9, 9, 9, 0];
        slot.put(newer.clone());
        assert_eq!(slot.latest(), Some(newer));
    }
}
