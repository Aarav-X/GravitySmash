//! Esc twice and user takeover on Wayland (and anywhere else): read the
//! kernel's input devices directly. Compositors do not let a Wayland client
//! see global input, so this reads /dev/input/event*, which needs the user in
//! the `input` group.
//!
//! Only what the safety arbiter needs leaves this module: the event kind and
//! whether a key was Esc. Key codes are never stored or logged.
//!
//! Events from our own uinput devices (name prefix `freefall-uinput`) carry
//! `EVENT_TAG`, so the agent's input never counts as the user's. Input the
//! RemoteDesktop portal posts goes through the compositor and never reaches
//! /dev/input, so this watch never sees it at all.

use std::fs::{File, OpenOptions};
use std::io::{ErrorKind, Read};
use std::os::fd::AsRawFd;
use std::os::raw::{c_int, c_ulong};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use freefall_client_core::safety::{EVENT_TAG, UserEvent, UserEventKind};

use crate::Watch;
use crate::uinput::DEVICE_NAME;

const EV_SYN: u16 = 0x00;
const EV_KEY: u16 = 0x01;
const EV_REL: u16 = 0x02;
const EV_ABS: u16 = 0x03;
const SYN_REPORT: u16 = 0;
const SYN_DROPPED: u16 = 3;
const REL_X: u16 = 0x00;
const REL_Y: u16 = 0x01;
const REL_HWHEEL: u16 = 0x06;
const REL_WHEEL: u16 = 0x08;
const REL_WHEEL_HI_RES: u16 = 0x0b;
const REL_HWHEEL_HI_RES: u16 = 0x0c;
const ABS_X: u16 = 0x00;
const ABS_Y: u16 = 0x01;
const ABS_MT_POSITION_X: u16 = 0x35;
const ABS_MT_POSITION_Y: u16 = 0x36;
const KEY_ESC: u16 = 1;
const KEY_A: u16 = 30;
const BTN_MOUSE_FIRST: u16 = 0x110;
const BTN_MOUSE_LAST: u16 = 0x117;
const BTN_LEFT: u16 = 0x110;
const BTN_TOUCH: u16 = 0x14a;
const O_NONBLOCK: i32 = 0o4000;
const CLOCK_MONOTONIC: c_int = 1;

/// How often new devices (hotplug, our own uinput devices) are picked up.
const RESCAN: Duration = Duration::from_secs(2);

const fn ioc(dir: c_ulong, ty: u8, nr: u8, size: usize) -> c_ulong {
    (dir << 30) | ((size as c_ulong) << 16) | ((ty as c_ulong) << 8) | nr as c_ulong
}
const IOC_WRITE: c_ulong = 1;
const IOC_READ: c_ulong = 2;
const fn eviocgname(len: usize) -> c_ulong {
    ioc(IOC_READ, b'E', 0x06, len)
}
const fn eviocgbit(ev: u8, len: usize) -> c_ulong {
    ioc(IOC_READ, b'E', 0x20 + ev, len)
}
const EVIOCSCLOCKID: c_ulong = ioc(IOC_WRITE, b'E', 0xa0, std::mem::size_of::<c_int>());

unsafe extern "C" {
    fn ioctl(fd: c_int, request: c_ulong, ...) -> c_int;
}

// ---------------------------------------------------------------------------
// Pure parts: input_event parsing, classification, errors.
// ---------------------------------------------------------------------------

/// Size of `struct input_event`: a timeval (two longs) plus 8 bytes.
pub const EVENT_SIZE: usize = 2 * std::mem::size_of::<usize>() + 8;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RawEvent {
    pub sec: i64,
    pub usec: i64,
    pub type_: u16,
    pub code: u16,
    pub value: i32,
}

impl RawEvent {
    pub fn t(&self) -> f64 {
        self.sec as f64 + self.usec as f64 / 1e6
    }
}

fn long_at(b: &[u8], i: usize) -> i64 {
    const L: usize = std::mem::size_of::<usize>();
    let mut a = [0u8; L];
    a.copy_from_slice(&b[i * L..(i + 1) * L]);
    isize::from_ne_bytes(a) as i64
}

/// Whole `input_event` structs from a read; a trailing partial one is ignored.
pub fn decode(raw: &[u8]) -> Vec<RawEvent> {
    const L: usize = std::mem::size_of::<usize>();
    raw.chunks_exact(EVENT_SIZE)
        .map(|b| RawEvent {
            sec: long_at(b, 0),
            usec: long_at(b, 1),
            type_: u16::from_ne_bytes([b[2 * L], b[2 * L + 1]]),
            code: u16::from_ne_bytes([b[2 * L + 2], b[2 * L + 3]]),
            value: i32::from_ne_bytes([b[2 * L + 4], b[2 * L + 5], b[2 * L + 6], b[2 * L + 7]]),
        })
        .collect()
}

