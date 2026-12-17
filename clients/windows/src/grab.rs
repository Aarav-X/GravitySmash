//! The decisions of one Private-mode grab, pure: which windows keep their
//! layers after the owner re-check that follows each read, whether any
//! stream produced new pixels, the cache key the kept layers form, and
//! which window streams must be dropped.
//!
//! The Windows backend only performs the reads and feeds plain values in,
//! so every decision a mutant could flip (a changed window ignored, a
//! failed owner check accepted, a key built without the layers) is covered
//! by a test here on any OS.

use std::collections::HashMap;

use freefall_client_core::privacy::TargetBinding;

use crate::reuse::GrabKey;
use crate::winlist;

/// A layer the capture plan asked for: the window, its rect and the kept
/// part, in global points.
pub type LayerSpec = (isize, [f64; 4], [f64; 4]);

/// What reading one window's stream returned: whether it produced new
/// pixels, and the window's owner (pid plus process start time) read again
/// after the capture.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowRead {
    pub changed: bool,
    pub owner: (u32, Option<u64>),
}

/// The layers `keep` takes from `order` (the target's windows, bottom
/// first), checked against the target's process identity. A listed window
/// whose owner is not `target` fails the whole grab: the plan and the
/// live desktop disagree.
pub fn wanted_layers(
    order: &[(isize, [f64; 4])],
    keep: &[[f64; 4]],
    target: TargetBinding,
    mut owner: impl FnMut(isize) -> (u32, Option<u64>),
) -> Result<Vec<LayerSpec>, String> {
    let mut wanted = Vec::new();
    for (hwnd, rect) in order {
        let (pid, start_time) = owner(*hwnd);
        if !winlist::owns(target, pid, start_time) {
            return Err("capture: a window changed owner".into());
        }
        for k in keep {
            if let Some(part) = winlist::intersect(*rect, *k) {
                wanted.push((*hwnd, *rect, part));
            }
        }
    }
    Ok(wanted)
}

/// Outcome of reading every wanted window once.
pub struct PrivateGrab {
    /// Kept layers (owned windows only), bottom first.
    pub layers: Vec<LayerSpec>,
    /// Whether any stream produced new pixels (forces a re-encode).
    pub changed: bool,
    /// The cache key for this grab's layers and mask.
    pub key: GrabKey,
    /// Windows whose post-read owner check failed; their streams must be
    /// closed and their pixels never composited.
    pub dropped: Vec<isize>,
}

/// Read each distinct window in `wanted` once, re-check its owner after
/// the read, drop every layer of a window that fails the check, and build
/// the cache key for the layers that survive.
///
/// `changed` is true if any read produced new pixels; a window that changed
/// must never leave `changed` false or the cache would serve its old frame
/// forever. A window contributing several layers is still read only once.
pub fn read_and_keep(
    target: TargetBinding,
    region: [f64; 4],
    masks: &[[f64; 4]],
    wanted: &[LayerSpec],
    mut read: impl FnMut(isize) -> Result<WindowRead, String>,
) -> Result<PrivateGrab, String> {
    let mut checked: HashMap<isize, bool> = HashMap::new();
    let mut layers: Vec<LayerSpec> = Vec::with_capacity(wanted.len());
    let mut changed = false;
    let mut dropped = Vec::new();
    for (hwnd, rect, part) in wanted {
        let owned = match checked.get(hwnd) {
            Some(&owned) => owned,
            None => {
                let r = read(*hwnd)?;
                changed |= r.changed;
                let owned = winlist::owns(target, r.owner.0, r.owner.1);
                if !owned {
                    dropped.push(*hwnd);
                }
                checked.insert(*hwnd, owned);
                owned
            }
        };
        if owned {
            layers.push((*hwnd, *rect, *part));
        }
    }
    if layers.is_empty() {
        return Err("capture: no window of the target app on screen".into());
    }
    let key = GrabKey::private(target, region, layers.clone(), masks);
    Ok(PrivateGrab {
        layers,
        changed,
        key,
        dropped,
    })
}

