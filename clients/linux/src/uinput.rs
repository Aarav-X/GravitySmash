//! Drive-mode input through /dev/uinput, for Wayland compositors with no
//! RemoteDesktop portal (wlroots: Sway, river, labwc). Works on any
//! compositor that reads input with libinput, and on X11.
//!
//! Two virtual devices: a keyboard and an absolute pointer (ABS_X/ABS_Y
//! sized to the screen, like a QEMU tablet) with buttons and a wheel. Both
//! are named "freefall-uinput ..." so [`crate::evdev_watch`] tags their
//! events as the agent's. Keys use the US layout: text with a character the
//! US layout cannot type is refused before anything is posted.
//!
//! The kernel interface is a few ioctls and `write` of `input_event` structs,
//! declared here directly (no libc crate).

use std::fs::{File, OpenOptions};
use std::io::{ErrorKind, Write};
use std::os::fd::AsRawFd;
use std::os::raw::{c_int, c_ulong};
use std::thread;
use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

/// Prefix of every device name we create; the watch matches it.
pub const DEVICE_NAME: &str = "freefall-uinput";

pub const EV_SYN: u16 = 0x00;
pub const EV_KEY: u16 = 0x01;
pub const EV_REL: u16 = 0x02;
pub const EV_ABS: u16 = 0x03;
pub const SYN_REPORT: u16 = 0;
pub const REL_HWHEEL: u16 = 0x06;
pub const REL_WHEEL: u16 = 0x08;
pub const ABS_X: u16 = 0x00;
pub const ABS_Y: u16 = 0x01;
pub const BTN_LEFT: u16 = 0x110;
pub const BTN_RIGHT: u16 = 0x111;
pub const BTN_MIDDLE: u16 = 0x112;
pub const KEY_ESC: u16 = 1;
pub const KEY_LEFTSHIFT: u16 = 42;
const BUS_VIRTUAL: u16 = 0x06;

/// Largest wheel distance one event may post.
const MAX_SCROLL_STEPS: i64 = 100;
const MAX_SLEEP_MS: u64 = 10_000;

// _IOC encoding (asm-generic: x86, arm, riscv): dir << 30 | size << 16 | type << 8 | nr.
const fn ioc(dir: c_ulong, ty: u8, nr: u8, size: usize) -> c_ulong {
    (dir << 30) | ((size as c_ulong) << 16) | ((ty as c_ulong) << 8) | nr as c_ulong
}
const IOC_WRITE: c_ulong = 1;
const UI_DEV_CREATE: c_ulong = ioc(0, b'U', 1, 0);
const UI_DEV_DESTROY: c_ulong = ioc(0, b'U', 2, 0);
const UI_DEV_SETUP: c_ulong = ioc(IOC_WRITE, b'U', 3, std::mem::size_of::<UinputSetup>());
const UI_ABS_SETUP: c_ulong = ioc(IOC_WRITE, b'U', 4, std::mem::size_of::<UinputAbsSetup>());
const UI_SET_EVBIT: c_ulong = ioc(IOC_WRITE, b'U', 100, std::mem::size_of::<c_int>());
const UI_SET_KEYBIT: c_ulong = ioc(IOC_WRITE, b'U', 101, std::mem::size_of::<c_int>());
const UI_SET_RELBIT: c_ulong = ioc(IOC_WRITE, b'U', 102, std::mem::size_of::<c_int>());
const UI_SET_ABSBIT: c_ulong = ioc(IOC_WRITE, b'U', 103, std::mem::size_of::<c_int>());

unsafe extern "C" {
    fn ioctl(fd: c_int, request: c_ulong, ...) -> c_int;
}

#[repr(C)]
struct InputId {
    bustype: u16,
    vendor: u16,
    product: u16,
    version: u16,
}

#[repr(C)]
struct UinputSetup {
    id: InputId,
    name: [u8; 80],
    ff_effects_max: u32,
}

#[repr(C)]
struct InputAbsinfo {
    value: i32,
    minimum: i32,
    maximum: i32,
    fuzz: i32,
    flat: i32,
    resolution: i32,
}

#[repr(C)]
struct UinputAbsSetup {
    code: u16,
    absinfo: InputAbsinfo,
}

// ---------------------------------------------------------------------------
// Pure parts: key table, US layout, event planning, encoding, errors.
// ---------------------------------------------------------------------------