/// Turns one device's events into user events. Motion and wheel are
/// reported once per SYN_REPORT frame, however many axes moved.
#[derive(Debug, Default, Clone)]
pub struct Decoder {
    moved: bool,
    scrolled: bool,
    dropped: bool,
}

impl Decoder {
    pub fn feed(&mut self, e: &RawEvent) -> Vec<UserEventKind> {
        let mut out = Vec::new();
        if self.dropped {
            // After SYN_DROPPED the kernel resumes at the next SYN_REPORT.
            if e.type_ == EV_SYN && e.code == SYN_REPORT {
                self.dropped = false;
            }
            return out;
        }
        match (e.type_, e.code) {
            (EV_SYN, SYN_REPORT) => {
                if std::mem::take(&mut self.moved) {
                    out.push(UserEventKind::MouseMove);
                }
                if std::mem::take(&mut self.scrolled) {
                    out.push(UserEventKind::Scroll);
                }
            }
            (EV_SYN, SYN_DROPPED) => {
                self.dropped = true;
                self.moved = false;
                self.scrolled = false;
            }
            (EV_KEY, code) => {
                let pointer = (BTN_MOUSE_FIRST..=BTN_MOUSE_LAST).contains(&code) || code == BTN_TOUCH;
                let other_button = (0x100..0x160).contains(&code) && !pointer;
                match (e.value, pointer) {
                    // 2 is autorepeat: a held Esc must not count as Esc twice.
                    (2, _) => {}
                    _ if other_button => {}
                    (1, true) => out.push(UserEventKind::MouseDown),
                    (0, true) => out.push(UserEventKind::MouseUp),
                    (1, false) => out.push(UserEventKind::KeyDown { escape: code == KEY_ESC }),
                    (0, false) => out.push(UserEventKind::KeyUp),
                    _ => {}
                }
            }
            (EV_REL, REL_X | REL_Y) | (EV_ABS, ABS_X | ABS_Y | ABS_MT_POSITION_X | ABS_MT_POSITION_Y) => {
                self.moved = true
            }
            (EV_REL, REL_WHEEL | REL_HWHEEL | REL_WHEEL_HI_RES | REL_HWHEEL_HI_RES) => self.scrolled = true,
            _ => {}
        }
        out
    }
}

/// Does a device name belong to one of our uinput devices?
pub fn is_ours(name: &str) -> bool {
    name.starts_with(DEVICE_NAME)
}

/// Which devices to watch, from their EV_KEY and EV_REL bitmaps: keyboards
/// (Esc or letter keys), mice, touchpads and touchscreens.
pub fn wanted(key_bits: &[u8], rel_bits: &[u8]) -> bool {
    let bit = |bits: &[u8], n: u16| bits.get(n as usize / 8).is_some_and(|b| b & (1 << (n % 8)) != 0);
    bit(key_bits, KEY_ESC)
        || bit(key_bits, KEY_A)
        || bit(key_bits, BTN_LEFT)
        || bit(key_bits, BTN_TOUCH)
        || bit(rel_bits, REL_X)
}

pub fn permission_error(denied: usize) -> String {
    format!(
        "cannot read {denied} input device(s) under /dev/input: Esc twice and user takeover need read access. \
         Add your user to the input group (`sudo usermod -aG input $USER`), then log out and in. \
         Members of that group can read every keystroke; Freefall keeps only whether a key was Esc."
    )
}

// ---------------------------------------------------------------------------
// The devices.
// ---------------------------------------------------------------------------

struct Device {
    path: PathBuf,
    file: File,
    tag: i64,
    decoder: Decoder,
}

fn query_bits(fd: c_int, ev: u8, len: usize) -> Vec<u8> {
    let mut buf = vec![0u8; len];
    // SAFETY: fd is open; the kernel writes at most `len` bytes into buf.
    let r = unsafe { ioctl(fd, eviocgbit(ev, len), buf.as_mut_ptr()) };
    if r < 0 { Vec::new() } else { buf }
}

fn device_name(fd: c_int) -> String {
    let mut buf = [0u8; 256];
    // SAFETY: fd is open; the kernel writes at most 256 bytes into buf.
    let r = unsafe { ioctl(fd, eviocgname(buf.len()), buf.as_mut_ptr()) };
    if r <= 0 {
        return String::new();
    }
    let end = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
    String::from_utf8_lossy(&buf[..end]).into_owned()
}

enum Opened {
    Watch(Device),
    Skip,
    Denied,
}

