//! Drive-mode input through XTest, and the user-input watch through XInput2.
//!
//! XTest posts system input: it moves the user's pointer and goes to the
//! focused window, so Freefall uses it only in drive mode. Every XTest event
//! comes from the server's "XTEST" slave devices, which is how [`X11Watch`]
//! tells the agent's input from the user's: XInput2 raw events carry the slave
//! device (`sourceid`) they came from.

use crate::Watch;
use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use freefall_client_core::safety::{EVENT_TAG, UserEvent, UserEventKind};
use std::collections::{BTreeSet, HashMap};
use std::time::{Duration, Instant};
use x11rb::connection::Connection;
use x11rb::protocol::Event;
use x11rb::protocol::xinput::{ConnectionExt as _, Device, DeviceType, EventMask, XIEventMask};
use x11rb::protocol::xproto::{self, ConnectionExt as _, Keycode, Keysym, Window};
use x11rb::protocol::xtest::ConnectionExt as _;
use x11rb::rust_connection::RustConnection;

// ---- Key names to keysyms (pure) ----

const NAMED: &[(&str, Keysym)] = &[
    ("return", 0xff0d), ("enter", 0xff0d), ("ret", 0xff0d), ("tab", 0xff09), ("space", 0x20),
    ("spacebar", 0x20),
    // The core's "delete" is Backspace on Windows and Linux; "forwarddelete" is Delete.
    ("delete", 0xff08), ("backspace", 0xff08), ("bksp", 0xff08), ("forwarddelete", 0xffff), ("del", 0xffff),
    ("escape", 0xff1b), ("esc", 0xff1b), ("home", 0xff50), ("end", 0xff57), ("pageup", 0xff55),
    ("pgup", 0xff55), ("pagedown", 0xff56), ("pgdn", 0xff56), ("left", 0xff51), ("up", 0xff52),
    ("right", 0xff53), ("down", 0xff54), ("arrowleft", 0xff51), ("arrowup", 0xff52),
    ("arrowright", 0xff53), ("arrowdown", 0xff54), ("help", 0xff6a), ("insert", 0xff63),
    ("capslock", 0xffe5), ("volumeup", 0x1008ff13), ("volumedown", 0x1008ff11), ("mute", 0x1008ff12),
    ("cmd", 0xffeb), ("command", 0xffeb), ("win", 0xffeb), ("super", 0xffeb), ("meta", 0xffeb),
    ("rightcmd", 0xffec), ("rightwin", 0xffec), ("shift", 0xffe1), ("rightshift", 0xffe2),
    ("control", 0xffe3), ("ctrl", 0xffe3), ("ctl", 0xffe3), ("rightcontrol", 0xffe4),
    ("rightctrl", 0xffe4), ("option", 0xffe9), ("alt", 0xffe9), ("opt", 0xffe9),
    ("rightoption", 0xffea), ("rightalt", 0xffea),
    ("minus", 0x2d), ("equal", 0x3d), ("equals", 0x3d), ("comma", 0x2c), ("period", 0x2e),
    ("slash", 0x2f), ("backslash", 0x5c), ("semicolon", 0x3b), ("quote", 0x27), ("backtick", 0x60),
    ("grave", 0x60), ("plus", 0x2b),
];

/// Shift, Control, Alt, Meta, Super, Hyper, AltGr: input must not start while
/// the user holds one, or plain input would become a shortcut.
const MODIFIER_KEYSYMS: [Keysym; 14] = [
    0xffe1, 0xffe2, 0xffe3, 0xffe4, 0xffe7, 0xffe8, 0xffe9, 0xffea, 0xffeb, 0xffec, 0xffed, 0xffee, 0xfe03, 0xff7e,
];
const SHIFT_L: Keysym = 0xffe1;
const ESCAPE: Keysym = 0xff1b;

/// The keysym of one typed character: Latin-1 keysyms equal the code point,
/// everything else is 0x01000000 + code point.
pub fn char_keysym(c: char) -> Result<Keysym, String> {
    let cp = c as u32;
    match c {
        '\n' | '\r' => Ok(0xff0d),
        '\t' => Ok(0xff09),
        _ if c.is_control() => Err(format!("cannot type control character U+{cp:04X}")),
        _ if (0x20..=0x7e).contains(&cp) || (0xa0..=0xff).contains(&cp) => Ok(cp),
        _ => Ok(0x0100_0000 + cp),
    }
}

/// The keysym of a key name as the core sends it (`return`, `cmd`, `a`, `f5`).
pub fn key_keysym(name: &str) -> Result<Keysym, String> {
    let k = name.trim().to_lowercase();
    if let Some((_, ks)) = NAMED.iter().find(|(n, _)| *n == k) {
        return Ok(*ks);
    }
    if let Some(n) = k.strip_prefix('f').and_then(|n| n.parse::<u32>().ok())
        && (1..=24).contains(&n)
    {
        return Ok(0xffbe + n - 1);
    }
    let mut chars = k.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) if !c.is_control() && c != ' ' => char_keysym(c),
        _ => Err(format!("unsupported X11 key: {name}")),
    }
}

