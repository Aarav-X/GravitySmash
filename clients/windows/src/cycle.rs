//! One capture cycle's shared window probe, pure.
//!
//! A capture cycle calls `refresh()` (which starts the cycle), then
//! `windows()` (which probes once and fills the cache), then `grab()` (which
//! takes the list for the Private-mode capture). Caching the list is only
//! safe inside one cycle: a list from before the cycle starts must never
//! reach a later grab.

use std::cell::{Cell, RefCell};

/// The window list cached for one capture cycle.
pub struct WindowCycle<T> {
    /// True between `begin` and `take`: only then may a probed list be cached.
    open: Cell<bool>,
    cached: RefCell<Option<T>>,
}

impl<T> Default for WindowCycle<T> {
    fn default() -> Self {
        Self::new()
    }
}

impl<T> WindowCycle<T> {
    pub fn new() -> Self {
        WindowCycle {
            open: Cell::new(false),
            cached: RefCell::new(None),
        }
    }

    /// Start a capture cycle: any list cached before it is discarded.
    pub fn begin(&self) {
        self.open.set(true);
        self.cached.borrow_mut().take();
    }

    /// The window list for this read, computed with `probe` once per cycle.
    /// Outside a cycle (before `begin`, or after `take`) it probes fresh and
    /// does not cache, so a stray read cannot seed a later grab.
    pub fn list(&self, probe: impl FnOnce() -> T) -> T
    where
        T: Clone,
    {
        if let Some(cached) = self.cached.borrow().as_ref() {
            return cached.clone();
        }
        let fresh = probe();
        if self.open.get() {
            *self.cached.borrow_mut() = Some(fresh.clone());
        }
        fresh
    }

    /// Take this cycle's list for the Private grab. The cycle's reuse ends
    /// here: the next read probes fresh until the next `begin`.
    pub fn take(&self, probe: impl FnOnce() -> T) -> T {
        self.open.set(false);
        self.cached.borrow_mut().take().unwrap_or_else(probe)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    fn probe(counter: &Cell<u32>, value: u32) -> u32 {
        counter.set(counter.get() + 1);
        value
    }

    #[test]
    fn one_cycle_probes_once_and_the_grab_takes_the_same_list() {
        let cycle = WindowCycle::new();
        let count = Cell::new(0);
        cycle.begin();
        let from_windows = cycle.list(|| probe(&count, 1));
        let from_plan = cycle.list(|| probe(&count, 2));
        let from_grab = cycle.take(|| probe(&count, 3));
        assert_eq!(from_windows, 1);
        assert_eq!(from_plan, 1, "the same cycle reuses the window probe");
        assert_eq!(from_grab, 1, "the Private grab gets the cycle's list");
        assert_eq!(count.get(), 1, "one EnumWindows/probe pass per cycle");
    }

    #[test]
    fn a_list_from_before_a_cycle_cannot_reach_a_later_grab() {
        let cycle = WindowCycle::new();
        let count = Cell::new(0);
        // A read before the cycle starts (for example the runner picking a
        // display) probes fresh and is not cached.
        assert_eq!(cycle.list(|| probe(&count, 1)), 1);
        assert_eq!(count.get(), 1);

        // Cycle 1 caches its list; the grab takes it.
        cycle.begin();
        assert_eq!(cycle.list(|| probe(&count, 2)), 2);
        assert_eq!(cycle.take(|| probe(&count, 3)), 2);
        assert_eq!(count.get(), 2);

        // After take the cycle is closed: a read probes fresh and does not
        // leave a list behind for the next cycle.
        assert_eq!(cycle.list(|| probe(&count, 4)), 4);
        assert_eq!(count.get(), 3);

        // Cycle 2 starts clean and probes its own list.
        cycle.begin();
        assert_eq!(cycle.take(|| probe(&count, 5)), 5);
        assert_eq!(count.get(), 4);
    }

    #[test]
    fn begin_discards_a_list_cached_earlier_without_a_grab() {
        let cycle = WindowCycle::new();
        let count = Cell::new(0);
        cycle.begin();
        assert_eq!(cycle.list(|| probe(&count, 1)), 1);
        // The cycle ends without a Private grab (for example a refused plan);
        // the next cycle must never grab the stale list.
        cycle.begin();
        assert_eq!(cycle.take(|| probe(&count, 2)), 2);
        assert_eq!(count.get(), 2);
    }
}
