//! What the window does with input, time and the other windows on screen,
//! OS-neutral: which input is the agent's own, which tray events open it,
//! which keys are shortcuts, when it must draw again, which app comes to the
//! front when Drive needs it, and when a held-back approval may go.
//! `win::ui` reads the values from Windows and acts on the answers.

use std::collections::HashMap;
use std::hash::Hash;

use super::model::{Live, Model};
use crate::winlist::{RawWindow, owner};

/// Input that Drive posted itself (SendInput tags it with `EVENT_TAG` in
/// `dwExtraInfo`; `GetMessageExtraInfo` returns it with the message). The
/// agent never sees Freefall's windows, so a click or key of its own that
/// lands on them must never answer a confirmation or type into the field.
pub fn agent_input(msg: u32, extra: isize) -> bool {
    // Non-client mouse, keyboard (with the characters they make), mouse.
    let input = matches!(msg, 0x00A0..=0x00AD | 0x0100..=0x0109 | 0x0200..=0x020E);
    input && extra as i64 == freefall_client_core::safety::EVENT_TAG
}

/// `NIN_SELECT` and `NIN_KEYSELECT` (`NIN_SELECT | NINF_KEY`).
pub const NIN_SELECT: u32 = 0x0400;
pub const NIN_KEYSELECT: u32 = 0x0401;