/// X buttons for a scroll: 4 up, 5 down, 6 left, 7 right, each clicked
/// `count` times. Positive `dy` scrolls up and positive `dx` scrolls left, as
/// the core's (Quartz line-unit) events mean.
pub const MAX_SCROLL_CLICKS: i64 = 100;

pub fn scroll_clicks(dx: i64, dy: i64) -> Result<Vec<(u8, u32)>, String> {
    let reach = dx.checked_abs().zip(dy.checked_abs()).map(|(a, b)| a.max(b));
    if !matches!(reach, Some(r) if r <= MAX_SCROLL_CLICKS) {
        return Err("scroll distance too large".into());
    }
    let mut out = Vec::new();
    if dy != 0 {
        out.push((if dy > 0 { 4 } else { 5 }, dy.unsigned_abs() as u32));
    }
    if dx != 0 {
        out.push((if dx > 0 { 6 } else { 7 }, dx.unsigned_abs() as u32));
    }
    Ok(out)
}

fn button(b: Button) -> u8 {
    match b {
        Button::Left => 1,
        Button::Middle => 2,
        Button::Right => 3,
    }
}

// ---- The core keyboard map (pure) ----

/// The server's core keyboard map (GetKeyboardMapping).
#[derive(Debug, Clone, PartialEq)]
pub struct Keymap {
    pub min: Keycode,
    pub per: usize,
    pub syms: Vec<Keysym>,
}

impl Keymap {
    fn count(&self) -> usize {
        self.syms.len() / self.per.max(1)
    }

    pub fn row(&self, kc: Keycode) -> &[Keysym] {
        let i = (kc - self.min) as usize * self.per;
        &self.syms[i..i + self.per]
    }

    fn keycodes(&self) -> impl DoubleEndedIterator<Item = Keycode> + '_ {
        (0..self.count()).map(move |i| self.min + i as u8)
    }

    /// The keycode for `ks` and its shift level (0 plain, 1 Shift), plain
    /// first. Only the first group is used.
    pub fn find(&self, ks: Keysym) -> Option<(Keycode, usize)> {
        (0..self.per.min(2)).find_map(|col| self.keycodes().find(|&kc| self.row(kc)[col] == ks).map(|kc| (kc, col)))
    }

    /// Keycodes with no keysym at all: free to remap for typing.
    pub fn spares(&self) -> Vec<Keycode> {
        self.keycodes().rev().filter(|&kc| self.row(kc).iter().all(|&s| s == 0)).collect()
    }

    pub fn modifiers(&self) -> Vec<Keycode> {
        self.keycodes()
            .filter(|&kc| self.row(kc).iter().take(2).any(|s| MODIFIER_KEYSYMS.contains(s)))
            .collect()
    }
}

/// Keycodes down in a QueryKeymap bit vector.
pub fn pressed(keys: &[u8; 32]) -> impl Iterator<Item = Keycode> + '_ {
    (0..=255u8).filter(move |&kc| keys[kc as usize / 8] & (1 << (kc % 8)) != 0)
}

/// One XTest step.
#[derive(Debug, Clone, PartialEq)]
pub enum Act {
    Motion(i16, i16),
    Button(u8, bool),
    Key(Keycode, bool),
    /// Point a spare keycode at keysyms (a whole row of the core map).
    Map(Keycode, Vec<Keysym>),
    Sleep(u64),
}

/// Wait before a spare keycode is pointed at another keysym, and before the
/// spares are restored, so clients look the key up with the right map.
pub const REMAP_SETTLE_MS: u64 = 40;
pub const RESTORE_SETTLE_MS: u64 = 100;