const NAMED: &[(&str, u16)] = &[
    ("escape", 1), ("esc", 1), ("minus", 12), ("equal", 13), ("delete", 14), ("backspace", 14), ("tab", 15),
    ("return", 28), ("enter", 28), ("control", 29), ("ctrl", 29), ("shift", 42), ("rightshift", 54),
    ("option", 56), ("alt", 56), ("space", 57), ("capslock", 58), ("rightcontrol", 97), ("rightoption", 100),
    ("home", 102), ("up", 103), ("pageup", 104), ("left", 105), ("right", 106), ("end", 107), ("down", 108),
    ("pagedown", 109), ("insert", 110), ("forwarddelete", 111), ("mute", 113), ("volumedown", 114),
    ("volumeup", 115), ("cmd", 125), ("win", 125), ("super", 125), ("rightcmd", 126), ("help", 138),
];

const F_KEYS: [u16; 12] = [59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88];

/// A character on the US layout: its key, and whether Shift is needed.
pub fn us_char(c: char) -> Option<(u16, bool)> {
    const ROWS: &[(&str, &str, &[u16])] = &[
        ("1234567890-=", "!@#$%^&*()_+", &[2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]),
        ("qwertyuiop[]", "QWERTYUIOP{}", &[16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27]),
        ("asdfghjkl;'`", "ASDFGHJKL:\"~", &[30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41]),
        ("\\zxcvbnm,./", "|ZXCVBNM<>?", &[43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53]),
    ];
    match c {
        ' ' => return Some((57, false)),
        '\n' | '\r' => return Some((28, false)),
        '\t' => return Some((15, false)),
        _ => {}
    }
    for (plain, shifted, codes) in ROWS {
        if let Some(i) = plain.chars().position(|p| p == c) {
            return Some((codes[i], false));
        }
        if let Some(i) = shifted.chars().position(|p| p == c) {
            return Some((codes[i], true));
        }
    }
    None
}

/// A key name from the line grammar to a Linux KEY_* code. Single
/// characters must be unshifted on the US layout (`press shift+1`, not `!`).
pub fn key_code(key: &str) -> Result<u16, String> {
    let k = key.to_ascii_lowercase();
    if let Some((_, c)) = NAMED.iter().find(|(n, _)| *n == k) {
        return Ok(*c);
    }
    if let Some(n) = k.strip_prefix('f').and_then(|n| n.parse::<usize>().ok())
        && (1..=12).contains(&n)
    {
        return Ok(F_KEYS[n - 1]);
    }
    let mut chars = k.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) => match us_char(c) {
            Some((code, false)) => Ok(code),
            Some((_, true)) => Err(format!("key {key} needs Shift on the US layout: press shift plus its base key")),
            None => Err(format!("key {key} is not on the US keyboard layout")),
        },
        _ => Err(format!("unsupported key: {key}")),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Dev {
    Keyboard,
    Pointer,
}

/// One write to a device (a SYN_REPORT follows each batch), or a pause.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rec {
    Ev { dev: Dev, type_: u16, code: u16, value: i32 },
    Syn(Dev),
    Sleep(u64),
}

/// The screen the absolute pointer spans: `[x, y, w, h]` in global points.
pub type Screen = [f64; 4];

/// A global point to the pointer's ABS value along one axis (0..size-1).
pub fn abs_value(point: f64, origin: f64, size: f64) -> Result<i32, String> {
    let v = (point - origin).floor();
    if !(size >= 1.0 && v >= 0.0 && v < size) {
        return Err(format!("pointer target {point:.1} is outside the screen"));
    }
    Ok(v as i32)
}

fn button(b: &Button) -> u16 {
    match b {
        Button::Left => BTN_LEFT,
        Button::Right => BTN_RIGHT,
        Button::Middle => BTN_MIDDLE,
    }
}

fn key(code: u16, down: bool) -> [Rec; 2] {
    [Rec::Ev { dev: Dev::Keyboard, type_: EV_KEY, code, value: down as i32 }, Rec::Syn(Dev::Keyboard)]
}

