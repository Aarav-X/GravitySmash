//! Reuse of the last encoded frame when a capture cycle produced no new
//! pixels, pure.
//!
//! Windows.Graphics.Capture only sends a frame when the captured pixels
//! changed, and `win::capture::Stream` keeps that last readback. When no
//! stream produced a new frame and the capture plan is unchanged, the last
//! encoded JPEG is still exact: cropping, downscaling, compositing and WIC
//! encoding would only repeat the same work on every heartbeat.

use freefall_client_core::backend::Frame;

/// The last encoded frame and the capture key it was encoded for.
pub struct FrameCache<K> {
    last: Option<(K, Frame)>,
}

impl<K> FrameCache<K> {
    pub fn new() -> Self {
        FrameCache { last: None }
    }
}

impl<K> Default for FrameCache<K> {
    fn default() -> Self {
        Self::new()
    }
}

impl<K: PartialEq> FrameCache<K> {
    /// The last encoded frame when no source produced new pixels and the
    /// capture key (display/region, or the target's window layers) matches.
    /// A changed source or a different key rebuilds the frame.
    pub fn reuse(&self, key: &K, source_changed: bool) -> Option<Frame> {
        if source_changed {
            return None;
        }
        let (stored_key, frame) = self.last.as_ref()?;
        (stored_key == key).then(|| frame.clone())
    }

    /// Remember the frame just encoded for `key`.
    pub fn remember(&mut self, key: K, frame: &Frame) {
        self.last = Some((key, frame.clone()));
    }

    /// Forget the cached frame (layout change, stop, failure).
    pub fn clear(&mut self) {
        self.last = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::privacy::TargetBinding;

    fn frame(bytes: &[u8]) -> Frame {
        Frame {
            jpeg: bytes.to_vec(),
            width: 2,
            height: 1,
            owner: None,
        }
    }

    #[test]
    fn an_unchanged_source_with_the_same_key_reuses_the_frame() {
        let mut cache = FrameCache::new();
        assert!(cache.reuse(&("display", 1), false).is_none(), "nothing stored yet");
        let first = frame(b"first");
        cache.remember(("display", 1), &first);
        let reused = cache.reuse(&("display", 1), false).expect("unchanged frame");
        assert_eq!(reused.jpeg, b"first");
    }

    #[test]
    fn a_changed_source_always_rebuilds() {
        let mut cache = FrameCache::new();
        cache.remember(("display", 1), &frame(b"first"));
        assert!(cache.reuse(&("display", 1), true).is_none());
        let second = frame(b"second");
        cache.remember(("display", 1), &second);
        assert_eq!(cache.reuse(&("display", 1), false).unwrap().jpeg, b"second");
    }

    #[test]
    fn a_different_plan_rebuilds_even_when_nothing_changed() {
        let mut cache = FrameCache::new();
        cache.remember(("display", 1), &frame(b"first"));
        assert!(cache.reuse(&("display", 2), false).is_none());
        // A new region for the same display is a different key too.
        let mut crop = FrameCache::new();
        crop.remember(("display", 1, [0, 0, 100, 100]), &frame(b"crop"));
        assert!(crop.reuse(&("display", 1, [0, 0, 100, 200]), false).is_none());
        assert!(crop.reuse(&("display", 1, [0, 0, 100, 100]), false).is_some());
    }

    #[test]
    fn clear_forgets_the_frame_and_owner_is_kept() {
        let target = TargetBinding { pid: 42, start_time: 7 };
        let mut cache = FrameCache::new();
        let mut private = frame(b"private");
        private.owner = Some(target);
        cache.remember(target, &private);
        let reused = cache.reuse(&target, false).unwrap();
        assert_eq!(reused.owner, Some(target));
        cache.clear();
        assert!(cache.reuse(&target, false).is_none());
    }
}