/// Planned events to XTest steps, checked in full before anything is posted.
/// Returns the steps and the steps that restore every remapped keycode.
pub fn compile(events: &[PlannedEvent], map: &Keymap, root: [u32; 2]) -> Result<(Vec<Act>, Vec<Act>), String> {
    let mut acts = Vec::new();
    let spares = map.spares();
    let mut used: Vec<Keycode> = Vec::new();
    let mut assigned: HashMap<Keysym, Keycode> = HashMap::new();
    let mut next = 0usize;
    let shift = map.find(SHIFT_L).filter(|(_, col)| *col == 0).map(|(kc, _)| kc);
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => {
                let (px, py) = (x.floor(), y.floor());
                if !(0.0..root[0] as f64).contains(&px) || !(0.0..root[1] as f64).contains(&py) {
                    return Err("pointer outside the X11 screen".into());
                }
                acts.push(Act::Motion(px as i16, py as i16));
            }
            PlannedEvent::MouseDown { button: b } => acts.push(Act::Button(button(*b), true)),
            PlannedEvent::MouseUp { button: b } => acts.push(Act::Button(button(*b), false)),
            PlannedEvent::Scroll { dx, dy } => {
                for (b, n) in scroll_clicks(*dx, *dy)? {
                    for _ in 0..n {
                        acts.extend([Act::Button(b, true), Act::Button(b, false)]);
                    }
                }
            }
            PlannedEvent::KeyDown { key } | PlannedEvent::KeyUp { key } => {
                let down = matches!(e, PlannedEvent::KeyDown { .. });
                match map.find(key_keysym(key)?) {
                    Some((kc, 0)) => acts.push(Act::Key(kc, down)),
                    Some(_) => return Err(format!("key {key:?} needs Shift on this keyboard layout")),
                    None => return Err(format!("key {key:?} is not on this keyboard layout")),
                }
            }
            PlannedEvent::Unicode { text } => {
                for c in text.chars() {
                    let ks = char_keysym(c)?;
                    match (map.find(ks), shift) {
                        (Some((kc, 0)), _) => acts.extend([Act::Key(kc, true), Act::Key(kc, false)]),
                        (Some((kc, _)), Some(sh)) => acts.extend([
                            Act::Key(sh, true),
                            Act::Key(kc, true),
                            Act::Key(kc, false),
                            Act::Key(sh, false),
                        ]),
                        _ => {
                            let kc = match assigned.get(&ks) {
                                Some(kc) => *kc,
                                None => {
                                    if spares.is_empty() {
                                        return Err("no spare keycode to type this character".into());
                                    }
                                    let kc = spares[next % spares.len()];
                                    if next >= spares.len() {
                                        // Reusing a slot: let clients read the last key first.
                                        assigned.retain(|_, v| *v != kc);
                                        acts.push(Act::Sleep(REMAP_SETTLE_MS));
                                    }
                                    next += 1;
                                    let mut row = vec![0; map.per];
                                    row[0] = ks;
                                    if map.per > 1 {
                                        row[1] = ks;
                                    }
                                    acts.push(Act::Map(kc, row));
                                    assigned.insert(ks, kc);
                                    if !used.contains(&kc) {
                                        used.push(kc);
                                    }
                                    kc
                                }
                            };
                            acts.extend([Act::Key(kc, true), Act::Key(kc, false)]);
                        }
                    }
                }
            }
            PlannedEvent::Sleep { ms } => acts.push(Act::Sleep(*ms)),
        }
    }
    let mut restore = Vec::new();
    if !used.is_empty() {
        restore.push(Act::Sleep(RESTORE_SETTLE_MS));
        restore.extend(used.iter().map(|&kc| Act::Map(kc, map.row(kc).to_vec())));
    }
    Ok((acts, restore))
}

// ---- XTest ----

fn err<E: std::fmt::Display>(what: &'static str) -> impl FnOnce(E) -> String {
    move |e| format!("{what}: {e}")
}

fn keymap(conn: &impl Connection) -> Result<Keymap, String> {
    let setup = conn.setup();
    let (min, max) = (setup.min_keycode, setup.max_keycode);
    let reply = conn
        .get_keyboard_mapping(min, max - min + 1)
        .map_err(err("GetKeyboardMapping"))?
        .reply()
        .map_err(err("GetKeyboardMapping"))?;
    Ok(Keymap { min, per: reply.keysyms_per_keycode.into(), syms: reply.keysyms })
}

/// Drive-mode input: XTest fake input on the X server.
pub struct XTestInput {
    conn: RustConnection,
    root: Window,
    /// Keycodes the agent pressed and has not released (`hold`).
    held: BTreeSet<Keycode>,
}

pub fn connect() -> Result<XTestInput, String> {
    XTestInput::connect(None)
}

impl XTestInput {
    pub fn connect(display: Option<&str>) -> Result<Self, String> {
        let (conn, screen) = x11rb::connect(display).map_err(err("X11 connect"))?;
        conn.xtest_get_version(2, 2).map_err(err("XTest"))?.reply().map_err(err("XTest"))?;
        let root = conn.setup().roots[screen].root;
        Ok(XTestInput { conn, root, held: BTreeSet::new() })
    }

    fn sync(&self) -> Result<(), String> {
        self.conn.get_input_focus().map_err(err("X11"))?.reply().map_err(err("X11"))?;
        Ok(())
    }

    fn run(&mut self, acts: &[Act], per: usize) -> Result<(), String> {
        use xproto::{BUTTON_PRESS_EVENT, BUTTON_RELEASE_EVENT, KEY_PRESS_EVENT, KEY_RELEASE_EVENT, MOTION_NOTIFY_EVENT};
        let fake = |t: u8, detail: u8, x: i16, y: i16| {
            self.conn.xtest_fake_input(t, detail, x11rb::CURRENT_TIME, self.root, x, y, 0).map(|c| c.ignore_error()).map_err(err("XTest"))
        };
        for a in acts {
            match a {
                Act::Motion(x, y) => fake(MOTION_NOTIFY_EVENT, 0, *x, *y)?,
                Act::Button(b, down) => fake(if *down { BUTTON_PRESS_EVENT } else { BUTTON_RELEASE_EVENT }, *b, 0, 0)?,
                Act::Key(kc, down) => {
                    fake(if *down { KEY_PRESS_EVENT } else { KEY_RELEASE_EVENT }, *kc, 0, 0)?;
                    if *down {
                        self.held.insert(*kc);
                    } else {
                        self.held.remove(kc);
                    }
                }
                Act::Map(kc, row) => {
                    self.conn
                        .change_keyboard_mapping(1, *kc, per as u8, row)
                        .map_err(err("ChangeKeyboardMapping"))?
                        .check()
                        .map_err(err("ChangeKeyboardMapping"))?;
                }
                Act::Sleep(ms) => {
                    self.sync()?;
                    std::thread::sleep(Duration::from_millis(*ms));
                }
            }
        }
        self.sync()
    }
}