/// Planned events to device writes. Everything is checked before anything
/// is posted. Scroll: positive `dy` up, positive `dx` left, as the Windows
/// client posts them (REL_WHEEL is positive up, REL_HWHEEL positive right).
pub fn records(events: &[PlannedEvent], screen: Screen) -> Result<Vec<Rec>, String> {
    let mut out = Vec::new();
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => {
                let ax = abs_value(*x, screen[0], screen[2])?;
                let ay = abs_value(*y, screen[1], screen[3])?;
                out.push(Rec::Ev { dev: Dev::Pointer, type_: EV_ABS, code: ABS_X, value: ax });
                out.push(Rec::Ev { dev: Dev::Pointer, type_: EV_ABS, code: ABS_Y, value: ay });
                out.push(Rec::Syn(Dev::Pointer));
            }
            PlannedEvent::MouseDown { button: b } | PlannedEvent::MouseUp { button: b } => {
                let value = matches!(e, PlannedEvent::MouseDown { .. }) as i32;
                out.push(Rec::Ev { dev: Dev::Pointer, type_: EV_KEY, code: button(b), value });
                out.push(Rec::Syn(Dev::Pointer));
            }
            PlannedEvent::Scroll { dx, dy } => {
                if dx.unsigned_abs() > MAX_SCROLL_STEPS as u64 || dy.unsigned_abs() > MAX_SCROLL_STEPS as u64 {
                    return Err(format!("scroll distance over {MAX_SCROLL_STEPS} steps"));
                }
                if *dy != 0 {
                    out.push(Rec::Ev { dev: Dev::Pointer, type_: EV_REL, code: REL_WHEEL, value: *dy as i32 });
                }
                if *dx != 0 {
                    out.push(Rec::Ev { dev: Dev::Pointer, type_: EV_REL, code: REL_HWHEEL, value: -*dx as i32 });
                }
                out.push(Rec::Syn(Dev::Pointer));
            }
            PlannedEvent::KeyDown { key: k } => out.extend(key(key_code(k)?, true)),
            PlannedEvent::KeyUp { key: k } => out.extend(key(key_code(k)?, false)),
            PlannedEvent::Unicode { text } => {
                for c in text.chars() {
                    let Some((code, shift)) = us_char(c) else {
                        return Err(format!(
                            "uinput types the US keyboard layout only: {:?} (U+{:04X}) cannot be typed; \
                             use the RemoteDesktop portal or Background mode for other text",
                            c, c as u32
                        ));
                    };
                    if shift {
                        out.extend(key(KEY_LEFTSHIFT, true));
                    }
                    out.extend(key(code, true));
                    out.extend(key(code, false));
                    if shift {
                        out.extend(key(KEY_LEFTSHIFT, false));
                    }
                }
            }
            PlannedEvent::Sleep { ms } => out.push(Rec::Sleep((*ms).min(MAX_SLEEP_MS))),
        }
    }
    Ok(out)
}

/// One `struct input_event` as the kernel reads it (time zero: the kernel
/// stamps uinput events itself).
pub fn encode(type_: u16, code: u16, value: i32) -> Vec<u8> {
    let mut b = vec![0u8; 2 * std::mem::size_of::<usize>()];
    b.extend_from_slice(&type_.to_ne_bytes());
    b.extend_from_slice(&code.to_ne_bytes());
    b.extend_from_slice(&value.to_ne_bytes());
    b
}

pub fn open_error(err: &std::io::Error) -> String {
    match err.kind() {
        ErrorKind::PermissionDenied => format!(
            "cannot open /dev/uinput ({err}). Allow your user to create input devices: \
             echo 'KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\", OPTIONS+=\"static_node=uinput\"' \
             | sudo tee /etc/udev/rules.d/60-freefall-uinput.rules && sudo udevadm control --reload \
             && sudo udevadm trigger --name-match=uinput && sudo usermod -aG input $USER, then log out and in"
        ),
        ErrorKind::NotFound => format!("no /dev/uinput ({err}): load the module with `sudo modprobe uinput`"),
        _ => format!("cannot open /dev/uinput: {err}"),
    }
}

// ---------------------------------------------------------------------------
// The devices.
// ---------------------------------------------------------------------------

struct Device {
    file: File,
}

fn check(r: c_int, what: &str) -> Result<(), String> {
    if r < 0 { Err(format!("uinput {what}: {}", std::io::Error::last_os_error())) } else { Ok(()) }
}

impl Device {
    fn create(suffix: &str, setup: impl FnOnce(c_int) -> Result<(), String>) -> Result<Device, String> {
        let file = OpenOptions::new().write(true).open("/dev/uinput").map_err(|e| open_error(&e))?;
        let fd = file.as_raw_fd();
        setup(fd)?;
        let mut name = [0u8; 80];
        let full = format!("{DEVICE_NAME} {suffix}");
        name[..full.len()].copy_from_slice(full.as_bytes());
        let s = UinputSetup {
            id: InputId { bustype: BUS_VIRTUAL, vendor: 0x1d6b, product: 0x5ff, version: 1 },
            name,
            ff_effects_max: 0,
        };
        // SAFETY: fd is open; the struct has the kernel's uinput_setup layout.
        check(unsafe { ioctl(fd, UI_DEV_SETUP, &s as *const UinputSetup) }, "setup")?;
        // SAFETY: fd is open and configured.
        check(unsafe { ioctl(fd, UI_DEV_CREATE) }, "create")?;
        Ok(Device { file })
    }