fn open_device(path: &Path) -> Opened {
    let file = match OpenOptions::new().read(true).custom_flags(O_NONBLOCK).open(path) {
        Ok(f) => f,
        Err(e) if e.kind() == ErrorKind::PermissionDenied => return Opened::Denied,
        Err(_) => return Opened::Skip,
    };
    let fd = file.as_raw_fd();
    let keys = query_bits(fd, EV_KEY as u8, 0x300 / 8);
    let rels = query_bits(fd, EV_REL as u8, 2);
    if !wanted(&keys, &rels) {
        return Opened::Skip;
    }
    // Monotonic timestamps: Esc-twice timing must not jump with the wall clock.
    let clock = CLOCK_MONOTONIC;
    // SAFETY: fd is open; the request reads one int.
    unsafe { ioctl(fd, EVIOCSCLOCKID, &clock as *const c_int) };
    let tag = if is_ours(&device_name(fd)) { EVENT_TAG } else { 0 };
    Opened::Watch(Device { path: path.to_path_buf(), file, tag, decoder: Decoder::default() })
}

fn event_nodes() -> Vec<PathBuf> {
    let Ok(dir) = std::fs::read_dir("/dev/input") else { return Vec::new() };
    let mut v: Vec<PathBuf> = dir
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| p.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.starts_with("event")))
        .collect();
    v.sort();
    v
}

pub struct EvdevWatch {
    devices: Vec<Device>,
    last_scan: Instant,
}

impl EvdevWatch {
    /// Open every keyboard and pointer. Fails when none can be read, with
    /// what to do when the user lacks permission.
    pub fn open() -> Result<EvdevWatch, String> {
        let mut w = EvdevWatch { devices: Vec::new(), last_scan: Instant::now() };
        let denied = w.scan();
        if w.devices.is_empty() {
            return Err(if denied > 0 {
                permission_error(denied)
            } else {
                "no keyboard or pointer under /dev/input".into()
            });
        }
        Ok(w)
    }

    /// Number of devices being read (for diagnostics).
    pub fn device_count(&self) -> usize {
        self.devices.len()
    }

    /// Open devices not yet watched. Returns how many were not readable.
    fn scan(&mut self) -> usize {
        self.last_scan = Instant::now();
        let mut denied = 0;
        for path in event_nodes() {
            if self.devices.iter().any(|d| d.path == path) {
                continue;
            }
            match open_device(&path) {
                Opened::Watch(d) => self.devices.push(d),
                Opened::Denied => denied += 1,
                Opened::Skip => {}
            }
        }
        denied
    }
}