impl Input for XTestInput {
    fn name(&self) -> &'static str {
        "xtest"
    }

    fn post(&mut self, events: &[PlannedEvent], mode: Mode, _target: Option<TargetBinding>) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return Err(format!("xtest posts drive-mode input only, not {}", mode.as_str()));
        }
        if events.is_empty() {
            return Ok("xtest");
        }
        let map = keymap(&self.conn)?;
        let keys = self.conn.query_keymap().map_err(err("QueryKeymap"))?.reply().map_err(err("QueryKeymap"))?.keys;
        let modifiers = map.modifiers();
        if pressed(&keys).any(|kc| modifiers.contains(&kc) && !self.held.contains(&kc)) {
            return Err("a modifier key is held down; release it and retry".into());
        }
        let geo = self.conn.get_geometry(self.root).map_err(err("X11"))?.reply().map_err(err("X11"))?;
        let (acts, restore) = compile(events, &map, [geo.width.into(), geo.height.into()])?;
        let result = self.run(&acts, map.per);
        // Spare keycodes go back to empty even when posting failed.
        let restored = self.run(&restore, map.per);
        result.and(restored).map(|_| "xtest")
    }
}

// ---- XInput2 watch ----

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Raw {
    KeyPress,
    KeyRelease,
    ButtonPress,
    ButtonRelease,
    Motion,
}

/// One XInput2 raw event as the arbiter sees it. `xtest` holds the XTEST
/// slave devices: their events are the agent's own. Scroll buttons 4 to 7
/// report a scroll on press and nothing on release.
pub fn user_event(raw: Raw, detail: u32, sourceid: u16, xtest: &[u16], escape: Option<u32>, t: f64) -> Option<UserEvent> {
    let scroll = (4..=7).contains(&detail);
    let kind = match raw {
        Raw::KeyPress => UserEventKind::KeyDown { escape: escape == Some(detail) },
        Raw::KeyRelease => UserEventKind::KeyUp,
        Raw::ButtonPress if scroll => UserEventKind::Scroll,
        Raw::ButtonPress => UserEventKind::MouseDown,
        Raw::ButtonRelease if scroll => return None,
        Raw::ButtonRelease => UserEventKind::MouseUp,
        Raw::Motion => UserEventKind::MouseMove,
    };
    let tag = if xtest.contains(&sourceid) { EVENT_TAG } else { 0 };
    Some(UserEvent { kind, tag, t })
}

/// XTEST slave devices from an XIQueryDevice list of (id, type, name).
pub fn xtest_devices(devices: &[(u16, DeviceType, &[u8])]) -> Vec<u16> {
    let slave = [DeviceType::SLAVE_KEYBOARD, DeviceType::SLAVE_POINTER, DeviceType::FLOATING_SLAVE];
    devices
        .iter()
        .filter(|(_, ty, name)| slave.contains(ty) && name.windows(5).any(|w| w == b"XTEST"))
        .map(|(id, _, _)| *id)
        .collect()
}

/// Server timestamps (milliseconds) to monotonic seconds, so events read in
/// one batch keep their real spacing.
#[derive(Debug, Clone, Default)]
pub struct Clock {
    anchor: Option<(u32, f64)>,
}

impl Clock {
    pub fn at(&mut self, server_ms: u32, now: f64) -> f64 {
        if server_ms == 0 {
            return now;
        }
        let (ms, secs) = *self.anchor.get_or_insert((server_ms, now));
        let t = secs + f64::from(server_ms.wrapping_sub(ms) as i32) / 1000.0;
        if t > now + 0.05 || now - t > 60.0 {
            // The anchor drifted or the server clock jumped: start again.
            self.anchor = Some((server_ms, now));
            return now;
        }
        t
    }
}

/// User input from the X server: XInput2 raw events on every master device.
pub struct X11Watch {
    conn: RustConnection,
    xtest: Vec<u16>,
    escape: Option<u32>,
    clock: Clock,
    start: Instant,
}

impl X11Watch {
    pub fn connect(display: Option<&str>) -> Result<Self, String> {
        let (conn, screen) = x11rb::connect(display).map_err(err("X11 connect"))?;
        let root = conn.setup().roots[screen].root;
        let v = conn.xinput_xi_query_version(2, 2).map_err(err("XInput2"))?.reply().map_err(err("XInput2"))?;
        if (v.major_version, v.minor_version) < (2, 0) {
            return Err("XInput 2 is not available".into());
        }
        let raw = XIEventMask::RAW_KEY_PRESS
            | XIEventMask::RAW_KEY_RELEASE
            | XIEventMask::RAW_BUTTON_PRESS
            | XIEventMask::RAW_BUTTON_RELEASE
            | XIEventMask::RAW_MOTION;
        let masks = [
            EventMask { deviceid: Device::ALL_MASTER.into(), mask: vec![raw] },
            // New devices (a new master brings its own XTEST slaves).
            EventMask { deviceid: Device::ALL.into(), mask: vec![XIEventMask::HIERARCHY] },
        ];
        conn.xinput_xi_select_events(root, &masks)
            .map_err(err("XISelectEvents"))?
            .check()
            .map_err(err("XISelectEvents"))?;
        let mut watch = X11Watch { conn, xtest: Vec::new(), escape: None, clock: Clock::default(), start: Instant::now() };
        watch.refresh_devices()?;
        watch.refresh_keymap()?;
        Ok(watch)
    }