    fn set_bit(fd: c_int, req: c_ulong, bit: u16) -> Result<(), String> {
        // SAFETY: fd is open; the request takes an int by value.
        check(unsafe { ioctl(fd, req, bit as c_int) }, "set bit")
    }

    fn write(&mut self, type_: u16, code: u16, value: i32) -> Result<(), String> {
        self.file.write_all(&encode(type_, code, value)).map_err(|e| format!("uinput write: {e}"))
    }
}

impl Drop for Device {
    fn drop(&mut self) {
        // SAFETY: fd is open; destroying an unknown device is a harmless error.
        unsafe { ioctl(self.file.as_raw_fd(), UI_DEV_DESTROY) };
    }
}

pub struct UinputInput {
    keyboard: Device,
    pointer: Device,
    screen: Screen,
    /// Keys and buttons we hold down, released on drop.
    held: Vec<(Dev, u16)>,
}

impl UinputInput {
    /// Create the virtual keyboard and the absolute pointer that spans
    /// `screen` (`[x, y, w, h]` in global points: the bounding box of every
    /// display, which is what libinput maps an absolute device to).
    pub fn open(screen: Screen) -> Result<UinputInput, String> {
        if !(screen[2] >= 1.0 && screen[3] >= 1.0) {
            return Err("uinput: the screen has no size".into());
        }
        let keyboard = Device::create("keyboard", |fd| {
            Device::set_bit(fd, UI_SET_EVBIT, EV_KEY)?;
            for code in 1..=248u16 {
                Device::set_bit(fd, UI_SET_KEYBIT, code)?;
            }
            Ok(())
        })?;
        let (w, h) = (screen[2] as i32, screen[3] as i32);
        let pointer = Device::create("pointer", |fd| {
            Device::set_bit(fd, UI_SET_EVBIT, EV_KEY)?;
            for b in [BTN_LEFT, BTN_RIGHT, BTN_MIDDLE] {
                Device::set_bit(fd, UI_SET_KEYBIT, b)?;
            }
            Device::set_bit(fd, UI_SET_EVBIT, EV_REL)?;
            Device::set_bit(fd, UI_SET_RELBIT, REL_WHEEL)?;
            Device::set_bit(fd, UI_SET_RELBIT, REL_HWHEEL)?;
            Device::set_bit(fd, UI_SET_EVBIT, EV_ABS)?;
            for (code, max) in [(ABS_X, w - 1), (ABS_Y, h - 1)] {
                Device::set_bit(fd, UI_SET_ABSBIT, code)?;
                let abs = UinputAbsSetup {
                    code,
                    absinfo: InputAbsinfo { value: 0, minimum: 0, maximum: max, fuzz: 0, flat: 0, resolution: 0 },
                };
                // SAFETY: fd is open; the struct has the kernel's uinput_abs_setup layout.
                check(unsafe { ioctl(fd, UI_ABS_SETUP, &abs as *const UinputAbsSetup) }, "abs setup")?;
            }
            Ok(())
        })?;
        // The compositor picks new devices up through udev: give it a moment.
        thread::sleep(Duration::from_millis(300));
        Ok(UinputInput { keyboard, pointer, screen, held: Vec::new() })
    }

    fn device(&mut self, d: Dev) -> &mut Device {
        match d {
            Dev::Keyboard => &mut self.keyboard,
            Dev::Pointer => &mut self.pointer,
        }
    }

    fn apply(&mut self, r: Rec) -> Result<(), String> {
        match r {
            Rec::Ev { dev, type_, code, value } => {
                if type_ == EV_KEY {
                    self.held.retain(|h| *h != (dev, code));
                    if value == 1 {
                        self.held.push((dev, code));
                    }
                }
                self.device(dev).write(type_, code, value)
            }
            Rec::Syn(dev) => self.device(dev).write(EV_SYN, SYN_REPORT, 0),
            Rec::Sleep(ms) => {
                thread::sleep(Duration::from_millis(ms));
                Ok(())
            }
        }
    }

    fn release_all(&mut self) {
        for (dev, code) in std::mem::take(&mut self.held) {
            let d = self.device(dev);
            let _ = d.write(EV_KEY, code, 0);
            let _ = d.write(EV_SYN, SYN_REPORT, 0);
        }
    }
}

impl Drop for UinputInput {
    fn drop(&mut self) {
        self.release_all();
    }
}