/// The tray icon's events that open or hide the window. With
/// `NOTIFYICON_VERSION_4` one click sends both `WM_LBUTTONUP` and
/// `NIN_SELECT`, so only the selections count.
pub fn tray_toggles(event: u32) -> bool {
    matches!(event, NIN_SELECT | NIN_KEYSELECT)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shortcut {
    SelectAll,
    Copy,
    Cut,
    Paste,
}

/// Ctrl+A, C, X and V. AltGr reports Ctrl and Alt together, and with Alt
/// down these keys type characters (AltGr+A is "ą" on a Polish keyboard).
pub fn shortcut(vk: u16, ctrl: bool, alt: bool) -> Option<Shortcut> {
    if !ctrl || alt {
        return None;
    }
    match vk {
        0x41 => Some(Shortcut::SelectAll),
        0x43 => Some(Shortcut::Copy),
        0x58 => Some(Shortcut::Cut),
        0x56 => Some(Shortcut::Paste),
        _ => None,
    }
}

/// The orb's level after `dt` seconds of following `new`: quickly up (0.6
/// of the way per 60th of a second), slowly down (0.2). By time, so it
/// looks the same at any frame rate.
pub fn smooth(old: f32, new: f32, dt: f64) -> f32 {
    let per = if new > old { 0.6f32 } else { 0.2 };
    let steps = (dt * 60.0).max(0.0) as f32;
    old + (new - old) * (1.0 - (1.0 - per).powf(steps))
}

/// When the window shows something new without any input, while nothing
/// moves on its own ([`Model::animating`]): a notice goes, a countdown
/// shows one second less.
pub fn next_change(m: &Model) -> Option<f64> {
    let notice = m.notice.as_ref().map(|n| n.until);
    let seconds = m.confirms.iter().map(|c| {
        let left = (c.deadline - m.now).max(0.0);
        c.deadline - (left.ceil() - 1.0).max(0.0)
    });
    notice.into_iter().chain(seconds).reduce(f64::min)
}

/// The pill shows while the window does not and Live is on or a task
/// runs. A waiting confirmation needs more: the window can be open under
/// the app the user went on working in (Background), so the pill carries
/// the question unless the window is the one in front.
pub fn pill_shows(m: &Model, window_shown: bool, window_front: bool) -> bool {
    let busy = m.live != Live::Off || m.task.is_some();
    (busy && !window_shown) || (!m.confirms.is_empty() && !(window_shown && window_front))
}

/// A click on the tray icon hides the window only when it was the one in
/// front. The click itself puts the taskbar in front, so having lost the
/// front a moment ago (`front_lost_ago`, seconds) counts. A window open
/// under other apps comes forward instead.
pub fn tray_hides(window_shown: bool, window_front: bool, front_lost_ago: Option<f64>) -> bool {
    window_shown && (window_front || front_lost_ago.is_some_and(|s| s < 0.5))
}

/// Windows of the shell: the taskbars, the desktop, the tray overflow,
/// Start and search, Alt+Tab and Task View, menus. A click on the tray
/// icon puts the taskbar in front, so "what was in front" is not the app.
const SHELL_CLASSES: &[&str] = &[
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "Windows.UI.Core.CoreWindow",
    "XamlExplorerHostIslandWindow",
    "Xaml_WindowedPopupClass",
    "MultitaskingViewFrame",
    "ForegroundStaging",
    "TaskListThumbnailWnd",
    "Shell_InputSwitchTopLevelWindow",
    "#32768",
];

/// The app the user was working in, for Drive with the whole screen
/// shared: the topmost window on screen that is neither Freefall's
/// (`own_pid`) nor the shell's. Its window and its app's process.
pub fn app_in_use(windows: &[RawWindow], own_pid: u32) -> Option<(isize, u32)> {
    windows
        .iter()
        .filter(|w| w.on_screen() && !w.tool && w.pid != own_pid)
        .filter(|w| !SHELL_CLASSES.contains(&w.class.as_str()))
        .map(|w| (w.hwnd, owner(w).0))
        .find(|(_, pid)| *pid != own_pid)
}

/// An approval given in the window while Drive acts. Drive's keys go to
/// the app in front, and with one app shared it refuses them elsewhere, so
/// the approval waits until the app the window gave way to is in front
/// (`app`, a process). It also waits for the hand that clicked Allow to
/// rest: pointer moves while the action runs are a takeover and would
/// cancel it. At most [`Release::WAIT`] in all.
#[derive(Debug, Clone, PartialEq)]
pub struct Release {
    pub id: String,
    since: f64,
    app: Option<u32>,
    pointer: (i32, i32),
    still_since: f64,
}

impl Release {
    pub const WAIT: f64 = 1.0;
    /// The pointer has not moved for this long.
    pub const STILL: f64 = 0.15;

    pub fn new(id: String, now: f64, app: Option<u32>, pointer: (i32, i32)) -> Release {
        Release {
            id,
            since: now,
            app,
            pointer,
            still_since: now,
        }
    }

    /// One look at the screen: `front`, the process of the window in front,
    /// and where the pointer is. True when the approval may go.
    pub fn due(&mut self, now: f64, front: u32, pointer: (i32, i32)) -> bool {
        if pointer != self.pointer {
            self.pointer = pointer;
            self.still_since = now;
        }
        let ready = self.app.is_none_or(|a| a == front) && now - self.still_since >= Self::STILL;
        ready || now - self.since >= Self::WAIT
    }
}

/// The device list behind the microphone and speaker menus. Listing
/// listens to each microphone for a moment, so it runs off the window's
/// thread; one at a time. `epoch` counts what makes a late menu wrong: the
/// window hiding, another menu opening. Each list has a number, so one
/// given up on (the audio service hung) never opens a menu or ends the
/// list that took its place.
#[derive(Debug, Default)]
pub struct Listing {
    running: Option<Ask>,
    last: u64,
}

#[derive(Debug, Clone, Copy)]
struct Ask {
    list: u64,
    capture: bool,
    epoch: u64,
    since: f64,
}

impl Listing {
    /// A list this old is given up on: the next click starts another.
    pub const STALE: f64 = 5.0;

    /// Start listing the microphones (`capture`) or speakers: the list's
    /// number, or None while a recent list is still coming (a second click
    /// starts no second list).
    pub fn start(&mut self, capture: bool, epoch: u64, now: f64) -> Option<u64> {
        if self.running.is_some_and(|a| now - a.since < Self::STALE) {
            return None;
        }
        self.last += 1;
        self.running = Some(Ask {
            list: self.last,
            capture,
            epoch,
            since: now,
        });
        Some(self.last)
    }

    /// List `list` arrived: which menu to open (microphone when true), or
    /// None when it was given up on, the window hid or another menu opened
    /// in the meantime.
    pub fn arrived(&mut self, list: u64, epoch: u64, window_shown: bool) -> Option<bool> {
        let ask = self.running.filter(|a| a.list == list)?;
        self.running = None;
        (ask.epoch == epoch && window_shown).then_some(ask.capture)
    }

    /// Starting the list failed: nothing is coming.
    pub fn cancel(&mut self, list: u64) {
        if self.running.is_some_and(|a| a.list == list) {
            self.running = None;
        }
    }

    pub fn running(&self) -> bool {
        self.running.is_some()
    }
}

/// A cache that keeps what was used lately: entries live in the current
/// generation, and when it holds `limit`, it becomes the old one. A lookup
/// in the old generation moves the entry back, so what every frame uses
/// stays and the rest goes after two turns. At most `2 * limit` entries.
#[derive(Debug)]
pub struct Cache<K, V> {
    current: HashMap<K, V>,
    old: HashMap<K, V>,
    limit: usize,
}

impl<K: Hash + Eq, V: Clone> Cache<K, V> {
    pub fn new(limit: usize) -> Self {
        Cache {
            current: HashMap::new(),
            old: HashMap::new(),
            limit: limit.max(1),
        }
    }

    /// The value for `key`, made by `make` when it is not kept (None is not kept).
    pub fn get_or(&mut self, key: K, make: impl FnOnce() -> Option<V>) -> Option<V> {
        if let Some(v) = self.current.get(&key) {
            return Some(v.clone());
        }
        let v = match self.old.remove(&key) {
            Some(v) => v,
            None => make()?,
        };
        if self.current.len() >= self.limit {
            self.old = std::mem::take(&mut self.current);
        }
        self.current.insert(key, v.clone());
        Some(v)
    }

    pub fn len(&self) -> usize {
        self.current.len() + self.old.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::model::{Confirm, Notice, Task};
    use crate::app::settings::Settings;
    use crate::keys::EXTRA_INFO;

    #[test]
    fn the_agents_own_clicks_and_keys_are_told_apart() {
        let tag = EXTRA_INFO as isize;
        // WM_LBUTTONDOWN, WM_LBUTTONUP, WM_KEYDOWN, WM_CHAR, WM_NCLBUTTONDOWN, WM_MOUSEWHEEL
        for msg in [0x0201, 0x0202, 0x0100, 0x0102, 0x00A1, 0x020A] {
            assert!(agent_input(msg, tag), "{msg:#x} from Drive");
            assert!(!agent_input(msg, 0), "{msg:#x} from the user");
            // Touch and pen mark their mouse messages with a signature of their own.
            assert!(!agent_input(msg, 0xFF51_5700u32 as i32 as isize));
        }
        // Not input: the update wake-up, a timer, paint.
        for msg in [0x8001, 0x0113, 0x000F] {
            assert!(!agent_input(msg, tag));
        }
    }

    #[test]
    fn one_click_on_the_tray_icon_toggles_once() {
        const WM_LBUTTONUP: u32 = 0x0202;
        const WM_CONTEXTMENU: u32 = 0x007B;
        // What one left click sends with NOTIFYICON_VERSION_4.
        let toggles = [WM_LBUTTONUP, NIN_SELECT].iter().filter(|e| tray_toggles(**e)).count();
        assert_eq!(toggles, 1);
        assert!(tray_toggles(NIN_KEYSELECT), "Enter or Space on the icon");
        assert!(!tray_toggles(WM_CONTEXTMENU));
    }

    #[test]
    fn altgr_letters_are_characters_not_shortcuts() {
        assert_eq!(shortcut(0x41, true, false), Some(Shortcut::SelectAll));
        assert_eq!(shortcut(0x56, true, false), Some(Shortcut::Paste));
        // AltGr is Ctrl and Alt: AltGr+A, C, X, V type ą, ć, ź and the like.
        for vk in [0x41, 0x43, 0x58, 0x56] {
            assert_eq!(shortcut(vk, true, true), None, "{vk:#x}");
            assert_eq!(shortcut(vk, false, false), None);
        }
        assert_eq!(shortcut(0x42, true, false), None);
    }

    #[test]
    fn the_orb_follows_the_voice_alike_at_any_frame_rate() {
        // One 60th of a second: the factors the look was tuned with.
        assert!((smooth(0.0, 1.0, 1.0 / 60.0) - 0.6).abs() < 1e-5);
        assert!((smooth(1.0, 0.0, 1.0 / 60.0) - 0.8).abs() < 1e-5);
        // Two steps at 60 Hz land where one step at 30 Hz does.
        for (a, b) in [(0.0, 1.0), (0.9, 0.1)] {
            let twice = smooth(smooth(a, b, 1.0 / 60.0), b, 1.0 / 60.0);
            assert!((twice - smooth(a, b, 1.0 / 30.0)).abs() < 1e-5, "{a} -> {b}");
        }
        assert_eq!(smooth(0.3, 1.0, 0.0), 0.3, "no time, no change");
        assert!((smooth(0.3, 1.0, 5.0) - 1.0).abs() < 1e-5, "after a pause it is there");
    }

    #[test]
    fn a_countdown_wakes_the_window_each_second_and_a_notice_when_it_goes() {
        let mut m = Model::new(Settings::default());
        assert_eq!(next_change(&m), None, "nothing to wait for");
        m.now = 10.0;
        m.confirms.push(Confirm {
            id: "c1".into(),
            summary: "press return".into(),
            deadline: 39.75,
        });
        // 29.75 s left shows "30 s" until 29 s are left.
        assert_eq!(next_change(&m), Some(10.75));
        m.now = 10.75;
        assert_eq!(next_change(&m), Some(11.75));
        m.now = 39.25;
        assert_eq!(next_change(&m), Some(39.75), "the last second ends at the deadline");
        m.notice = Some(Notice {
            text: "Stopped".into(),
            error: false,
            until: 39.5,
        });
        assert_eq!(next_change(&m), Some(39.5));
    }

    #[test]
    fn only_motion_keeps_the_window_drawing() {
        let mut m = Model::new(Settings::default());
        assert!(!m.animating(), "connecting: nothing moves");
        m.apply(crate::app::model::Update::Connected { brain: "b".into() });
        m.note("No speech heard", true);
        m.confirms.push(Confirm {
            id: "c1".into(),
            summary: "press return".into(),
            deadline: 30.0,
        });
        assert!(!m.animating(), "a notice and a countdown only wake it when they change");
        m.live = Live::On;
        assert!(m.animating(), "the orb");
        m.live = Live::Off;
        m.task = Some(Task {
            id: "1".into(),
            title: "t".into(),
            started: 0.0,
        });
        assert!(m.animating(), "the task's arc");
    }

    #[test]
    fn the_pill_shows_a_waiting_question_too() {
        let mut m = Model::new(Settings::default());
        assert!(!pill_shows(&m, false, false));
        m.confirms.push(Confirm {
            id: "c1".into(),
            summary: "press return".into(),
            deadline: 30.0,
        });
        assert!(pill_shows(&m, false, false));
        assert!(!pill_shows(&m, true, true), "not with the window in front");
        m.confirms.clear();
        m.task = Some(Task {
            id: "1".into(),
            title: "t".into(),
            started: 0.0,
        });
        assert!(pill_shows(&m, false, false));
    }

    #[test]
    fn a_question_under_other_apps_still_shows() {
        // Background: a task typed, then the user went on in another app,
        // so the window is open but covered.
        let mut m = Model::new(Settings::default());
        m.task = Some(Task {
            id: "1".into(),
            title: "t".into(),
            started: 0.0,
        });
        assert!(!pill_shows(&m, true, false), "a task alone keeps to the old rule");
        m.confirms.push(Confirm {
            id: "c1".into(),
            summary: "press return".into(),
            deadline: 30.0,
        });
        assert!(pill_shows(&m, true, false), "the question is on the pill");
        assert!(!pill_shows(&m, true, true), "and goes when the window is in front");
        m.confirms.clear();
        m.live = Live::On;
        assert!(!pill_shows(&m, true, false), "Live alone keeps to the old rule");
    }

    #[test]
    fn the_tray_brings_a_covered_window_forward() {
        assert!(tray_hides(true, true, None), "in front: hide");
        assert!(tray_hides(true, false, Some(0.1)), "in front until the click took it");
        assert!(!tray_hides(true, false, Some(30.0)), "open under other apps: forward");
        assert!(!tray_hides(true, false, None));
        assert!(!tray_hides(false, false, Some(0.1)), "hidden: show");
    }

    fn win(hwnd: isize, pid: u32, class: &str) -> RawWindow {
        RawWindow {
            hwnd,
            pid,
            visible: true,
            bounds: [0, 0, 800, 600],
            class: class.into(),
            ..Default::default()
        }
    }

    #[test]
    fn drive_gives_way_to_the_app_in_use_not_the_taskbar() {
        let own = 7;
        // After a click on the tray icon: the taskbar in front, then ours.
        let mut windows = vec![
            win(1, 50, "Shell_TrayWnd"),
            win(2, own, "FreefallLivePill"),
            win(3, own, "FreefallWindowsApp"),
            win(4, 60, "Chrome_WidgetWin_1"),
            win(5, 70, "Notepad"),
            win(6, 50, "Progman"),
        ];
        windows[1].tool = true;
        assert_eq!(app_in_use(&windows, own), Some((4, 60)));
        // A minimized or cloaked window is not what the user works in.
        windows[3].iconic = true;
        assert_eq!(app_in_use(&windows, own), Some((5, 70)));
        windows[4].cloaked = true;
        assert_eq!(app_in_use(&windows, own), None, "only the desktop is left");
        // A Store app's frame counts as the app inside it.
        let mut frame = win(8, 90, crate::winlist::FRAME_HOST_CLASS);
        frame.frame_host = true;
        frame.hosted = vec![(crate::winlist::CORE_WINDOW_CLASS.into(), 91, 9)];
        assert_eq!(app_in_use(&[frame], own), Some((8, 91)));
    }

    #[test]
    fn an_approval_waits_for_the_app_and_a_still_hand_at_most_a_second() {
        let at = (500, 300);
        let mut r = Release::new("c1".into(), 10.0, Some(60), at);
        assert!(!r.due(10.2, 7, at), "Freefall or the taskbar still in front");
        assert!(r.clone().due(10.2, 60, at), "the app is in front, the hand still");
        // The hand that clicked Allow is still moving: three moves while the
        // action runs would take over and cancel it.
        assert!(!r.due(10.05, 60, at), "not still for long enough yet");
        assert!(!r.due(10.1, 60, (510, 305)));
        assert!(!r.due(10.2, 60, (520, 310)));
        assert!(!r.due(10.3, 60, (520, 310)), "still for 0.1 s only");
        assert!(r.clone().due(10.36, 60, (520, 310)), "still for 0.16 s");
        // Never longer than this, in front or not, still or not.
        assert!(r.due(10.0 + Release::WAIT, 7, (600, 400)));
        let mut nothing = Release::new("c2".into(), 10.0, None, at);
        assert!(!nothing.due(10.1, 7, at));
        assert!(nothing.due(10.2, 7, at), "no app to wait for, the hand still");
    }

    #[test]
    fn one_device_list_at_a_time_and_no_menu_out_of_place() {
        let mut l = Listing::default();
        let a = l.start(true, 3, 0.0).unwrap();
        assert_eq!(l.start(true, 3, 0.5), None, "a second click starts no second list");
        assert_eq!(l.start(false, 3, 1.0), None);
        assert!(l.running());
        assert_eq!(l.arrived(a, 3, true), Some(true));
        assert!(!l.running());
        // The window hid while the list was coming.
        let b = l.start(false, 3, 2.0).unwrap();
        assert_eq!(l.arrived(b, 3, false), None);
        // Another menu opened (or the window hid and came back).
        let c = l.start(true, 3, 3.0).unwrap();
        assert_eq!(l.arrived(c, 4, true), None);
        assert_eq!(l.arrived(c, 4, true), None, "nothing was asked");
    }

    #[test]
    fn a_hung_device_list_does_not_kill_the_pickers() {
        let mut l = Listing::default();
        let hung = l.start(true, 1, 10.0).unwrap();
        assert_eq!(l.start(true, 1, 14.0), None, "still recent");
        // The audio service never answered: a click takes over.
        let new = l.start(false, 1, 10.0 + Listing::STALE).unwrap();
        assert_ne!(hung, new);
        // The abandoned list turns up after all: no menu, the new one stays.
        assert_eq!(l.arrived(hung, 1, true), None);
        assert!(l.running());
        l.cancel(hung);
        assert!(l.running(), "nor does it end the new one");
        assert_eq!(l.arrived(new, 1, true), Some(false), "the speaker menu");
    }

    #[test]
    fn the_cache_keeps_what_is_used_and_lets_the_rest_go() {
        let mut c: Cache<u32, u32> = Cache::new(3);
        let mut made = 0;
        let mut get = |c: &mut Cache<u32, u32>, k: u32| {
            c.get_or(k, || {
                made += 1;
                Some(k * 10)
            })
        };
        assert_eq!(get(&mut c, 1), Some(10));
        assert_eq!(get(&mut c, 1), Some(10));
        for k in 2..=9 {
            get(&mut c, k);
            get(&mut c, 1); // used every "frame"
        }
        assert!(c.len() <= 6, "bounded: {}", c.len());
        assert_eq!(made, 9, "1 was made once and kept");
        assert_eq!(c.get_or(2, || None), None, "2 went, and None is not kept");
        assert_eq!(c.get_or(1, || None), Some(10));
    }
}