    fn refresh_devices(&mut self) -> Result<(), String> {
        let reply = self
            .conn
            .xinput_xi_query_device(Device::ALL)
            .map_err(err("XIQueryDevice"))?
            .reply()
            .map_err(err("XIQueryDevice"))?;
        let list: Vec<_> = reply.infos.iter().map(|d| (d.deviceid, d.type_, d.name.as_slice())).collect();
        self.xtest = xtest_devices(&list);
        Ok(())
    }

    fn refresh_keymap(&mut self) -> Result<(), String> {
        self.escape = keymap(&self.conn)?.find(ESCAPE).map(|(kc, _)| kc.into());
        Ok(())
    }

    fn raw(&mut self, raw: Raw, detail: u32, sourceid: u16, time: u32) -> Option<UserEvent> {
        let t = self.clock.at(time, self.start.elapsed().as_secs_f64());
        user_event(raw, detail, sourceid, &self.xtest, self.escape, t)
    }
}

impl Watch for X11Watch {
    fn poll(&mut self) -> Vec<UserEvent> {
        let mut out = Vec::new();
        while let Ok(Some(event)) = self.conn.poll_for_event() {
            let e = match event {
                Event::XinputRawKeyPress(e) => self.raw(Raw::KeyPress, e.detail, e.sourceid, e.time),
                Event::XinputRawKeyRelease(e) => self.raw(Raw::KeyRelease, e.detail, e.sourceid, e.time),
                Event::XinputRawButtonPress(e) => self.raw(Raw::ButtonPress, e.detail, e.sourceid, e.time),
                Event::XinputRawButtonRelease(e) => self.raw(Raw::ButtonRelease, e.detail, e.sourceid, e.time),
                Event::XinputRawMotion(e) => self.raw(Raw::Motion, e.detail, e.sourceid, e.time),
                Event::XinputHierarchy(_) => {
                    let _ = self.refresh_devices();
                    None
                }
                Event::MappingNotify(_) => {
                    let _ = self.refresh_keymap();
                    None
                }
                _ => None,
            };
            out.extend(e);
        }
        out
    }
}

/// The X server's XInput extension name, for tests that post device events.
#[cfg(test)]
const XINPUT: &str = x11rb::protocol::xinput::X11_EXTENSION_NAME;

#[cfg(test)]
mod tests {
    use super::*;
    use PlannedEvent as P;

    /// A US-like map: keycode 10 a/A, 11 1/!, 12 Return, 13 Shift_L,
    /// 14 Escape, 15 Super_L, 16 and 17 empty. Two keysyms per keycode.
    fn map() -> Keymap {
        Keymap {
            min: 10,
            per: 2,
            syms: vec![0x61, 0x41, 0x31, 0x21, 0xff0d, 0, 0xffe1, 0, 0xff1b, 0, 0xffeb, 0, 0, 0, 0, 0],
        }
    }

    #[test]
    fn key_names_to_keysyms() {
        assert_eq!(key_keysym("return"), Ok(0xff0d));
        assert_eq!(key_keysym("Enter"), Ok(0xff0d));
        assert_eq!(key_keysym("cmd"), Ok(0xffeb)); // Super
        assert_eq!(key_keysym("ctrl"), Ok(0xffe3));
        assert_eq!(key_keysym("shift"), Ok(0xffe1));
        assert_eq!(key_keysym("alt"), Ok(0xffe9));
        assert_eq!(key_keysym("delete"), Ok(0xff08));
        assert_eq!(key_keysym("forwarddelete"), Ok(0xffff));
        assert_eq!(key_keysym("left"), Ok(0xff51));
        assert_eq!(key_keysym("down"), Ok(0xff54));
        assert_eq!(key_keysym("f5"), Ok(0xffc2));
        assert_eq!(key_keysym("F12"), Ok(0xffc9));
        assert_eq!(key_keysym("a"), Ok(0x61));
        assert_eq!(key_keysym("A"), Ok(0x61));
        assert_eq!(key_keysym("7"), Ok(0x37));
        assert_eq!(key_keysym(";"), Ok(0x3b));
        assert_eq!(key_keysym("minus"), Ok(0x2d));
        assert_eq!(key_keysym("é"), Ok(0xe9));
        assert_eq!(key_keysym("€"), Ok(0x0100_20ac));
        assert!(key_keysym("f25").is_err());
        assert!(key_keysym("hyper").is_err());
        assert!(key_keysym("").is_err());
        assert_eq!(char_keysym('\n'), Ok(0xff0d));
        assert!(char_keysym('\u{7}').is_err());
    }