impl Input for UinputInput {
    fn name(&self) -> &'static str {
        "uinput"
    }

    fn post(&mut self, events: &[PlannedEvent], mode: Mode, _target: Option<TargetBinding>) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return Err("uinput posts system input: Drive mode only".into());
        }
        let recs = records(events, self.screen)?;
        for r in recs {
            if let Err(e) = self.apply(r) {
                self.release_all();
                return Err(e);
            }
        }
        Ok("uinput")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_ioctls_and_events() {
        assert_eq!(UI_DEV_CREATE, 0x5501);
        assert_eq!(UI_DEV_DESTROY, 0x5502);
        assert_eq!(UI_SET_EVBIT, 0x4004_5564);
        assert_eq!(UI_SET_KEYBIT, 0x4004_5565);
        assert_eq!(UI_SET_ABSBIT, 0x4004_5567);
        assert_eq!(UI_DEV_SETUP, 0x405c_5503);
        assert_eq!(UI_ABS_SETUP, 0x401c_5504);
        let e = encode(EV_KEY, 30, 1);
        assert_eq!(e.len(), 2 * std::mem::size_of::<usize>() + 8);
        assert_eq!(&e[e.len() - 8..], &[1, 0, 30, 0, 1, 0, 0, 0]);
    }

    #[test]
    fn maps_keys_on_the_us_layout() {
        assert_eq!(key_code("a").unwrap(), 30);
        assert_eq!(key_code("A").unwrap(), 30);
        assert_eq!(key_code("return").unwrap(), 28);
        assert_eq!(key_code("cmd").unwrap(), 125);
        assert_eq!(key_code("f11").unwrap(), 87);
        assert_eq!(key_code(";").unwrap(), 39);
        assert!(key_code("!").unwrap_err().contains("Shift"));
        assert!(key_code("é").unwrap_err().contains("US keyboard"));
        assert!(key_code("bogus").is_err());
        assert_eq!(us_char('Q'), Some((16, true)));
        assert_eq!(us_char('"'), Some((40, true)));
        assert_eq!(us_char('/'), Some((53, false)));
        assert_eq!(us_char('€'), None);
    }

    #[test]
    fn plans_device_writes() {
        let screen = [0.0, 0.0, 1920.0, 1080.0];
        let r = records(&[PlannedEvent::MouseMove { x: 100.7, y: 50.2 }], screen).unwrap();
        assert_eq!(r, vec![
            Rec::Ev { dev: Dev::Pointer, type_: EV_ABS, code: ABS_X, value: 100 },
            Rec::Ev { dev: Dev::Pointer, type_: EV_ABS, code: ABS_Y, value: 50 },
            Rec::Syn(Dev::Pointer),
        ]);
        assert!(records(&[PlannedEvent::MouseMove { x: 1920.0, y: 0.0 }], screen).is_err());
        assert!(records(&[PlannedEvent::MouseMove { x: -1.0, y: 0.0 }], screen).is_err());
        let r = records(&[PlannedEvent::Unicode { text: "A!".into() }], screen).unwrap();
        let keys: Vec<(u16, i32)> = r
            .iter()
            .filter_map(|r| match r {
                Rec::Ev { code, value, .. } => Some((*code, *value)),
                _ => None,
            })
            .collect();
        assert_eq!(keys, [(42, 1), (30, 1), (30, 0), (42, 0), (42, 1), (2, 1), (2, 0), (42, 0)]);
        let err = records(&[PlannedEvent::Unicode { text: "ok €".into() }], screen).unwrap_err();
        assert!(err.contains("U+20AC"));
        let r = records(&[PlannedEvent::Scroll { dx: 1, dy: -2 }], screen).unwrap();
        assert_eq!(r[0], Rec::Ev { dev: Dev::Pointer, type_: EV_REL, code: REL_WHEEL, value: -2 });
        assert_eq!(r[1], Rec::Ev { dev: Dev::Pointer, type_: EV_REL, code: REL_HWHEEL, value: -1 });
        assert!(records(&[PlannedEvent::Scroll { dx: i64::MIN, dy: 0 }], screen).is_err());
        let r = records(&[PlannedEvent::MouseDown { button: Button::Right }], screen).unwrap();
        assert_eq!(r[0], Rec::Ev { dev: Dev::Pointer, type_: EV_KEY, code: BTN_RIGHT, value: 1 });
    }

    #[test]
    fn explains_permission_errors() {
        let e = open_error(&std::io::Error::from(ErrorKind::PermissionDenied));
        assert!(e.contains("udev") && e.contains("usermod -aG input"));
        assert!(open_error(&std::io::Error::from(ErrorKind::NotFound)).contains("modprobe uinput"));
    }
}
