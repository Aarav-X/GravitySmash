//! Reuse of the last encoded frame when a capture cycle produced no new
//! pixels, pure.
//!
//! Windows.Graphics.Capture only sends a frame when the captured pixels
//! changed, and `win::capture::Stream` keeps that last readback. When no
//! stream produced a new frame and the capture plan is unchanged, the last
//! encoded JPEG is still exact: cropping, downscaling, compositing and WIC
//! encoding would only repeat the same work on every heartbeat.

use freefall_client_core::backend::Frame;
use freefall_client_core::privacy::TargetBinding;

/// Everything a frame's pixels depend on besides whether a source stream
/// produced a new frame. Equal keys with an unchanged source can reuse the
/// last encoded frame.
///
/// The privacy mask is part of the key: a frame encoded before a field was
/// masked (or with a different mask) is never reused once the mask changes.
#[derive(Debug, Clone, PartialEq)]
pub enum GrabKey {
    Full {
        display: u32,
        region: [f64; 4],
        /// Password-field rects blacked out before encoding.
        masks: Vec<[f64; 4]>,
    },
    Private {
        target: TargetBinding,
        region: [f64; 4],
        /// One entry per composited layer: window, its rect and the kept
        /// part, bottom first.
        layers: Vec<(isize, [f64; 4], [f64; 4])>,
        /// Password-field rects blacked out before encoding.
        masks: Vec<[f64; 4]>,
    },
}

impl GrabKey {
    pub fn full(display: u32, region: [f64; 4], masks: &[[f64; 4]]) -> GrabKey {
        GrabKey::Full {
            display,
            region,
            masks: masks.to_vec(),
        }
    }

    pub fn private(
        target: TargetBinding,
        region: [f64; 4],
        layers: Vec<(isize, [f64; 4], [f64; 4])>,
        masks: &[[f64; 4]],
    ) -> GrabKey {
        GrabKey::Private {
            target,
            region,
            layers,
            masks: masks.to_vec(),
        }
    }
}

/// The last encoded frame and the capture key it was encoded for.
pub struct FrameCache<K> {
    last: Option<(K, Frame)>,
}

impl<K> FrameCache<K> {
    pub fn new() -> Self {
        FrameCache { last: None }
    }

    /// Forget the cached frame (layout change, stop, failure).
    pub fn clear(&mut self) {
        self.last = None;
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
}

impl<K> FrameCache<K> {
    /// A failed grab can have used up a stream's new frame without encoding
    /// it, so the cached frame may be older than the streams: clear it so the
    /// next grab builds a fresh one.
    pub fn after_result<T>(&mut self, result: Result<T, String>) -> Result<T, String> {
        if result.is_err() {
            self.clear();
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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

    #[test]
    fn a_failed_grab_clears_the_cached_frame_and_a_successful_one_keeps_it() {
        let mut cache = FrameCache::new();
        let key = GrabKey::full(1, [0.0, 0.0, 100.0, 100.0], &[]);
        cache.remember(key.clone(), &frame(b"first"));

        let ok = cache.after_result::<&str>(Ok("ok"));
        assert!(ok.is_ok());
        assert!(cache.reuse(&key, false).is_some(), "a successful grab keeps the frame");

        let failed = cache.after_result::<&str>(Err("capture failed".into()));
        assert!(failed.is_err());
        assert!(
            cache.reuse(&key, false).is_none(),
            "a failed grab must not leave a frame that could be reused"
        );
    }

    #[test]
    fn a_changed_privacy_mask_rebuilds_the_frame() {
        let target = TargetBinding { pid: 42, start_time: 7 };
        let region = [0.0, 0.0, 200.0, 200.0];
        let layers = vec![(10isize, [0.0, 0.0, 100.0, 100.0], [0.0, 0.0, 100.0, 100.0])];
        let mask = [[10.0, 10.0, 80.0, 24.0]];

        let mut cache = FrameCache::new();
        let masked = GrabKey::private(target, region, layers.clone(), &mask);
        cache.remember(masked.clone(), &frame(b"masked"));

        let unmasked = GrabKey::private(target, region, layers, &[]);
        assert!(
            cache.reuse(&unmasked, false).is_none(),
            "a frame encoded with a different mask must not be reused"
        );
        assert!(cache.reuse(&masked, false).is_some());

        let mut full = FrameCache::new();
        let full_masked = GrabKey::full(1, region, &mask);
        full.remember(full_masked.clone(), &frame(b"full-masked"));
        assert!(full.reuse(&GrabKey::full(1, region, &[]), false).is_none());
        assert!(full.reuse(&full_masked, false).is_some());
    }
}