    #[test]
    fn scroll_to_wheel_buttons() {
        assert_eq!(scroll_clicks(0, 3), Ok(vec![(4, 3)]));
        assert_eq!(scroll_clicks(0, -2), Ok(vec![(5, 2)]));
        assert_eq!(scroll_clicks(1, 0), Ok(vec![(6, 1)]));
        assert_eq!(scroll_clicks(-4, 1), Ok(vec![(4, 1), (7, 4)]));
        assert_eq!(scroll_clicks(0, 0), Ok(vec![]));
        for (dx, dy) in [(0, 101), (i64::MIN, 0), (0, i64::MIN), (i64::MAX, 1)] {
            assert!(scroll_clicks(dx, dy).is_err(), "{dx} {dy}");
        }
    }

    #[test]
    fn keymap_lookup_spares_and_modifiers() {
        let m = map();
        assert_eq!(m.find(0x61), Some((10, 0)));
        assert_eq!(m.find(0x21), Some((11, 1)));
        assert_eq!(m.find(0xe9), None);
        assert_eq!(m.spares(), vec![17, 16]);
        assert_eq!(m.modifiers(), vec![13, 15]);
        let mut keys = [0u8; 32];
        keys[1] = 1 << 5; // keycode 13
        assert_eq!(pressed(&keys).collect::<Vec<_>>(), vec![13]);
    }

    #[test]
    fn compiles_clicks_keys_scroll_and_text() {
        use Act::*;
        use freefall_client_core::lines::Button as B;
        let m = map();
        let root = [1024, 768];
        let (acts, restore) = compile(
            &[
                P::MouseMove { x: 100.7, y: 20.2 },
                P::MouseDown { button: B::Left },
                P::MouseUp { button: B::Left },
                P::Scroll { dx: 0, dy: -2 },
                P::KeyDown { key: "cmd".into() },
                P::KeyDown { key: "a".into() },
                P::KeyUp { key: "a".into() },
                P::KeyUp { key: "cmd".into() },
                P::Sleep { ms: 5 },
            ],
            &m,
            root,
        )
        .unwrap();
        assert_eq!(
            acts,
            vec![
                Motion(100, 20),
                Button(1, true),
                Button(1, false),
                Button(5, true),
                Button(5, false),
                Button(5, true),
                Button(5, false),
                Key(15, true),
                Key(10, true),
                Key(10, false),
                Key(15, false),
                Sleep(5),
            ]
        );
        assert!(restore.is_empty());

        // 'a' plain, '!' with Shift, 'é' and '€' and 'é' again on spare keycodes.
        let (acts, restore) = compile(&[P::Unicode { text: "a!é€é\n".into() }], &m, root).unwrap();
        assert_eq!(
            acts,
            vec![
                Key(10, true),
                Key(10, false),
                Key(13, true),
                Key(11, true),
                Key(11, false),
                Key(13, false),
                Map(17, vec![0xe9, 0xe9]),
                Key(17, true),
                Key(17, false),
                Map(16, vec![0x0100_20ac, 0x0100_20ac]),
                Key(16, true),
                Key(16, false),
                Key(17, true),
                Key(17, false),
                Key(12, true),
                Key(12, false),
            ]
        );
        assert_eq!(restore, vec![Sleep(RESTORE_SETTLE_MS), Map(17, vec![0, 0]), Map(16, vec![0, 0])]);

        // More new characters than spares: wait before reusing a slot.
        let (acts, _) = compile(&[P::Unicode { text: "éüñ".into() }], &m, root).unwrap();
        let reuse = acts.iter().position(|a| *a == Sleep(REMAP_SETTLE_MS)).unwrap();
        assert_eq!(acts[reuse + 1], Map(17, vec![0xf1, 0xf1]));

        // Refused before anything is posted.
        assert!(compile(&[P::MouseMove { x: 1024.0, y: 0.0 }], &m, root).is_err());
        assert!(compile(&[P::MouseMove { x: -0.5, y: 0.0 }], &m, root).is_err());
        assert!(compile(&[P::KeyDown { key: "!".into() }], &m, root).is_err(), "needs Shift");
        assert!(compile(&[P::KeyDown { key: "f5".into() }], &m, root).is_err(), "not on the layout");
        assert!(compile(&[P::Scroll { dx: 0, dy: 1000 }], &m, root).is_err());
        let no_spares = Keymap { syms: m.syms[..12].to_vec(), ..m.clone() };
        assert!(compile(&[P::Unicode { text: "é".into() }], &no_spares, root).is_err());
    }