impl PrivateGrab {
    #[cfg(test)]
    fn key_contains_window(&self, hwnd: isize) -> bool {
        match &self.key {
            GrabKey::Private { layers, .. } => layers.iter().any(|(h, _, _)| *h == hwnd),
            GrabKey::Full { .. } => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reuse::FrameCache;
    use freefall_client_core::backend::Frame;

    const TARGET: TargetBinding = TargetBinding { pid: 42, start_time: 7 };
    const OTHER: u32 = 99;
    const REGION: [f64; 4] = [0.0, 0.0, 200.0, 200.0];
    const FULL: [f64; 4] = [0.0, 0.0, 200.0, 200.0];

    fn frame() -> Frame {
        Frame {
            jpeg: b"jpeg".to_vec(),
            width: 2,
            height: 1,
            owner: Some(TARGET),
        }
    }

    fn owned(_hwnd: isize) -> (u32, Option<u64>) {
        (TARGET.pid, Some(TARGET.start_time))
    }

    #[test]
    fn wanted_layers_keeps_only_the_intersection_and_fails_on_a_changed_owner() {
        let order = vec![
            (10isize, [0.0, 0.0, 100.0, 100.0]),
            (20isize, [50.0, 50.0, 100.0, 100.0]),
        ];
        let wanted = wanted_layers(&order, &[FULL], TARGET, owned).unwrap();
        assert_eq!(wanted.len(), 2);
        assert_eq!(wanted[0], (10, order[0].1, [0.0, 0.0, 100.0, 100.0]));
        assert_eq!(wanted[1], (20, order[1].1, [50.0, 50.0, 100.0, 100.0]));

        // A layer outside every keep rect is not wanted.
        let wanted = wanted_layers(&order, &[[0.0, 0.0, 10.0, 10.0]], TARGET, owned).unwrap();
        assert_eq!(wanted.len(), 1);
        assert_eq!(wanted[0].0, 10);

        // A listed window whose owner changed fails the grab.
        let err = wanted_layers(&order, &[FULL], TARGET, |hwnd| {
            if hwnd == 20 { (OTHER, Some(1)) } else { owned(hwnd) }
        })
        .unwrap_err();
        assert!(err.contains("changed owner"), "{err}");
        let err = wanted_layers(&order, &[FULL], TARGET, |hwnd| {
            if hwnd == 20 {
                (TARGET.pid, Some(TARGET.start_time + 1))
            } else {
                owned(hwnd)
            }
        })
        .unwrap_err();
        assert!(err.contains("changed owner"), "{err}");
    }

    #[test]
    fn a_window_that_changes_forces_a_rebuild_and_the_same_window_does_not() {
        let wanted = vec![(10isize, FULL, FULL)];
        let unchanged = read_and_keep(TARGET, REGION, &[], &wanted, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        })
        .unwrap();
        assert!(!unchanged.changed);
        let mut cache = FrameCache::new();
        cache.remember(unchanged.key.clone(), &frame());
        assert!(cache.reuse(&unchanged.key, unchanged.changed).is_some());

        // A changed window must reach `changed` and force a re-encode: a
        // stale frame served here would never update again.
        let changed = read_and_keep(TARGET, REGION, &[], &wanted, |_| {
            Ok(WindowRead {
                changed: true,
                owner: owned(10),
            })
        })
        .unwrap();
        assert!(changed.changed, "a changed window must force a rebuild");
        assert!(
            cache.reuse(&changed.key, changed.changed).is_none(),
            "a changed window must not reuse the old frame"
        );
    }

    #[test]
    fn a_window_that_opens_closes_or_moves_changes_the_key() {
        let base = vec![(10isize, [0.0, 0.0, 100.0, 100.0], [0.0, 0.0, 100.0, 100.0])];
        let mut cache = FrameCache::new();
        let first = read_and_keep(TARGET, REGION, &[], &base, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        })
        .unwrap();
        cache.remember(first.key.clone(), &frame());

        // Another window opened: the layer list is part of the key.
        let opened = vec![
            base[0],
            (20isize, [100.0, 0.0, 100.0, 100.0], [100.0, 0.0, 100.0, 100.0]),
        ];
        let grab = read_and_keep(TARGET, REGION, &[], &opened, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        })
        .unwrap();
        assert!(cache.reuse(&grab.key, grab.changed).is_none());
        // Moving the same window changes the key too.
        let moved = vec![(10isize, [5.0, 0.0, 100.0, 100.0], [5.0, 0.0, 100.0, 100.0])];
        let grab = read_and_keep(TARGET, REGION, &[], &moved, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        })
        .unwrap();
        assert!(cache.reuse(&grab.key, grab.changed).is_none());
        // Same layers and mask reuse the frame.
        let same = read_and_keep(TARGET, REGION, &[], &base, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        })
        .unwrap();
        assert!(cache.reuse(&same.key, same.changed).is_some());
    }

    #[test]
    fn a_window_failing_the_post_read_owner_check_is_dropped_with_all_its_layers() {
        let wanted = vec![
            (10isize, FULL, [0.0, 0.0, 50.0, 50.0]),
            (10isize, FULL, [50.0, 50.0, 50.0, 50.0]),
            (20isize, FULL, FULL),
        ];
        let mut reads = Vec::new();
        let grab = read_and_keep(TARGET, REGION, &[], &wanted, |hwnd| {
            reads.push(hwnd);
            Ok(WindowRead {
                changed: false,
                owner: if hwnd == 10 {
                    // The frame was handed to another process after the
                    // first check, or the pid was reused.
                    (OTHER, Some(1))
                } else {
                    owned(hwnd)
                },
            })
        })
        .unwrap();
        assert_eq!(reads, vec![10, 20], "each window is read once, even with two layers");
        assert_eq!(grab.dropped, vec![10]);
        assert_eq!(grab.layers.len(), 1);
        assert_eq!(grab.layers[0].0, 20);
        assert!(
            !grab.key_contains_window(10),
            "a dropped window's layer is not in the key"
        );
    }

    #[test]
    fn no_surviving_window_is_an_error_and_no_frame() {
        let wanted = vec![(10isize, FULL, FULL)];
        let err = read_and_keep(TARGET, REGION, &[], &wanted, |_| {
            Ok(WindowRead {
                changed: false,
                owner: (TARGET.pid, None),
            })
        })
        .err()
        .expect("no owned window");
        assert!(err.contains("no window of the target app on screen"), "{err}");
    }

    #[test]
    fn a_read_error_propagates_and_the_cache_clears() {
        let wanted = vec![(10isize, FULL, FULL)];
        let mut cache = FrameCache::new();
        let ok = read_and_keep(TARGET, REGION, &[], &wanted, |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        });
        cache.remember(ok.as_ref().unwrap().key.clone(), &frame());
        let failed = cache.after_result(read_and_keep(TARGET, REGION, &[], &wanted, |_| {
            Err("capture: window item failed".into())
        }));
        assert!(failed.is_err());
        assert!(
            cache.reuse(&ok.unwrap().key, false).is_none(),
            "a failed grab clears the cache"
        );
    }

    #[test]
    fn a_changed_mask_changes_the_key() {
        let wanted = vec![(10isize, FULL, FULL)];
        let read = |_| {
            Ok(WindowRead {
                changed: false,
                owner: owned(10),
            })
        };
        let masked = read_and_keep(TARGET, REGION, &[[10.0, 10.0, 80.0, 24.0]], &wanted, read).unwrap();
        let unmasked = read_and_keep(TARGET, REGION, &[], &wanted, read).unwrap();
        assert_ne!(masked.key, unmasked.key);
    }
}