impl Watch for EvdevWatch {
    fn poll(&mut self) -> Vec<UserEvent> {
        if self.last_scan.elapsed() >= RESCAN {
            self.scan();
        }
        let mut out = Vec::new();
        let mut buf = vec![0u8; EVENT_SIZE * 64];
        self.devices.retain_mut(|d| {
            loop {
                match d.file.read(&mut buf) {
                    Ok(0) => return false,
                    Ok(n) => {
                        for e in decode(&buf[..n]) {
                            for kind in d.decoder.feed(&e) {
                                out.push(UserEvent { kind, tag: d.tag, t: e.t() });
                            }
                        }
                    }
                    Err(e) if e.kind() == ErrorKind::WouldBlock => return true,
                    Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                    // ENODEV: unplugged (or our uinput device destroyed).
                    Err(_) => return false,
                }
            }
        });
        // Devices are read one after another: restore the order they happened in.
        out.sort_by(|a, b| a.t.total_cmp(&b.t));
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn raw(sec: i64, usec: i64, type_: u16, code: u16, value: i32) -> Vec<u8> {
        let mut b = Vec::new();
        b.extend_from_slice(&(sec as isize).to_ne_bytes());
        b.extend_from_slice(&(usec as isize).to_ne_bytes());
        b.extend_from_slice(&type_.to_ne_bytes());
        b.extend_from_slice(&code.to_ne_bytes());
        b.extend_from_slice(&value.to_ne_bytes());
        b
    }

    fn feed(events: &[(u16, u16, i32)]) -> Vec<UserEventKind> {
        let mut d = Decoder::default();
        events.iter().flat_map(|&(t, c, v)| d.feed(&RawEvent { sec: 0, usec: 0, type_: t, code: c, value: v })).collect()
    }

    #[test]
    fn decodes_input_events() {
        let mut b = raw(12, 500_000, EV_KEY, KEY_ESC, 1);
        b.extend(raw(12, 600_000, EV_SYN, SYN_REPORT, 0));
        b.extend([0u8; 5]);
        let ev = decode(&b);
        assert_eq!(ev.len(), 2);
        assert_eq!(ev[0], RawEvent { sec: 12, usec: 500_000, type_: EV_KEY, code: KEY_ESC, value: 1 });
        assert_eq!(ev[0].t(), 12.5);
        assert_eq!(EVENT_SIZE, raw(0, 0, 0, 0, 0).len());
    }

    #[test]
    fn classifies_keys_buttons_motion_and_wheel() {
        use UserEventKind::*;
        assert_eq!(feed(&[(EV_KEY, KEY_ESC, 1), (EV_KEY, KEY_ESC, 2), (EV_KEY, KEY_ESC, 0)]), [
            KeyDown { escape: true },
            KeyUp
        ]);
        assert_eq!(feed(&[(EV_KEY, KEY_A, 1)]), [KeyDown { escape: false }]);
        assert_eq!(feed(&[(EV_KEY, BTN_LEFT, 1), (EV_KEY, BTN_LEFT, 0)]), [MouseDown, MouseUp]);
        assert_eq!(feed(&[(EV_KEY, BTN_TOUCH, 1)]), [MouseDown]);
        // Tool and finger-count bits of a touchpad are not presses.
        assert_eq!(feed(&[(EV_KEY, 0x145, 1)]), []);
        // One move per frame however many axes changed; wheel likewise.
        assert_eq!(
            feed(&[(EV_REL, REL_X, 3), (EV_REL, REL_Y, -1), (EV_SYN, SYN_REPORT, 0), (EV_ABS, ABS_X, 10), (EV_SYN, SYN_REPORT, 0)]),
            [MouseMove, MouseMove]
        );
        assert_eq!(feed(&[(EV_REL, REL_WHEEL, 1), (EV_REL, REL_WHEEL_HI_RES, 120), (EV_SYN, SYN_REPORT, 0)]), [Scroll]);
        // A dropped frame is skipped up to the next report.
        assert_eq!(
            feed(&[(EV_SYN, SYN_DROPPED, 0), (EV_KEY, KEY_ESC, 1), (EV_SYN, SYN_REPORT, 0), (EV_KEY, KEY_ESC, 1)]),
            [KeyDown { escape: true }]
        );
    }

    #[test]
    fn picks_devices_and_explains_errors() {
        assert!(is_ours("freefall-uinput keyboard"));
        assert!(!is_ours("AT Translated Set 2 keyboard"));
        let mut keys = vec![0u8; 0x300 / 8];
        assert!(!wanted(&keys, &[0, 0]));
        keys[(KEY_ESC / 8) as usize] |= 1 << (KEY_ESC % 8);
        assert!(wanted(&keys, &[]));
        assert!(wanted(&[], &[1]));
        let e = permission_error(3);
        assert!(e.contains("usermod -aG input") && e.contains("3 input device"));
        assert_eq!(eviocgname(256), 0x8100_4506);
        assert_eq!(eviocgbit(EV_KEY as u8, 96), 0x8060_4521);
        assert_eq!(EVIOCSCLOCKID, 0x4004_45a0);
    }

    /// Needs write access to /dev/uinput and read access to /dev/input.
    /// Creates the uinput devices, types through them and checks the watch
    /// sees the events tagged as the agent's.
    #[test]
    #[ignore]
    fn live_uinput_events_are_tagged() {
        use crate::uinput::UinputInput;
        use freefall_client_core::backend::Input;
        use freefall_client_core::lines::Button;
        use freefall_client_core::plan::PlannedEvent;
        use freefall_client_core::protocol::Mode;

        let mut input = UinputInput::open([0.0, 0.0, 1024.0, 768.0]).expect("uinput");
        let mut watch = EvdevWatch::open().expect("evdev");
        // Pick up the new devices now rather than after the rescan interval.
        watch.scan();
        let _ = watch.poll();
        let ev = [
            PlannedEvent::MouseMove { x: 10.0, y: 10.0 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Left },
            PlannedEvent::KeyDown { key: "shift".into() },
            PlannedEvent::KeyUp { key: "shift".into() },
        ];
        assert_eq!(input.post(&ev, Mode::Drive, None).unwrap(), "uinput");
        std::thread::sleep(Duration::from_millis(200));
        let seen = watch.poll();
        let ours: Vec<_> = seen.iter().filter(|e| e.tag == EVENT_TAG).map(|e| e.kind).collect();
        eprintln!("devices {} events {seen:?}", watch.device_count());
        use UserEventKind::*;
        assert_eq!(ours, [MouseMove, MouseDown, MouseUp, KeyDown { escape: false }, KeyUp]);
        assert!(input.post(&ev, Mode::Background, None).is_err());
    }
}