    #[test]
    fn raw_events_to_user_events() {
        let xtest = [6, 7];
        let ev = |raw, detail, src| user_event(raw, detail, src, &xtest, Some(9), 1.5);
        let user = |kind| Some(UserEvent { kind, tag: 0, t: 1.5 });
        assert_eq!(ev(Raw::KeyPress, 9, 11), user(UserEventKind::KeyDown { escape: true }));
        assert_eq!(ev(Raw::KeyPress, 38, 11), user(UserEventKind::KeyDown { escape: false }));
        assert_eq!(ev(Raw::KeyRelease, 9, 11), user(UserEventKind::KeyUp));
        assert_eq!(ev(Raw::ButtonPress, 1, 12), user(UserEventKind::MouseDown));
        assert_eq!(ev(Raw::ButtonRelease, 3, 12), user(UserEventKind::MouseUp));
        assert_eq!(ev(Raw::ButtonPress, 5, 12), user(UserEventKind::Scroll));
        assert_eq!(ev(Raw::ButtonRelease, 5, 12), None);
        assert_eq!(ev(Raw::Motion, 0, 12), user(UserEventKind::MouseMove));
        let agent = ev(Raw::KeyPress, 9, 7).unwrap();
        assert_eq!((agent.tag, agent.kind), (EVENT_TAG, UserEventKind::KeyDown { escape: true }));
        assert_eq!(ev(Raw::Motion, 0, 6).unwrap().tag, EVENT_TAG);

        let devices: [(u16, DeviceType, &[u8]); 5] = [
            (2, DeviceType::MASTER_POINTER, b"Virtual core pointer"),
            (4, DeviceType::SLAVE_POINTER, b"Virtual core XTEST pointer"),
            (5, DeviceType::SLAVE_KEYBOARD, b"Virtual core XTEST keyboard"),
            (8, DeviceType::SLAVE_KEYBOARD, b"AT Translated Set 2 keyboard"),
            (9, DeviceType::MASTER_KEYBOARD, b"XTEST master"),
        ];
        assert_eq!(xtest_devices(&devices), vec![4, 5]);
    }

    #[test]
    fn server_time_keeps_event_spacing() {
        let mut c = Clock::default();
        assert_eq!(c.at(1000, 10.0), 10.0);
        // Read later in one batch: the 300 ms gap between the presses stays.
        assert!((c.at(1300, 10.9) - 10.3).abs() < 1e-9);
        assert_eq!(c.at(1000 + 120_000, 11.0), 11.0, "a server time in the future re-anchors");
        assert_eq!(c.at(0, 12.0), 12.0);
        let mut w = Clock::default();
        w.at(u32::MAX - 100, 5.0);
        assert!((w.at(100, 5.5) - 5.201).abs() < 1e-9, "server time wraps");
    }

    mod xvfb {
        use super::*;
        use std::io::{BufRead, BufReader, Read as _};
        use x11rb::connection::RequestConnection as _;
        use std::process::{Child, Command, Stdio};

        fn xvfb() -> (Child, String) {
            // Never the user's DISPLAY: a private server per test.
            let mut server = Command::new("Xvfb")
                .args(["-displayfd", "1", "-nolisten", "tcp", "-terminate", "-screen", "0", "800x600x24"])
                .stdout(Stdio::piped())
                .spawn()
                .expect("Xvfb");
            let mut line = String::new();
            BufReader::new(server.stdout.take().unwrap()).read_line(&mut line).unwrap();
            (server, format!(":{}", line.trim()))
        }

        fn settle() {
            std::thread::sleep(Duration::from_millis(150));
        }

        #[test]
        #[ignore = "requires Xvfb"]
        fn watch_tags_xtest_and_device_events() {
            let (mut server, display) = xvfb();
            let mut watch = X11Watch::connect(Some(&display)).unwrap();
            assert!(watch.xtest.len() >= 2, "XTEST pointer and keyboard: {:?}", watch.xtest);
            assert!(watch.escape.is_some());

            // xdotool posts through XTest, as the agent does: tagged.
            let ok = Command::new("xdotool").env("DISPLAY", &display).args(["key", "Escape"]).status().unwrap();
            assert!(ok.success());
            settle();
            let events = watch.poll();
            let esc: Vec<_> = events.iter().filter(|e| e.kind == UserEventKind::KeyDown { escape: true }).collect();
            assert_eq!(esc.len(), 1, "{events:?}");
            assert_eq!(esc[0].tag, EVENT_TAG);
            assert!(events.iter().all(|e| e.tag == EVENT_TAG));

            // Our own XTest input: pointer moves, clicks and scrolls, all tagged.
            let mut input = XTestInput::connect(Some(&display)).unwrap();
            input
                .post(
                    &[
                        P::MouseMove { x: 10.0, y: 10.0 },
                        P::MouseMove { x: 400.0, y: 300.0 },
                        P::MouseDown { button: Button::Left },
                        P::MouseUp { button: Button::Left },
                        P::Scroll { dx: 0, dy: -1 },
                    ],
                    Mode::Drive,
                    None,
                )
                .unwrap();
            settle();
            let events = watch.poll();
            let kinds: Vec<_> = events.iter().map(|e| e.kind).collect();
            assert!(kinds.contains(&UserEventKind::MouseMove), "{kinds:?}");
            assert!(kinds.contains(&UserEventKind::MouseDown) && kinds.contains(&UserEventKind::MouseUp));
            assert!(kinds.contains(&UserEventKind::Scroll));
            assert!(events.iter().all(|e| e.tag == EVENT_TAG));

            // A user's key: an XInput 1 device event posted through XTest on
            // the server's own (non-XTEST) keyboard, so its source is that device.
            let (conn, _) = x11rb::connect(Some(&display)).unwrap();
            let devices = conn.xinput_xi_query_device(Device::ALL).unwrap().reply().unwrap();
            let user_kbd = devices
                .infos
                .iter()
                .find(|d| d.type_ == DeviceType::SLAVE_KEYBOARD && !watch.xtest.contains(&d.deviceid))
                .map(|d| (d.deviceid, String::from_utf8_lossy(&d.name).into_owned()));
            let Some((kbd, name)) = user_kbd else {
                panic!("no non-XTEST keyboard on this server: {:?}", devices.infos.iter().map(|d| String::from_utf8_lossy(&d.name).into_owned()).collect::<Vec<_>>());
            };
            let first = conn.extension_information(XINPUT).unwrap().unwrap().first_event;
            let esc = watch.escape.unwrap() as u8;
            let root = conn.setup().roots[0].root;
            for t in [first + 1, first + 2] {
                // DeviceKeyPress, DeviceKeyRelease
                conn.xtest_fake_input(t, esc, 0, root, 0, 0, kbd as u8).unwrap().check().unwrap();
            }
            settle();
            let events = watch.poll();
            let user: Vec<_> = events.iter().filter(|e| e.tag == 0).collect();
            assert!(
                user.iter().any(|e| e.kind == UserEventKind::KeyDown { escape: true }),
                "user Esc from {name} ({kbd}): {events:?}"
            );

            // Input refuses other modes and a held user modifier.
            assert!(input.post(&[P::Sleep { ms: 1 }], Mode::Background, None).is_err());
            assert!(input.post(&[P::Sleep { ms: 1 }], Mode::DryRun, None).is_err());
            let shift = keymap(&conn).unwrap().find(SHIFT_L).unwrap().0;
            conn.xtest_fake_input(xproto::KEY_PRESS_EVENT, shift, 0, root, 0, 0, 0).unwrap().check().unwrap();
            let held = input.post(&[P::KeyDown { key: "a".into() }], Mode::Drive, None);
            assert!(held.unwrap_err().contains("modifier"));
            conn.xtest_fake_input(xproto::KEY_RELEASE_EVENT, shift, 0, root, 0, 0, 0).unwrap().check().unwrap();
            // The agent's own held modifier does not block it.
            input.post(&[P::KeyDown { key: "shift".into() }], Mode::Drive, None).unwrap();
            input.post(&[P::KeyUp { key: "shift".into() }], Mode::Drive, None).unwrap();

            drop((watch, input, conn));
            let _ = server.kill();
            let _ = server.wait();
        }

        const FIXTURE: &str = r#"
import sys, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
w = Gtk.Window(); w.move(0, 0); w.set_default_size(400, 100)
e = Gtk.Entry(); w.add(e)
e.connect("activate", lambda *_: (print("TEXT " + e.get_text(), flush=True), Gtk.main_quit()))
def ready():
    w.get_window().focus(0); e.grab_focus(); print("READY", flush=True); return False
def give_up():
    print("TEXT-TIMEOUT " + e.get_text(), flush=True); Gtk.main_quit()
w.connect("destroy", Gtk.main_quit); w.show_all(); GLib.timeout_add(500, ready)
GLib.timeout_add(20000, give_up); Gtk.main()
"#;

        #[test]
        #[ignore = "requires Xvfb and python3-gi with GTK 3"]
        fn types_unicode_into_a_gtk_entry() {
            let (mut server, display) = xvfb();
            let mut app = Command::new("python3")
                .args(["-c", FIXTURE])
                .env("DISPLAY", &display)
                .env("GDK_BACKEND", "x11")
                .env("NO_AT_BRIDGE", "1")
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let mut out = BufReader::new(app.stdout.take().unwrap());
            let mut line = String::new();
            out.read_line(&mut line).unwrap();
            assert_eq!(line.trim(), "READY");
            let mut input = XTestInput::connect(Some(&display)).unwrap();
            let text = "Hi! é€ 日本 ok";
            input
                .post(
                    &[
                        P::MouseMove { x: 50.0, y: 20.0 },
                        P::MouseDown { button: Button::Left },
                        P::MouseUp { button: Button::Left },
                        P::Unicode { text: text.into() },
                        P::KeyDown { key: "return".into() },
                        P::KeyUp { key: "return".into() },
                    ],
                    Mode::Drive,
                    None,
                )
                .unwrap();
            let mut rest = String::new();
            out.read_to_string(&mut rest).unwrap();
            assert_eq!(rest.trim(), format!("TEXT {text}"));
            // Spare keycodes are empty again.
            let (conn, _) = x11rb::connect(Some(&display)).unwrap();
            let map = keymap(&conn).unwrap();
            assert!(map.find(0xe9).is_none() && map.find(0x0100_20ac).is_none());
            app.wait().unwrap();
            let _ = server.kill();
            let _ = server.wait();
        }
    }
}
