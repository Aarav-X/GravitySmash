//! Wayland capture and Drive-mode input through xdg-desktop-portal.
//!
//! Capture: the ScreenCast portal. Full screen asks for monitor sources;
//! Private mode asks for one window source, so the compositor streams that
//! window only. Frames come over PipeWire on a thread of their own, cut to
//! the producer's video crop when it sends one (GNOME puts a window stream
//! inside a monitor-sized buffer, see [`crop_region`]); `grab` encodes the
//! latest one with the shared [`crate::frame`] helper.
//!
//! Input: the RemoteDesktop portal (keyboard and pointer), combined with a
//! ScreenCast monitor source so absolute pointer motion has a stream to
//! address. wlroots compositors (Sway) have no RemoteDesktop portal: use
//! [`crate::uinput`] there.
//!
//! The portal works by request objects: every call that shows UI returns a
//! `Request` object path at once and answers later with its `Response`
//! signal. The path is predictable from our unique bus name and the
//! `handle_token` we pass, so we subscribe before calling and never miss an
//! answer that comes back quickly (for example from a restore token).
//!
//! Private mode fails closed. Wayland gives a client no global window list and
//! no pid for a window stream, and the user can pick any window in the portal
//! dialog. The compositor sends the pixels of the picked window only, but that
//! window may belong to another app. So the pick is not trusted:
//!
//! 1. Before the dialog opens, [`pick_notice`] names the target ("Pick the
//!    window of Mail ...").
//! 2. [`PortalCapture::start_private`] takes a [`WindowCheck`] that proves the
//!    stream shows the target's window. It runs on the first frame, before
//!    `start_private` returns, and again in `grab` every [`RECHECK_EVERY`] and
//!    whenever the frame size changes. One failed check stops the stream for
//!    good: `grab` returns the error and `windows` reports none, so no frame
//!    ever carries the target as its owner.
//! 3. With no check for this desktop, `start_private` refuses before the
//!    dialog opens ([`NO_WINDOW_CHECK`]). The pick alone is never trusted.
//!
//! Checks. [`atspi_window_check`] works on any desktop with AT-SPI: the frame
//! size must match one of the target's showing top-level windows
//! ([`window_matches`], which allows for client-side shadows and server-side
//! title bars). It is a size match: it catches a wrong pick of a window of
//! another size, but not one of exactly the target's size. A compositor that
//! names the window's pid is stronger: on Hyprland the IPC client list
//! (`hypr.rs`, PR #207) gives each window its pid and size, and a check that
//! asks for a window of the target's pid with the stream's size plugs into
//! the same [`WindowCheck`] slot.
//!
//! Full screen on Wayland: a monitor stream shows every window on the
//! monitor, and this process cannot leave any out. Freefall's own windows
//! (the tray popover, the marker) belong to the tray app, a separate
//! process, so they can appear in whole-screen frames unless that app has
//! hidden them; [`PortalCapture::start`] prints [`OWN_WINDOWS_NOTICE`].

use std::collections::HashMap;
use std::ffi::c_void;
use std::os::fd::{OwnedFd as StdOwnedFd, RawFd};
use std::os::raw::{c_int, c_long};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Capture, Frame, Input};
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{AxNode, CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::{DisplayInfo, Mode};
use zbus::blocking::{Connection, MessageIterator};
use zbus::message::Type as MessageType;
use zbus::zvariant::{ObjectPath, OwnedFd, OwnedValue, Value};
use zbus::{MatchRule, Message};

use crate::frame::{JPEG_QUALITY, MAX_EDGE, Rgb, to_pixels};

const DEST: &str = "org.freedesktop.portal.Desktop";
const PATH: &str = "/org/freedesktop/portal/desktop";
const SCREENCAST: &str = "org.freedesktop.portal.ScreenCast";
const REMOTE_DESKTOP: &str = "org.freedesktop.portal.RemoteDesktop";
const REQUEST: &str = "org.freedesktop.portal.Request";
const SESSION: &str = "org.freedesktop.portal.Session";
const PROPERTIES: &str = "org.freedesktop.DBus.Properties";

pub const SOURCE_MONITOR: u32 = 1;
pub const SOURCE_WINDOW: u32 = 2;
pub const CURSOR_EMBEDDED: u32 = 2;
/// Keep the grant until the user revokes it (needs ScreenCast version 4 or
/// RemoteDesktop version 2).
pub const PERSIST_UNTIL_REVOKED: u32 = 2;
pub const DEVICE_KEYBOARD: u32 = 1;
pub const DEVICE_POINTER: u32 = 2;

pub const BTN_LEFT: i32 = 0x110;
pub const BTN_RIGHT: i32 = 0x111;
pub const BTN_MIDDLE: i32 = 0x112;

/// How long the user has to answer a portal dialog.
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(300);
/// How long `grab` waits for the first frame of a new stream.
const FIRST_FRAME_TIMEOUT: Duration = Duration::from_secs(3);
/// Largest wheel distance one event may post.
const MAX_SCROLL_STEPS: i64 = 100;
/// Longest pause one `wait` event may hold the input thread.
const MAX_SLEEP_MS: u64 = 10_000;

pub const INSTALL_HINT: &str = "install the xdg-desktop-portal backend for your desktop and log in again: \
xdg-desktop-portal-gnome (GNOME), xdg-desktop-portal-kde (KDE Plasma), \
xdg-desktop-portal-hyprland (Hyprland) or xdg-desktop-portal-wlr (Sway and other wlroots compositors)";

/// Why Private mode does not start where no [`WindowCheck`] is possible.
pub const NO_WINDOW_CHECK: &str = "Private mode is not available on this Wayland desktop: \
Freefall cannot check that the window picked in the screen-sharing dialog belongs to the target \
(it needs accessibility (AT-SPI) turned on). Use full screen, or an X11 session";

/// Printed before a full-screen dialog opens on Wayland.
pub const OWN_WINDOWS_NOTICE: &str = "on Wayland, Freefall's own windows (the tray popover and the \
marker) can appear in whole-screen frames: a monitor stream shows every window on the screen";

/// How often `grab` checks again that a Private stream shows the target.
pub const RECHECK_EVERY: Duration = Duration::from_secs(5);

/// Shown before the Private-mode portal dialog opens.
pub fn pick_notice(name: &str) -> String {
    format!("Pick the window of {name} in the screen-sharing dialog")
}

/// Proves that a Private-mode stream shows the target's window: given the
/// portal's stream info and the size in points of the picture in its latest
/// frame ([`frame_points`]), Ok when the window is the target's, else Err
/// with a plain reason. Runs before the first frame is used and again while
/// the stream runs.
pub type WindowCheck = Box<dyn FnMut(&StreamInfo, [f64; 2]) -> Result<(), String>>;

pub const NO_REMOTE_DESKTOP: &str = "this desktop's xdg-desktop-portal has no RemoteDesktop interface \
(wlroots compositors such as Sway do not offer it): use the uinput input backend for Drive mode";

// ---------------------------------------------------------------------------
// Pure parts: option dicts, paths, stream parsing, keysyms, error text.
// ---------------------------------------------------------------------------

/// One value of an `a{sv}` options dict, as plain data so tests can read it.
#[derive(Debug, Clone, PartialEq)]
pub enum Opt {
    U32(u32),
    Bool(bool),
    Str(String),
}

pub type Options = Vec<(&'static str, Opt)>;

fn to_dict(opts: &Options) -> HashMap<&'static str, Value<'_>> {
    opts.iter()
        .map(|(k, v)| {
            let v = match v {
                Opt::U32(n) => Value::from(*n),
                Opt::Bool(b) => Value::from(*b),
                Opt::Str(s) => Value::from(s.as_str()),
            };
            (*k, v)
        })
        .collect()
}

pub fn create_session_options(handle_token: &str, session_token: &str) -> Options {
    vec![
        ("handle_token", Opt::Str(handle_token.into())),
        ("session_handle_token", Opt::Str(session_token.into())),
    ]
}

/// What the ScreenCast interface advertises.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ScreenCastCaps {
    pub version: u32,
    pub source_types: u32,
    pub cursor_modes: u32,
}

/// SelectSources options. Full screen: monitors (the user may pick several),
/// persisted with a restore token so the picker shows once. Private mode: one
/// window, never persisted, so each session's window is the user's fresh pick.
pub fn select_sources_options(handle_token: &str, private: bool, caps: ScreenCastCaps, restore: Option<&str>) -> Options {
    let mut o: Options = vec![
        ("handle_token", Opt::Str(handle_token.into())),
        ("types", Opt::U32(if private { SOURCE_WINDOW } else { SOURCE_MONITOR })),
        ("multiple", Opt::Bool(!private)),
    ];
    if caps.version >= 2 && caps.cursor_modes & CURSOR_EMBEDDED != 0 {
        o.push(("cursor_mode", Opt::U32(CURSOR_EMBEDDED)));
    }
    if !private && caps.version >= 4 {
        o.push(("persist_mode", Opt::U32(PERSIST_UNTIL_REVOKED)));
        if let Some(t) = restore.filter(|t| !t.is_empty()) {
            o.push(("restore_token", Opt::Str(t.into())));
        }
    }
    o
}

/// SelectDevices options for a RemoteDesktop session: keyboard and pointer,
/// persisted (version 2+) so the user approves once.
pub fn select_devices_options(handle_token: &str, version: u32, available: u32, restore: Option<&str>) -> Options {
    let mut o: Options = vec![
        ("handle_token", Opt::Str(handle_token.into())),
        ("types", Opt::U32((DEVICE_KEYBOARD | DEVICE_POINTER) & available)),
    ];
    if version >= 2 {
        o.push(("persist_mode", Opt::U32(PERSIST_UNTIL_REVOKED)));
        if let Some(t) = restore.filter(|t| !t.is_empty()) {
            o.push(("restore_token", Opt::Str(t.into())));
        }
    }
    o
}

/// The Request object the portal creates for a call with `handle_token`.
pub fn request_path(unique_name: &str, token: &str) -> String {
    let sender = unique_name.trim_start_matches(':').replace('.', "_");
    format!("{PATH}/request/{sender}/{token}")
}

/// The Response code of a Request as an error, or Ok for success.
pub fn response_error(code: u32, what: &str) -> Result<(), String> {
    match code {
        0 => Ok(()),
        1 => Err(format!("{what}: the user cancelled the screen sharing dialog")),
        _ => Err(format!("{what}: the portal ended the request (code {code})")),
    }
}

/// The error for a failed portal property read or call. Names what to install
/// when the portal service or the interface is missing.
pub fn portal_error(interface: &str, err: &str) -> String {
    let missing_service = err.contains("ServiceUnknown") || err.contains("was not provided by any .service");
    let missing_iface = err.contains("UnknownInterface")
        || err.contains("UnknownProperty")
        || err.contains("No such interface")
        || err.contains("InvalidArgs");
    if interface == REMOTE_DESKTOP && (missing_iface || missing_service) {
        return format!("{NO_REMOTE_DESKTOP} ({err})");
    }
    if missing_service {
        return format!("no xdg-desktop-portal on the session bus: {INSTALL_HINT} ({err})");
    }
    if missing_iface {
        // xdg-desktop-portal hides ScreenCast when it cannot reach PipeWire.
        let pipewire = if interface == SCREENCAST {
            "; ScreenCast also needs PipeWire running (`systemctl --user start pipewire wireplumber`)"
        } else {
            ""
        };
        return format!("xdg-desktop-portal has no {interface} interface: {INSTALL_HINT}{pipewire} ({err})");
    }
    format!("{interface}: {err}")
}

/// One PipeWire stream the portal granted.
#[derive(Debug, Clone, PartialEq)]
pub struct StreamInfo {
    pub node: u32,
    /// Top-left in the compositor's logical layout, when the portal says.
    pub position: Option<(i32, i32)>,
    /// Logical size, when the portal says.
    pub size: Option<(i32, i32)>,
    pub source_type: Option<u32>,
}

impl StreamInfo {
    /// `[x, y, w, h]` in global points; (0, 0) when the portal gives no position.
    pub fn bounds(&self) -> [f64; 4] {
        let (x, y) = self.position.unwrap_or((0, 0));
        let (w, h) = self.size.unwrap_or((0, 0));
        [x as f64, y as f64, w as f64, h as f64]
    }
}

fn unwrap_value<'a, 'b>(v: &'b Value<'a>) -> &'b Value<'a> {
    match v {
        Value::Value(inner) => unwrap_value(inner),
        other => other,
    }
}

fn pair(v: &Value) -> Option<(i32, i32)> {
    match unwrap_value(v) {
        Value::Structure(s) => match s.fields() {
            [a, b] => match (unwrap_value(a), unwrap_value(b)) {
                (Value::I32(a), Value::I32(b)) => Some((*a, *b)),
                _ => None,
            },
            _ => None,
        },
        _ => None,
    }
}

/// The `streams` result, `a(ua{sv})`.
pub fn parse_streams(v: &Value) -> Result<Vec<StreamInfo>, String> {
    let Value::Array(items) = unwrap_value(v) else { return Err("portal streams: not an array".into()) };
    let mut out = Vec::new();
    for item in items.iter() {
        let Value::Structure(s) = unwrap_value(item) else { return Err("portal streams: not a struct".into()) };
        let [node, props] = s.fields() else { return Err("portal streams: bad struct".into()) };
        let Value::U32(node) = unwrap_value(node) else { return Err("portal streams: bad node id".into()) };
        let mut info = StreamInfo { node: *node, position: None, size: None, source_type: None };
        if let Value::Dict(d) = unwrap_value(props) {
            for (k, v) in d.iter() {
                let Value::Str(k) = unwrap_value(k) else { continue };
                match k.as_str() {
                    "position" => info.position = pair(v),
                    "size" => info.size = pair(v),
                    "source_type" => {
                        if let Value::U32(t) = unwrap_value(v) {
                            info.source_type = Some(*t);
                        }
                    }
                    _ => {}
                }
            }
        }
        out.push(info);
    }
    if out.is_empty() {
        return Err("the portal granted no stream".into());
    }
    Ok(out)
}

/// Displays as the brain sees them: one per stream, ids from 1 as on X11,
/// scale 1.0 (the portal size is in logical points).
pub fn displays_of(streams: &[StreamInfo]) -> Vec<DisplayInfo> {
    streams
        .iter()
        .enumerate()
        .map(|(i, s)| {
            let b = s.bounds();
            DisplayInfo { id: i as u32 + 1, width_pt: b[2], height_pt: b[3], scale: 1.0, origin: [b[0], b[1]] }
        })
        .collect()
}

/// Display id (from 1) to stream index.
pub fn stream_index(display: u32) -> Option<usize> {
    usize::try_from(display).ok()?.checked_sub(1)
}

/// The stream that shows global point (x, y), and the point in that stream's
/// logical coordinates (what NotifyPointerMotionAbsolute takes).
pub fn locate(streams: &[StreamInfo], x: f64, y: f64) -> Result<(u32, f64, f64), String> {
    if let [only] = streams
        && only.position.is_none()
    {
        return Ok((only.node, x, y));
    }
    for s in streams {
        let [sx, sy, w, h] = s.bounds();
        if x >= sx && y >= sy && x < sx + w && y < sy + h {
            return Ok((s.node, x - sx, y - sy));
        }
    }
    Err(format!("pointer target {x:.1},{y:.1} is outside every shared screen"))
}

/// Unicode code point to an X keysym: Latin-1 maps to itself, the rest to
/// the 0x01000000 Unicode range. Newline and tab become Return and Tab.
pub fn char_keysym(c: char) -> i32 {
    match c {
        '\n' | '\r' => 0xff0d,
        '\t' => 0xff09,
        c if (' '..='~').contains(&c) || ('\u{a0}'..='\u{ff}').contains(&c) => c as i32,
        c => 0x0100_0000 + c as i32,
    }
}

/// A key name from the line grammar (`press cmd+shift+t`) to an X keysym.
pub fn keysym(key: &str) -> Result<i32, String> {
    const NAMED: &[(&str, i32)] = &[
        ("return", 0xff0d), ("enter", 0xff0d), ("tab", 0xff09), ("escape", 0xff1b), ("esc", 0xff1b),
        ("delete", 0xff08), ("backspace", 0xff08), ("forwarddelete", 0xffff), ("space", 0x20),
        ("left", 0xff51), ("up", 0xff52), ("right", 0xff53), ("down", 0xff54), ("home", 0xff50),
        ("end", 0xff57), ("pageup", 0xff55), ("pagedown", 0xff56), ("help", 0xff6a), ("insert", 0xff63),
        ("shift", 0xffe1), ("rightshift", 0xffe2), ("control", 0xffe3), ("ctrl", 0xffe3),
        ("rightcontrol", 0xffe4), ("capslock", 0xffe5), ("option", 0xffe9), ("alt", 0xffe9),
        ("rightoption", 0xffea), ("cmd", 0xffeb), ("win", 0xffeb), ("super", 0xffeb), ("rightcmd", 0xffec),
        ("mute", 0x1008ff12), ("volumedown", 0x1008ff11), ("volumeup", 0x1008ff13),
    ];
    let k = key.to_ascii_lowercase();
    if let Some((_, s)) = NAMED.iter().find(|(n, _)| *n == k) {
        return Ok(*s);
    }
    if let Some(n) = k.strip_prefix('f').and_then(|n| n.parse::<i32>().ok())
        && (1..=24).contains(&n)
    {
        return Ok(0xffbe + n - 1);
    }
    let mut chars = k.chars();
    match (chars.next(), chars.next()) {
        (Some(c), None) if !c.is_control() => Ok(char_keysym(c)),
        _ => Err(format!("unsupported key: {key}")),
    }
}

/// One D-Bus call the RemoteDesktop session makes for a planned event.
#[derive(Debug, Clone, PartialEq)]
pub enum Notify {
    Motion { stream: u32, x: f64, y: f64 },
    Button { button: i32, pressed: bool },
    Axis { axis: u32, steps: i32 },
    Keysym { keysym: i32, pressed: bool },
    Sleep { ms: u64 },
}

fn button_code(b: &Button) -> i32 {
    match b {
        Button::Left => BTN_LEFT,
        Button::Right => BTN_RIGHT,
        Button::Middle => BTN_MIDDLE,
    }
}

/// Planned events to portal calls. Validates everything before anything is
/// posted. Scroll: positive `dy` scrolls up and positive `dx` left (as the
/// Windows client posts them); portal steps are positive down and right.
pub fn notifications(events: &[PlannedEvent], streams: &[StreamInfo]) -> Result<Vec<Notify>, String> {
    let mut out = Vec::new();
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => {
                let (stream, x, y) = locate(streams, *x, *y)?;
                out.push(Notify::Motion { stream, x, y });
            }
            PlannedEvent::MouseDown { button } => out.push(Notify::Button { button: button_code(button), pressed: true }),
            PlannedEvent::MouseUp { button } => out.push(Notify::Button { button: button_code(button), pressed: false }),
            PlannedEvent::Scroll { dx, dy } => {
                if dx.unsigned_abs() > MAX_SCROLL_STEPS as u64 || dy.unsigned_abs() > MAX_SCROLL_STEPS as u64 {
                    return Err(format!("scroll distance over {MAX_SCROLL_STEPS} steps"));
                }
                if *dy != 0 {
                    out.push(Notify::Axis { axis: 0, steps: -*dy as i32 });
                }
                if *dx != 0 {
                    out.push(Notify::Axis { axis: 1, steps: -*dx as i32 });
                }
            }
            PlannedEvent::KeyDown { key } => out.push(Notify::Keysym { keysym: keysym(key)?, pressed: true }),
            PlannedEvent::KeyUp { key } => out.push(Notify::Keysym { keysym: keysym(key)?, pressed: false }),
            PlannedEvent::Unicode { text } => {
                for c in text.chars() {
                    let keysym = char_keysym(c);
                    out.push(Notify::Keysym { keysym, pressed: true });
                    out.push(Notify::Keysym { keysym, pressed: false });
                }
            }
            PlannedEvent::Sleep { ms } => out.push(Notify::Sleep { ms: (*ms).min(MAX_SLEEP_MS) }),
        }
    }
    Ok(out)
}

/// Pixel layout of a negotiated SPA video format.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PixelOrder {
    Bgrx,
    Rgbx,
}

/// The formats we offer, best first. All are 32-bit with the alpha or pad
/// byte last, which `frame::Rgb` converts directly.
pub fn offered_formats() -> [pipewire::spa::param::video::VideoFormat; 4] {
    use pipewire::spa::param::video::VideoFormat;
    [VideoFormat::BGRx, VideoFormat::BGRA, VideoFormat::RGBx, VideoFormat::RGBA]
}

pub fn pixel_order(f: pipewire::spa::param::video::VideoFormat) -> Option<PixelOrder> {
    use pipewire::spa::param::video::VideoFormat;
    if f == VideoFormat::BGRx || f == VideoFormat::BGRA {
        Some(PixelOrder::Bgrx)
    } else if f == VideoFormat::RGBx || f == VideoFormat::RGBA {
        Some(PixelOrder::Rgbx)
    } else {
        None
    }
}

/// The pixel rect of a frame `px` pixels large that shows stream `bounds`
/// (global points), cut to `region`: `[x, y, w, h]`, or None when empty.
pub fn crop_rect(region: [f64; 4], bounds: [f64; 4], px: [u32; 2]) -> Option<[u32; 4]> {
    if bounds[2] <= 0.0 || bounds[3] <= 0.0 {
        return None;
    }
    let sx = px[0] as f64 / bounds[2];
    let sy = px[1] as f64 / bounds[3];
    let x0 = (((region[0] - bounds[0]) * sx).floor().max(0.0) as u32).min(px[0]);
    let y0 = (((region[1] - bounds[1]) * sy).floor().max(0.0) as u32).min(px[1]);
    let x1 = (((region[0] + region[2] - bounds[0]) * sx).ceil().max(0.0) as u32).min(px[0]);
    let y1 = (((region[1] + region[3] - bounds[1]) * sy).ceil().max(0.0) as u32).min(px[1]);
    (x1 > x0 && y1 > y0).then_some([x0, y0, x1 - x0, y1 - y0])
}

/// Rounding slack, in points, between a frame and a window size.
pub const SIZE_SLACK: f64 = 2.0;
/// Largest width and height a server-side decoration may add to a window
/// stream: KWin 6 streams a window with its title bar (a 320x200 GTK window
/// streams as 320x228), which the client's AT-SPI extents leave out.
pub const MAX_DECORATION: [f64; 2] = [16.0, 48.0];

/// The sizes, in points, a target's showing top-level window may stream as:
/// its AT-SPI extents, and the union of its children's extents. GTK on
/// Wayland counts its client-side shadow in the extents (a 320x200 window
/// reads 372x289). GNOME 50 streams the window with the shadow (its crop is
/// 372x289); a compositor that cuts the shadow away streams about the
/// children's union. `roots` are top-levels read at 1 pixel per point.
pub fn window_sizes(roots: &[AxNode]) -> Vec<[f64; 2]> {
    let mut out = Vec::new();
    for r in roots {
        if r.rect[2] > 0 && r.rect[3] > 0 {
            out.push([r.rect[2] as f64, r.rect[3] as f64]);
        }
        let kids: Vec<[i64; 4]> = r.children.iter().map(|c| c.rect).filter(|c| c[2] > 0 && c[3] > 0).collect();
        if !kids.is_empty() {
            let x0 = kids.iter().map(|c| c[0]).min().unwrap_or(0);
            let y0 = kids.iter().map(|c| c[1]).min().unwrap_or(0);
            let x1 = kids.iter().map(|c| c[0] + c[2]).max().unwrap_or(0);
            let y1 = kids.iter().map(|c| c[1] + c[3]).max().unwrap_or(0);
            out.push([(x1 - x0) as f64, (y1 - y0) as f64]);
        }
    }
    out
}

/// The size in points of a picture `px` pixels large, cut by the producer's
/// crop from a `buffer`-sized frame. The scale is the buffer's pixels over
/// the portal's logical stream size (GNOME's size is the whole buffer, not
/// the cropped window); 1 point per pixel when the portal gives no size.
pub fn frame_points(stream: &StreamInfo, buffer: [u32; 2], px: [u32; 2]) -> [f64; 2] {
    match stream.size {
        Some((w, h)) if w > 0 && h > 0 && buffer[0] > 0 && buffer[1] > 0 => {
            // One scale for both edges (the larger, so rounding never shrinks it).
            let scale = (buffer[0] as f64 / w as f64).max(buffer[1] as f64 / h as f64);
            [px[0] as f64 / scale, px[1] as f64 / scale]
        }
        _ => [px[0] as f64, px[1] as f64],
    }
}

/// Whether a frame of `frame` points can show a window of `window` points:
/// the same size within [`SIZE_SLACK`], or larger by at most a server-side
/// decoration ([`MAX_DECORATION`]).
pub fn window_matches(frame: [f64; 2], window: [f64; 2]) -> bool {
    let dw = frame[0] - window[0];
    let dh = frame[1] - window[1];
    (-SIZE_SLACK..=MAX_DECORATION[0] + SIZE_SLACK).contains(&dw)
        && (-SIZE_SLACK..=MAX_DECORATION[1] + SIZE_SLACK).contains(&dh)
}

/// Ok when one of the target's top-levels (`roots`) matches a picture of
/// `frame` points.
pub fn check_window_size(name: &str, frame: [f64; 2], roots: &[AxNode]) -> Result<(), String> {
    let sizes = window_sizes(roots);
    if sizes.is_empty() {
        return Err(format!(
            "{name} shows no window that accessibility (AT-SPI) can see, so the picked window cannot be checked"
        ));
    }
    if sizes.iter().any(|s| window_matches(frame, *s)) {
        return Ok(());
    }
    let seen: Vec<String> = sizes.iter().map(|s| format!("{}x{}", s[0], s[1])).collect();
    Err(format!(
        "the picked window ({}x{}) is not a window of {name} (its windows: {}): pick the window of {name}",
        frame[0].round(),
        frame[1].round(),
        seen.join(", ")
    ))
}

/// The AT-SPI [`WindowCheck`]: reads the target's showing top-levels on a
/// connection of its own and matches their sizes with the frame
/// ([`check_window_size`]). Err when AT-SPI is not reachable.
pub fn atspi_window_check(target: TargetBinding, name: &str) -> Result<WindowCheck, String> {
    use freefall_client_core::backend::Accessibility;
    let mut ax = crate::atspi_bus::AtspiBackend::connect()?;
    let name = name.to_string();
    Ok(Box::new(move |_stream, points| {
        // 1 pixel per point at origin 0,0: rects come back as AT-SPI extents.
        let roots = ax.tree(target, [0.0, 0.0, 1.0, 1.0], [1, 1])?;
        check_window_size(&name, points, &roots)
    }))
}

fn token_path(name: &str) -> Option<PathBuf> {
    let base = std::env::var_os("XDG_STATE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/state")))?;
    Some(base.join("freefall").join(name))
}

fn load_token(name: &str) -> Option<String> {
    let t = std::fs::read_to_string(token_path(name)?).ok()?;
    let t = t.trim().to_string();
    (!t.is_empty()).then_some(t)
}

fn save_token(name: &str, token: &str) {
    let Some(path) = token_path(name) else { return };
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    // The token restores a screen grant: readable by the user only.
    use std::os::unix::fs::OpenOptionsExt;
    let file = std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&path);
    if let Ok(mut f) = file {
        use std::io::Write;
        let _ = f.write_all(token.as_bytes());
    }
}

const CAPTURE_TOKEN: &str = "portal-token";
const REMOTE_TOKEN: &str = "portal-remote-desktop-token";

// ---------------------------------------------------------------------------
// D-Bus: requests and sessions.
// ---------------------------------------------------------------------------

type Results = HashMap<String, OwnedValue>;

struct Portal {
    conn: Connection,
    sender: String,
    counter: u32,
}

impl Portal {
    fn connect() -> Result<Portal, String> {
        let conn = Connection::session().map_err(|e| format!("no D-Bus session bus (is this a desktop session?): {e}"))?;
        let sender = conn.unique_name().map(|n| n.to_string()).ok_or("D-Bus connection has no unique name")?;
        Ok(Portal { conn, sender, counter: 0 })
    }

    fn token(&mut self) -> String {
        self.counter += 1;
        format!("freefall_{}_{}", std::process::id(), self.counter)
    }

    fn property(&self, interface: &str, name: &str) -> Result<OwnedValue, String> {
        let reply = self
            .conn
            .call_method(Some(DEST), PATH, Some(PROPERTIES), "Get", &(interface, name))
            .map_err(|e| portal_error(interface, &e.to_string()))?;
        reply.body().deserialize::<OwnedValue>().map_err(|e| portal_error(interface, &e.to_string()))
    }

    fn u32_property(&self, interface: &str, name: &str) -> Result<u32, String> {
        let v = self.property(interface, name)?;
        match unwrap_value(&v) {
            Value::U32(n) => Ok(*n),
            other => Err(format!("{interface}.{name}: unexpected value {other:?}")),
        }
    }

    /// One portal request: subscribe to the Response first, make the call,
    /// then wait for the user's answer.
    fn request(
        &mut self,
        what: &str,
        call: impl FnOnce(&Connection, &str) -> zbus::Result<Message>,
    ) -> Result<Results, String> {
        let token = self.token();
        let path = request_path(&self.sender, &token);
        let mut responses = subscribe(&self.conn, &path).map_err(|e| format!("{what}: {e}"))?;
        let reply = call(&self.conn, &token).map_err(|e| portal_error(what, &e.to_string()))?;
        let handle: zbus::zvariant::OwnedObjectPath =
            reply.body().deserialize().map_err(|e| format!("{what}: bad reply: {e}"))?;
        if handle.as_str() != path {
            // A portal older than 0.9 picks its own path: follow it (a very
            // fast answer could be missed there, which the timeout reports).
            responses = subscribe(&self.conn, handle.as_str()).map_err(|e| format!("{what}: {e}"))?;
        }
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let _ = tx.send(responses.next());
        });
        let msg = match rx.recv_timeout(RESPONSE_TIMEOUT) {
            Ok(Some(Ok(m))) => m,
            Ok(Some(Err(e))) => return Err(format!("{what}: {e}")),
            Ok(None) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err(format!("{what}: the portal closed the request"));
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                let _ = self.conn.call_method(Some(DEST), handle.as_str(), Some(REQUEST), "Close", &());
                return Err(format!("{what}: no answer from the portal dialog in {} s", RESPONSE_TIMEOUT.as_secs()));
            }
        };
        let (code, results): (u32, Results) = msg.body().deserialize().map_err(|e| format!("{what}: bad response: {e}"))?;
        response_error(code, what)?;
        Ok(results)
    }

    fn create_session(&mut self, interface: &'static str) -> Result<String, String> {
        let session_token = self.token();
        let results = self.request(&format!("{interface}.CreateSession"), |conn, token| {
            let opts = create_session_options(token, &session_token);
            conn.call_method(Some(DEST), PATH, Some(interface), "CreateSession", &(to_dict(&opts),))
        })?;
        let handle = results.get("session_handle").ok_or("CreateSession: no session_handle in the answer")?;
        match unwrap_value(handle) {
            Value::Str(s) => Ok(s.to_string()),
            Value::ObjectPath(p) => Ok(p.to_string()),
            other => Err(format!("CreateSession: bad session_handle {other:?}")),
        }
    }

    fn screencast_caps(&self) -> Result<ScreenCastCaps, String> {
        let version = self.u32_property(SCREENCAST, "version")?;
        let source_types = self.u32_property(SCREENCAST, "AvailableSourceTypes")?;
        let cursor_modes = if version >= 2 { self.u32_property(SCREENCAST, "AvailableCursorModes").unwrap_or(0) } else { 0 };
        Ok(ScreenCastCaps { version, source_types, cursor_modes })
    }

    fn select_sources(&mut self, session: &str, opts: impl Fn(&str) -> Options) -> Result<(), String> {
        let session = path_of(session)?;
        self.request("ScreenCast.SelectSources", |conn, token| {
            conn.call_method(Some(DEST), PATH, Some(SCREENCAST), "SelectSources", &(&session, to_dict(&opts(token))))
        })?;
        Ok(())
    }

    fn start(&mut self, interface: &'static str, session: &str) -> Result<Results, String> {
        let session = path_of(session)?;
        self.request(&format!("{interface}.Start"), |conn, token| {
            let opts: Options = vec![("handle_token", Opt::Str(token.into()))];
            conn.call_method(Some(DEST), PATH, Some(interface), "Start", &(&session, "", to_dict(&opts)))
        })
    }

    fn open_pipewire_remote(&self, session: &str) -> Result<StdOwnedFd, String> {
        let session = path_of(session)?;
        let opts: HashMap<&str, Value> = HashMap::new();
        let reply = self
            .conn
            .call_method(Some(DEST), PATH, Some(SCREENCAST), "OpenPipeWireRemote", &(&session, opts))
            .map_err(|e| portal_error(SCREENCAST, &e.to_string()))?;
        let fd: OwnedFd = reply.body().deserialize().map_err(|e| format!("OpenPipeWireRemote: {e}"))?;
        Ok(fd.into())
    }

    fn close_session(&self, session: &str) {
        let _ = self.conn.call_method(Some(DEST), session, Some(SESSION), "Close", &());
    }
}

fn subscribe(conn: &Connection, path: &str) -> zbus::Result<MessageIterator> {
    let rule = MatchRule::builder()
        .msg_type(MessageType::Signal)
        .interface(REQUEST)?
        .member("Response")?
        .path(path.to_string())?
        .build();
    MessageIterator::for_match_rule(rule, conn, Some(8))
}

fn path_of(s: &str) -> Result<ObjectPath<'static>, String> {
    ObjectPath::try_from(s.to_string()).map_err(|e| format!("bad session handle {s}: {e}"))
}

fn streams_of(results: &Results) -> Result<Vec<StreamInfo>, String> {
    parse_streams(results.get("streams").ok_or("the portal granted no stream")?)
}

fn restore_token_of(results: &Results) -> Option<String> {
    match unwrap_value(results.get("restore_token")?) {
        Value::Str(s) => Some(s.to_string()),
        _ => None,
    }
}

// ---------------------------------------------------------------------------
// PipeWire: one thread receives every stream, keeps the latest frame.
// ---------------------------------------------------------------------------

/// The latest frame of one stream, pixels copied out of the PipeWire buffer.
#[derive(Debug, Clone)]
struct RawFrame {
    /// The picture, after the producer's crop.
    width: u32,
    height: u32,
    /// The whole buffer the picture was cut from.
    buffer: [u32; 2],
    stride: usize,
    order: PixelOrder,
    data: Vec<u8>,
}

type Slot = Arc<Mutex<Option<RawFrame>>>;

struct PipeWireThread {
    quit: pipewire::channel::Sender<()>,
    handle: Option<thread::JoinHandle<()>>,
}

impl Drop for PipeWireThread {
    fn drop(&mut self) {
        let _ = self.quit.send(());
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

/// Asks the producer for the video-crop metadata on each buffer.
fn crop_meta_pod() -> Result<Vec<u8>, String> {
    use pipewire::spa;
    use spa::pod::{Object, Property, PropertyFlags, Value as PodValue};
    use spa::utils::{Id, SpaTypes};
    let prop = |key: u32, value: PodValue| Property { key, flags: PropertyFlags::empty(), value };
    let obj = Object {
        type_: SpaTypes::ObjectParamMeta.as_raw(),
        id: spa::param::ParamType::Meta.as_raw(),
        properties: vec![
            prop(spa::sys::SPA_PARAM_META_type, PodValue::Id(Id(spa::sys::SPA_META_VideoCrop))),
            prop(spa::sys::SPA_PARAM_META_size, PodValue::Int(std::mem::size_of::<spa::sys::spa_meta_region>() as i32)),
        ],
    };
    spa::pod::serialize::PodSerializer::serialize(std::io::Cursor::new(Vec::new()), &PodValue::Object(obj))
        .map(|(c, _)| c.into_inner())
        .map_err(|e| format!("PipeWire meta: {e:?}"))
}

fn format_pod(size: Option<(i32, i32)>) -> Result<Vec<u8>, String> {
    use pipewire::spa;
    use spa::param::format::{FormatProperties, MediaSubtype, MediaType};
    use spa::pod::{ChoiceValue, Object, Property, PropertyFlags, Value as PodValue};
    use spa::utils::{Choice, ChoiceEnum, ChoiceFlags, Fraction, Id, Rectangle, SpaTypes};

    let (w, h) = size.map(|(w, h)| (w.max(1) as u32, h.max(1) as u32)).unwrap_or((1920, 1080));
    let formats = offered_formats();
    let prop = |key: FormatProperties, value: PodValue| Property { key: key.as_raw(), flags: PropertyFlags::empty(), value };
    let obj = Object {
        type_: SpaTypes::ObjectParamFormat.as_raw(),
        id: spa::param::ParamType::EnumFormat.as_raw(),
        properties: vec![
            prop(FormatProperties::MediaType, PodValue::Id(Id(MediaType::Video.as_raw()))),
            prop(FormatProperties::MediaSubtype, PodValue::Id(Id(MediaSubtype::Raw.as_raw()))),
            prop(
                FormatProperties::VideoFormat,
                PodValue::Choice(ChoiceValue::Id(Choice(
                    ChoiceFlags::empty(),
                    ChoiceEnum::Enum {
                        default: Id(formats[0].as_raw()),
                        alternatives: formats.iter().map(|f| Id(f.as_raw())).collect(),
                    },
                ))),
            ),
            prop(
                FormatProperties::VideoSize,
                PodValue::Choice(ChoiceValue::Rectangle(Choice(
                    ChoiceFlags::empty(),
                    ChoiceEnum::Range {
                        default: Rectangle { width: w, height: h },
                        min: Rectangle { width: 1, height: 1 },
                        max: Rectangle { width: 16384, height: 16384 },
                    },
                ))),
            ),
            prop(
                FormatProperties::VideoFramerate,
                PodValue::Choice(ChoiceValue::Fraction(Choice(
                    ChoiceFlags::empty(),
                    ChoiceEnum::Range {
                        default: Fraction { num: 30, denom: 1 },
                        min: Fraction { num: 0, denom: 1 },
                        max: Fraction { num: 240, denom: 1 },
                    },
                ))),
            ),
        ],
    };
    spa::pod::serialize::PodSerializer::serialize(std::io::Cursor::new(Vec::new()), &PodValue::Object(obj))
        .map(|(c, _)| c.into_inner())
        .map_err(|e| format!("PipeWire format: {e:?}"))
}

/// The `[x, y, w, h]` of a `w` x `h` frame that holds the picture: the
/// producer's video crop when it gives a valid one inside the frame, else
/// the whole frame. GNOME streams a window inside a larger buffer (on a
/// headless monitor, the size of the monitor) and marks the window with a
/// crop; without it the window is a small picture on black.
pub fn crop_region(w: u32, h: u32, crop: Option<[i32; 4]>) -> [u32; 4] {
    let full = [0, 0, w, h];
    let Some([x, y, cw, ch]) = crop else { return full };
    let (Ok(x), Ok(y), Ok(cw), Ok(ch)) = (u32::try_from(x), u32::try_from(y), u32::try_from(cw), u32::try_from(ch)) else {
        return full;
    };
    if cw == 0 || ch == 0 || x.checked_add(cw).is_none_or(|r| r > w) || y.checked_add(ch).is_none_or(|b| b > h) {
        return full;
    }
    [x, y, cw, ch]
}

/// Bytes a frame of `w` x `h` 32-bit pixels at `stride` spans.
pub fn frame_bytes(w: usize, h: usize, stride: usize) -> Option<usize> {
    if w == 0 || h == 0 || stride < w.checked_mul(4)? {
        return None;
    }
    stride.checked_mul(h - 1)?.checked_add(w * 4)
}

const PROT_READ: c_int = 1;
const MAP_SHARED: c_int = 1;

unsafe extern "C" {
    fn mmap(addr: *mut c_void, len: usize, prot: c_int, flags: c_int, fd: c_int, offset: c_long) -> *mut c_void;
    fn munmap(addr: *mut c_void, len: usize) -> c_int;
}

/// Copy `len` bytes at byte `start` out of an fd-backed buffer (memfd or
/// DMA-BUF), mapped read-only just for the copy. Refuses a range past the
/// end of the file, so a short buffer is skipped instead of faulting.
pub fn copy_from_fd(fd: RawFd, start: usize, len: usize) -> Option<Vec<u8>> {
    let end = start.checked_add(len)?;
    if fd < 0 || len == 0 {
        return None;
    }
    let file_len = std::fs::metadata(format!("/proc/self/fd/{fd}")).ok()?.len();
    if (end as u64) > file_len {
        return None;
    }
    // SAFETY: a fresh read-only shared mapping of `end` bytes at offset 0,
    // which the file covers; unmapped before returning.
    unsafe {
        let ptr = mmap(std::ptr::null_mut(), end, PROT_READ, MAP_SHARED, fd, 0);
        if ptr as isize == -1 || ptr.is_null() {
            return None;
        }
        let out = std::slice::from_raw_parts((ptr as *const u8).add(start), len).to_vec();
        munmap(ptr, end);
        Some(out)
    }
}

struct StreamState {
    slot: Slot,
    info: pipewire::spa::param::video::VideoInfoRaw,
    order: Option<PixelOrder>,
}

fn run_pipewire(
    fd: StdOwnedFd,
    streams: Vec<(StreamInfo, Slot)>,
    ready: mpsc::Sender<Result<(), String>>,
    quit_rx: pipewire::channel::Receiver<()>,
) {
    use pipewire as pw;
    use pw::spa;

    let fail = |e: String| {
        let _ = ready.send(Err(e));
    };
    pw::init();
    let mainloop = match pw::main_loop::MainLoopRc::new(None) {
        Ok(l) => l,
        Err(e) => return fail(format!("PipeWire main loop: {e}")),
    };
    let context = match pw::context::ContextRc::new(&mainloop, None) {
        Ok(c) => c,
        Err(e) => return fail(format!("PipeWire context: {e}")),
    };
    let core = match context.connect_fd_rc(fd, None) {
        Ok(c) => c,
        Err(e) => return fail(format!("PipeWire connect to the portal remote: {e}")),
    };
    let ml = mainloop.clone();
    let _quit = quit_rx.attach(mainloop.loop_(), move |()| ml.quit());

    let mut keep = Vec::new();
    for (info, slot) in streams {
        let props = pw::properties::properties! {
            *pw::keys::MEDIA_TYPE => "Video",
            *pw::keys::MEDIA_CATEGORY => "Capture",
            *pw::keys::MEDIA_ROLE => "Screen",
        };
        let stream = match pw::stream::StreamBox::new(&core, "freefall-screencast", props) {
            Ok(s) => s,
            Err(e) => return fail(format!("PipeWire stream: {e}")),
        };
        let state = StreamState { slot, info: Default::default(), order: None };
        let listener = stream
            .add_local_listener_with_user_data(state)
            .param_changed(|stream, st, id, param| {
                let Some(param) = param else { return };
                if id != spa::param::ParamType::Format.as_raw() {
                    return;
                }
                let Ok((media_type, media_subtype)) = spa::param::format_utils::parse_format(param) else { return };
                if media_type != spa::param::format::MediaType::Video || media_subtype != spa::param::format::MediaSubtype::Raw {
                    return;
                }
                if st.info.parse(param).is_ok() {
                    st.order = pixel_order(st.info.format());
                }
                // Ask for the crop now that the format is fixed (GNOME marks
                // a window inside a larger buffer with it).
                if let Ok(meta) = crop_meta_pod()
                    && let Some(pod) = spa::pod::Pod::from_bytes(&meta)
                {
                    let _ = stream.update_params(&mut [pod]);
                }
            })
            .process(|stream, st| {
                let Some(mut buffer) = stream.dequeue_buffer() else { return };
                let Some(order) = st.order else { return };
                let crop = buffer.find_meta::<spa::buffer::meta::MetaVideoCrop>().and_then(|m| {
                    let r = m.meta_region();
                    let (p, s) = (r.position(), r.size());
                    r.is_valid().then_some([p.x, p.y, s.width as i32, s.height as i32])
                });
                let size = st.info.size();
                let datas = buffer.datas_mut();
                let Some(d) = datas.first_mut() else { return };
                let chunk = d.chunk();
                if chunk.flags().contains(spa::buffer::ChunkFlags::CORRUPTED) {
                    return;
                }
                let (w, h) = (size.width as usize, size.height as usize);
                let stride = if chunk.stride() > 0 { chunk.stride() as usize } else { w * 4 };
                let Some(need) = frame_bytes(w, h, stride) else { return };
                let offset = chunk.offset() as usize;
                let (fd, mapoffset, maxsize) = (d.as_raw().fd, d.as_raw().mapoffset, d.as_raw().maxsize as usize);
                let len = if chunk.size() > 0 { chunk.size() as usize } else { maxsize.saturating_sub(offset) };
                if len < need {
                    return;
                }
                let pixels = if d.type_() == spa::buffer::DataType::MemPtr {
                    d.data().and_then(|b| b.get(offset..offset.checked_add(need)?)).map(|p| p.to_vec())
                } else if d.type_() == spa::buffer::DataType::MemFd || d.type_() == spa::buffer::DataType::DmaBuf {
                    copy_from_fd(fd as RawFd, mapoffset as usize + offset, need)
                } else {
                    None
                };
                let Some(pixels) = pixels else { return };
                let [cx, cy, cw, ch] = crop_region(size.width, size.height, crop);
                let start = cy as usize * stride + cx as usize * 4;
                let Some(pixels) = frame_bytes(cw as usize, ch as usize, stride)
                    .and_then(|n| pixels.get(start..start.checked_add(n)?))
                    .map(|p| p.to_vec())
                else {
                    return;
                };
                let frame = RawFrame { width: cw, height: ch, buffer: [size.width, size.height], stride, order, data: pixels };
                if let Ok(mut slot) = st.slot.lock() {
                    *slot = Some(frame);
                }
            })
            .register();
        let listener = match listener {
            Ok(l) => l,
            Err(e) => return fail(format!("PipeWire listener: {e}")),
        };
        let pod = match format_pod(info.size) {
            Ok(p) => p,
            Err(e) => return fail(e),
        };
        let Some(pod) = spa::pod::Pod::from_bytes(&pod) else { return fail("PipeWire format pod".into()) };
        // No MAP_BUFFERS: PipeWire maps a buffer with the protection its
        // flags give, and some producers (xdg-desktop-portal-wlr) leave out
        // READABLE, so that mapping cannot be read. `copy_from_fd` maps
        // fd-backed buffers read-only itself.
        let flags = pw::stream::StreamFlags::AUTOCONNECT;
        if let Err(e) = stream.connect(spa::utils::Direction::Input, Some(info.node), flags, &mut [pod]) {
            return fail(format!("PipeWire connect to node {}: {e}", info.node));
        }
        keep.push((stream, listener));
    }
    let _ = ready.send(Ok(()));
    mainloop.run();
    drop(keep);
}

// ---------------------------------------------------------------------------
// PortalCapture
// ---------------------------------------------------------------------------

/// Private mode: the target, and the check that the stream shows its window.
struct Private {
    target: TargetBinding,
    check: WindowCheck,
    /// The stream as the portal granted it (KDE gives no size; the size
    /// `open` fills in from the first frame is not the portal's).
    granted: Option<StreamInfo>,
    /// Frame size and time of the last check that passed.
    checked: Option<([u32; 2], Instant)>,
    /// Set by the first failed check; the stream is then refused for good.
    failed: Option<String>,
}

impl Private {
    /// Check `stream` against a frame of `px` pixels when the size changed or
    /// [`RECHECK_EVERY`] passed. The first failure latches.
    fn verify(&mut self, raw: &RawFrame) -> Result<(), String> {
        let Some(stream) = &self.granted else { return Err("Private mode: no window stream".into()) };
        let px = [raw.width, raw.height];
        if let Some(why) = &self.failed {
            return Err(why.clone());
        }
        if let Some((size, at)) = self.checked
            && size == px
            && at.elapsed() < RECHECK_EVERY
        {
            return Ok(());
        }
        match (self.check)(stream, frame_points(stream, raw.buffer, px)) {
            Ok(()) => {
                self.checked = Some((px, Instant::now()));
                Ok(())
            }
            Err(e) => {
                let why = format!("Private mode stopped, no frame was sent: {e}");
                self.failed = Some(why.clone());
                self.checked = None;
                Err(why)
            }
        }
    }

    fn trusted(&self) -> bool {
        self.failed.is_none() && self.checked.is_some()
    }
}

pub struct PortalCapture {
    portal: Portal,
    session: String,
    streams: Vec<StreamInfo>,
    slots: Vec<Slot>,
    private: Option<Private>,
    _pipewire: PipeWireThread,
}

impl PortalCapture {
    /// Full screen: ask the user for one or more monitors in the portal
    /// dialog (once; a restore token keeps the grant), then start receiving
    /// frames. Freefall's own windows can appear in these frames
    /// ([`OWN_WINDOWS_NOTICE`]).
    pub fn start() -> Result<PortalCapture, String> {
        eprintln!("note: {OWN_WINDOWS_NOTICE}");
        Self::open(None)
    }

    /// Private mode: ask the user for the window of `name`, then prove with
    /// `check` that the stream shows a window of `target` before the first
    /// frame is used. `None` (no check possible on this desktop) refuses
    /// before the dialog opens ([`NO_WINDOW_CHECK`]). A failed check closes
    /// the session and returns the reason.
    pub fn start_private(target: TargetBinding, name: &str, check: Option<WindowCheck>) -> Result<PortalCapture, String> {
        let check = check.ok_or(NO_WINDOW_CHECK)?;
        let private = Private { target, check, granted: None, checked: None, failed: None };
        let mut cap = Self::open(Some((name, private)))?;
        let raw = cap.latest(0)?;
        cap.private.as_mut().ok_or("Private mode: no state")?.verify(&raw)?;
        Ok(cap)
    }

    fn open(private: Option<(&str, Private)>) -> Result<PortalCapture, String> {
        let is_private = private.is_some();
        let mut portal = Portal::connect()?;
        let caps = portal.screencast_caps()?;
        let wanted = if is_private { SOURCE_WINDOW } else { SOURCE_MONITOR };
        if caps.source_types & wanted == 0 {
            let kind = if is_private { "window" } else { "monitor" };
            return Err(format!(
                "this desktop's ScreenCast portal cannot share a {kind} (AvailableSourceTypes {})",
                caps.source_types
            ));
        }
        let (name, mut private) = match private {
            Some((n, p)) => (Some(n), Some(p)),
            None => (None, None),
        };
        let session = portal.create_session(SCREENCAST)?;
        let started = (|| {
            if let Some(name) = name {
                // Name the target before any dialog can open.
                eprintln!("{}", pick_notice(name));
            }
            let restore = if is_private { None } else { load_token(CAPTURE_TOKEN) };
            portal.select_sources(&session, |token| select_sources_options(token, is_private, caps, restore.as_deref()))?;
            let results = portal.start(SCREENCAST, &session)?;
            if !is_private && let Some(t) = restore_token_of(&results) {
                save_token(CAPTURE_TOKEN, &t);
            }
            let mut streams = streams_of(&results)?;
            if let Some(p) = private.as_mut() {
                let [only] = &streams[..] else {
                    return Err(format!("Private mode wants one window; the portal granted {} streams", streams.len()));
                };
                p.granted = Some(only.clone());
            }
            let fd = portal.open_pipewire_remote(&session)?;
            let slots: Vec<Slot> = streams.iter().map(|_| Arc::new(Mutex::new(None))).collect();
            let pw = spawn_pipewire(fd, streams.iter().cloned().zip(slots.iter().cloned()).collect())?;
            // KDE gives a window stream no size: without one the display is
            // 0 x 0 and every capture region is empty. GNOME gives the size of
            // the whole buffer, from which the first frame's crop cuts the
            // window. Either way the display is the picture: use the first
            // frame's size in points.
            for (s, slot) in streams.iter_mut().zip(&slots) {
                let no_size = s.size.is_none_or(|(w, h)| w <= 0 || h <= 0);
                if (no_size || is_private)
                    && let Ok(f) = first_frame(slot)
                    && (no_size || [f.width, f.height] != f.buffer)
                {
                    let [w, h] = frame_points(s, f.buffer, [f.width, f.height]);
                    s.size = Some((w.round() as i32, h.round() as i32));
                }
            }
            Ok::<_, String>((streams, slots, pw))
        })();
        match started {
            Ok((streams, slots, pw)) => Ok(PortalCapture { portal, session, streams, slots, private, _pipewire: pw }),
            Err(e) => {
                portal.close_session(&session);
                Err(e)
            }
        }
    }

    pub fn streams(&self) -> &[StreamInfo] {
        &self.streams
    }

    fn latest(&self, display: usize) -> Result<RawFrame, String> {
        first_frame(self.slots.get(display).ok_or_else(|| format!("no display {display}"))?)
    }
}

/// The latest frame of a slot, waiting up to [`FIRST_FRAME_TIMEOUT`] for the first.
fn first_frame(slot: &Slot) -> Result<RawFrame, String> {
    let deadline = Instant::now() + FIRST_FRAME_TIMEOUT;
    loop {
        if let Some(f) = slot.lock().map_err(|_| "frame lock poisoned")?.clone() {
            return Ok(f);
        }
        if Instant::now() >= deadline {
            return Err("no frame from the screen cast stream yet".into());
        }
        thread::sleep(Duration::from_millis(20));
    }
}

fn spawn_pipewire(fd: StdOwnedFd, streams: Vec<(StreamInfo, Slot)>) -> Result<PipeWireThread, String> {
    let (ready_tx, ready_rx) = mpsc::channel();
    let (quit, quit_rx) = pipewire::channel::channel();
    let handle = thread::Builder::new()
        .name("freefall-pipewire".into())
        .spawn(move || run_pipewire(fd, streams, ready_tx, quit_rx))
        .map_err(|e| format!("PipeWire thread: {e}"))?;
    let t = PipeWireThread { quit, handle: Some(handle) };
    match ready_rx.recv_timeout(Duration::from_secs(10)) {
        Ok(Ok(())) => Ok(t),
        Ok(Err(e)) => Err(e),
        Err(_) => Err("PipeWire did not start".into()),
    }
}

impl Drop for PortalCapture {
    fn drop(&mut self) {
        self.portal.close_session(&self.session);
    }
}

impl Capture for PortalCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        displays_of(&self.streams)
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        self.streams.get(stream_index(display)?).map(StreamInfo::bounds)
    }

    /// Wayland gives no global window list. A Private window stream whose
    /// last check passed reports its one window, owned by the target, so
    /// Private-mode planning has a window to keep. Full screen, or a stream
    /// whose check failed, reports none (and Private planning then refuses).
    fn windows(&self) -> Vec<WindowInfo> {
        match &self.private {
            Some(p) if p.trusted() => self
                .streams
                .iter()
                .map(|s| WindowInfo { owner: p.target, rect: s.bounds(), on_screen: true })
                .collect(),
            _ => Vec::new(),
        }
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let index = stream_index(display).ok_or_else(|| format!("no display {display}"))?;
        let stream = self.streams.get(index).ok_or_else(|| format!("no display {display}"))?;
        let bounds = stream.bounds();
        let raw = self.latest(index)?;
        // Private mode: the frame about to be encoded is the target's window,
        // or nothing is sent.
        let owner = match self.private.as_mut() {
            Some(p) => {
                p.verify(&raw)?;
                Some(p.target)
            }
            None => None,
        };
        // A stream without a size property shows its frame at 1 point per pixel.
        let bounds = if bounds[2] > 0.0 && bounds[3] > 0.0 {
            bounds
        } else {
            [bounds[0], bounds[1], raw.width as f64, raw.height as f64]
        };
        let [x, y, w, h] =
            crop_rect(plan.region, bounds, [raw.width, raw.height]).ok_or("capture region is outside the shared screen")?;
        let start = y as usize * raw.stride + x as usize * 4;
        let src = raw.data.get(start..).ok_or("short frame")?;
        let mut img = match raw.order {
            PixelOrder::Bgrx => Rgb::from_bgrx(w, h, raw.stride, src)?,
            PixelOrder::Rgbx => Rgb::from_rgbx(w, h, raw.stride, src)?,
        };
        if let Some(keep) = &plan.keep {
            img.mask(&to_pixels(keep, plan.region, [w, h]));
        }
        let img = img.fit(MAX_EDGE);
        Ok(Frame { jpeg: img.jpeg(JPEG_QUALITY)?, width: img.width, height: img.height, owner })
    }
}

// ---------------------------------------------------------------------------
// PortalInput
// ---------------------------------------------------------------------------

pub struct PortalInput {
    portal: Portal,
    session: String,
    streams: Vec<StreamInfo>,
}

impl PortalInput {
    /// Open a RemoteDesktop session for keyboard and pointer. The portal asks
    /// the user once; the grant is kept with a restore token.
    pub fn connect() -> Result<PortalInput, String> {
        let mut portal = Portal::connect()?;
        let version = portal.u32_property(REMOTE_DESKTOP, "version")?;
        let available = portal.u32_property(REMOTE_DESKTOP, "AvailableDeviceTypes")?;
        if available & (DEVICE_KEYBOARD | DEVICE_POINTER) != DEVICE_KEYBOARD | DEVICE_POINTER {
            return Err(format!(
                "the RemoteDesktop portal offers no keyboard and pointer (AvailableDeviceTypes {available})"
            ));
        }
        let caps = portal.screencast_caps()?;
        let session = portal.create_session(REMOTE_DESKTOP)?;
        let started = (|| {
            let restore = load_token(REMOTE_TOKEN);
            let s = path_of(&session)?;
            portal.request("RemoteDesktop.SelectDevices", |conn, token| {
                let opts = select_devices_options(token, version, available, restore.as_deref());
                conn.call_method(Some(DEST), PATH, Some(REMOTE_DESKTOP), "SelectDevices", &(&s, to_dict(&opts)))
            })?;
            // A monitor source gives NotifyPointerMotionAbsolute its stream.
            // The RemoteDesktop session persists the grant, not ScreenCast.
            let sc = ScreenCastCaps { version: caps.version.min(3), cursor_modes: 0, ..caps };
            portal.select_sources(&session, |token| select_sources_options(token, false, sc, None))?;
            let results = portal.start(REMOTE_DESKTOP, &session)?;
            if let Some(t) = restore_token_of(&results) {
                save_token(REMOTE_TOKEN, &t);
            }
            streams_of(&results)
        })();
        match started {
            Ok(streams) => Ok(PortalInput { portal, session, streams }),
            Err(e) => {
                portal.close_session(&session);
                Err(e)
            }
        }
    }

    pub fn streams(&self) -> &[StreamInfo] {
        &self.streams
    }

    fn notify(&self, n: &Notify) -> Result<(), String> {
        let s = path_of(&self.session)?;
        let opts: HashMap<&str, Value> = HashMap::new();
        let c = &self.portal.conn;
        let (method, r) = match *n {
            Notify::Motion { stream, x, y } => {
                let m = "NotifyPointerMotionAbsolute";
                (m, c.call_method(Some(DEST), PATH, Some(REMOTE_DESKTOP), m, &(&s, opts, stream, x, y)))
            }
            Notify::Button { button, pressed } => {
                let m = "NotifyPointerButton";
                (m, c.call_method(Some(DEST), PATH, Some(REMOTE_DESKTOP), m, &(&s, opts, button, pressed as u32)))
            }
            Notify::Axis { axis, steps } => {
                let m = "NotifyPointerAxisDiscrete";
                (m, c.call_method(Some(DEST), PATH, Some(REMOTE_DESKTOP), m, &(&s, opts, axis, steps)))
            }
            Notify::Keysym { keysym, pressed } => {
                let m = "NotifyKeyboardKeysym";
                (m, c.call_method(Some(DEST), PATH, Some(REMOTE_DESKTOP), m, &(&s, opts, keysym, pressed as u32)))
            }
            Notify::Sleep { ms } => {
                thread::sleep(Duration::from_millis(ms));
                return Ok(());
            }
        };
        r.map(|_| ()).map_err(|e| format!("RemoteDesktop.{method}: {e}"))
    }
}

impl Drop for PortalInput {
    fn drop(&mut self) {
        self.portal.close_session(&self.session);
    }
}

impl Input for PortalInput {
    fn name(&self) -> &'static str {
        "portal-remote-desktop"
    }

    fn post(&mut self, events: &[PlannedEvent], mode: Mode, _target: Option<TargetBinding>) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return Err("the RemoteDesktop portal posts system input: Drive mode only".into());
        }
        let calls = notifications(events, &self.streams)?;
        for n in &calls {
            self.notify(n)?;
        }
        Ok("portal-remote-desktop")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use zbus::zvariant::{Array, Dict, Signature, StructureBuilder};

    fn get<'a>(o: &'a Options, k: &str) -> Option<&'a Opt> {
        o.iter().find(|(key, _)| *key == k).map(|(_, v)| v)
    }

    #[test]
    fn builds_option_dicts() {
        let caps = ScreenCastCaps { version: 5, source_types: 3, cursor_modes: 7 };
        let full = select_sources_options("t1", false, caps, Some("tok"));
        assert_eq!(get(&full, "handle_token"), Some(&Opt::Str("t1".into())));
        assert_eq!(get(&full, "types"), Some(&Opt::U32(SOURCE_MONITOR)));
        assert_eq!(get(&full, "multiple"), Some(&Opt::Bool(true)));
        assert_eq!(get(&full, "cursor_mode"), Some(&Opt::U32(CURSOR_EMBEDDED)));
        assert_eq!(get(&full, "persist_mode"), Some(&Opt::U32(PERSIST_UNTIL_REVOKED)));
        assert_eq!(get(&full, "restore_token"), Some(&Opt::Str("tok".into())));

        // Private mode: one window, never persisted or restored.
        let private = select_sources_options("t2", true, caps, Some("tok"));
        assert_eq!(get(&private, "types"), Some(&Opt::U32(SOURCE_WINDOW)));
        assert_eq!(get(&private, "multiple"), Some(&Opt::Bool(false)));
        assert_eq!(get(&private, "persist_mode"), None);
        assert_eq!(get(&private, "restore_token"), None);

        // Old portals: no cursor mode below v2, no persistence below v4.
        let old = select_sources_options("t3", false, ScreenCastCaps { version: 1, source_types: 1, cursor_modes: 0 }, Some("x"));
        assert_eq!(get(&old, "cursor_mode"), None);
        assert_eq!(get(&old, "persist_mode"), None);
        let no_embed = select_sources_options("t4", false, ScreenCastCaps { version: 4, source_types: 1, cursor_modes: 1 }, None);
        assert_eq!(get(&no_embed, "cursor_mode"), None);
        assert_eq!(get(&no_embed, "restore_token"), None);

        let dev = select_devices_options("t5", 2, 7, Some("r"));
        assert_eq!(get(&dev, "types"), Some(&Opt::U32(3)));
        assert_eq!(get(&dev, "persist_mode"), Some(&Opt::U32(2)));
        assert_eq!(get(&select_devices_options("t6", 1, 3, Some("r")), "restore_token"), None);

        let cs = create_session_options("a", "b");
        assert_eq!(get(&cs, "session_handle_token"), Some(&Opt::Str("b".into())));
        let dict = to_dict(&full);
        assert_eq!(dict.get("types"), Some(&Value::U32(1)));
    }

    #[test]
    fn predicts_request_paths_and_reports_errors() {
        assert_eq!(request_path(":1.42", "tok"), "/org/freedesktop/portal/desktop/request/1_42/tok");
        assert!(response_error(0, "x").is_ok());
        assert!(response_error(1, "Start").unwrap_err().contains("cancelled"));
        assert!(response_error(2, "Start").unwrap_err().contains("code 2"));
        let no_service = portal_error(SCREENCAST, "org.freedesktop.DBus.Error.ServiceUnknown: nope");
        assert!(no_service.contains("xdg-desktop-portal-gnome") && no_service.contains("xdg-desktop-portal-wlr"));
        let no_iface = portal_error(SCREENCAST, "org.freedesktop.DBus.Error.InvalidArgs: No such interface");
        assert!(no_iface.contains("no org.freedesktop.portal.ScreenCast interface") && no_iface.contains("PipeWire"));
        let wlr = portal_error(REMOTE_DESKTOP, "org.freedesktop.DBus.Error.InvalidArgs: No such interface");
        assert!(wlr.contains("uinput"));
    }

    fn stream(node: u32, pos: Option<(i32, i32)>, size: (i32, i32)) -> Value<'static> {
        let mut d = Dict::new(&Signature::Str, &Signature::Variant);
        let st = |a: i32, b: i32| {
            Value::Value(Box::new(Value::from(StructureBuilder::new().add_field(a).add_field(b).build().unwrap())))
        };
        if let Some((x, y)) = pos {
            d.append(Value::from("position"), st(x, y)).unwrap();
        }
        d.append(Value::from("size"), st(size.0, size.1)).unwrap();
        d.append(Value::from("source_type"), Value::Value(Box::new(Value::U32(1)))).unwrap();
        Value::from(StructureBuilder::new().add_field(node).append_field(Value::Dict(d)).build().unwrap())
    }

    #[test]
    fn parses_streams_and_maps_points() {
        let item = stream(44, Some((1920, 0)), (1280, 1024));
        let mut arr = Array::new(item.value_signature());
        arr.append(stream(43, Some((0, 0)), (1920, 1080))).unwrap();
        arr.append(item).unwrap();
        let streams = parse_streams(&Value::Array(arr)).unwrap();
        assert_eq!(streams[1], StreamInfo { node: 44, position: Some((1920, 0)), size: Some((1280, 1024)), source_type: Some(1) });
        let d = displays_of(&streams);
        assert_eq!((d[1].id, d[1].width_pt, d[1].origin, d[1].scale), (2, 1280.0, [1920.0, 0.0], 1.0));
        assert_eq!(locate(&streams, 2000.0, 10.0).unwrap(), (44, 80.0, 10.0));
        assert!(locate(&streams, 5000.0, 10.0).is_err());
        let lone = vec![StreamInfo { node: 7, position: None, size: Some((800, 600)), source_type: None }];
        assert_eq!(locate(&lone, 5.0, 6.0).unwrap(), (7, 5.0, 6.0));
        assert!(parse_streams(&Value::U32(3)).is_err());
        assert_eq!((stream_index(1), stream_index(0)), (Some(0), None));
    }

    #[test]
    fn plans_portal_calls_and_keysyms() {
        assert_eq!(keysym("return").unwrap(), 0xff0d);
        assert_eq!(keysym("cmd").unwrap(), 0xffeb);
        assert_eq!(keysym("F5").unwrap(), 0xffc2);
        assert_eq!(keysym("t").unwrap(), 't' as i32);
        assert_eq!(keysym(";").unwrap(), ';' as i32);
        assert!(keysym("bogus").is_err());
        assert_eq!(char_keysym('é'), 0xe9);
        assert_eq!(char_keysym('€'), 0x0100_20ac);
        assert_eq!(char_keysym('\n'), 0xff0d);

        let streams = vec![StreamInfo { node: 9, position: Some((0, 0)), size: Some((100, 100)), source_type: Some(1) }];
        let ev = [
            PlannedEvent::MouseMove { x: 10.5, y: 20.0 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Right },
            PlannedEvent::Scroll { dx: 1, dy: -2 },
            PlannedEvent::Unicode { text: "a€".into() },
        ];
        let n = notifications(&ev, &streams).unwrap();
        assert_eq!(n[0], Notify::Motion { stream: 9, x: 10.5, y: 20.0 });
        assert_eq!(n[1], Notify::Button { button: 0x110, pressed: true });
        assert_eq!(n[2], Notify::Button { button: 0x111, pressed: false });
        assert_eq!(n[3], Notify::Axis { axis: 0, steps: 2 });
        assert_eq!(n[4], Notify::Axis { axis: 1, steps: -1 });
        assert_eq!(n[5..], [
            Notify::Keysym { keysym: 'a' as i32, pressed: true },
            Notify::Keysym { keysym: 'a' as i32, pressed: false },
            Notify::Keysym { keysym: 0x0100_20ac, pressed: true },
            Notify::Keysym { keysym: 0x0100_20ac, pressed: false },
        ]);
        assert!(notifications(&[PlannedEvent::Scroll { dx: 0, dy: i64::MIN }], &streams).is_err());
        assert!(notifications(&[PlannedEvent::MouseMove { x: 500.0, y: 1.0 }], &streams).is_err());
    }

    #[test]
    fn chooses_formats_and_crops() {
        use pipewire::spa::param::video::VideoFormat;
        assert_eq!(offered_formats()[0], VideoFormat::BGRx);
        for f in offered_formats() {
            assert!(pixel_order(f).is_some());
        }
        assert_eq!(pixel_order(VideoFormat::BGRA), Some(PixelOrder::Bgrx));
        assert_eq!(pixel_order(VideoFormat::RGBx), Some(PixelOrder::Rgbx));
        assert_eq!(pixel_order(VideoFormat::I420), None);
        assert!(format_pod(Some((800, 600))).unwrap().len() > 64);
        // A 2x HiDPI monitor at 1920,0: region in points, frame in pixels.
        let r = crop_rect([2020.0, 10.0, 50.0, 20.0], [1920.0, 0.0, 1280.0, 800.0], [2560, 1600]).unwrap();
        assert_eq!(r, [200, 20, 100, 40]);
        assert_eq!(crop_rect([0.0, 0.0, 10.0, 10.0], [1920.0, 0.0, 1280.0, 800.0], [2560, 1600]), None);
        assert_eq!(crop_rect([-5.0, -5.0, 2000.0, 2000.0], [0.0, 0.0, 100.0, 50.0], [100, 50]).unwrap(), [0, 0, 100, 50]);
    }

    fn node(rect: [i64; 4], children: Vec<AxNode>) -> AxNode {
        AxNode { role: "window".into(), rect, children, ..Default::default() }
    }

    #[test]
    fn matches_window_streams_with_target_windows() {
        // GTK 3 on GNOME: extents include the client-side shadow; the
        // children (header bar and body) cover the window without it.
        let gtk = node([0, 0, 372, 289], vec![node([26, 23, 320, 37], vec![]), node([26, 60, 320, 200], vec![])]);
        assert_eq!(window_sizes(std::slice::from_ref(&gtk)), vec![[372.0, 289.0], [320.0, 237.0]]);
        let s = |size| StreamInfo { node: 1, position: None, size, source_type: Some(SOURCE_WINDOW) };
        let gtk = std::slice::from_ref(&gtk);
        // GNOME: the window cropped out of a monitor-sized buffer, without its shadow.
        let points = frame_points(&s(Some((1280, 800))), [1280, 800], [320, 237]);
        assert_eq!(points, [320.0, 237.0]);
        assert!(check_window_size("Mail", points, gtk).is_ok());
        // KDE: no portal size, the stream adds KWin's 28-point title bar.
        let kde = node([0, 0, 320, 200], vec![node([0, 0, 320, 200], vec![])]);
        assert!(check_window_size("Mail", frame_points(&s(None), [320, 228], [320, 228]), std::slice::from_ref(&kde)).is_ok());
        // HiDPI: a 2x buffer of a 1280x800 logical stream.
        let points = frame_points(&s(Some((1280, 800))), [2560, 1600], [640, 474]);
        assert_eq!(points, [320.0, 237.0]);
        assert!(check_window_size("Mail", points, gtk).is_ok());
        // A wrong pick: the fullscreen probe window, or one a bit smaller.
        let e = check_window_size("Mail", [1280.0, 800.0], gtk).unwrap_err();
        assert!(e.contains("1280x800") && e.contains("not a window of Mail") && e.contains("320x237"), "{e}");
        assert!(check_window_size("Mail", [300.0, 237.0], gtk).is_err());
        assert!(check_window_size("Mail", [320.0, 300.0], &[kde]).is_err());
        // No visible window: nothing to check against, refused.
        assert!(check_window_size("Mail", [320.0, 200.0], &[]).unwrap_err().contains("no window"));
        assert!(window_matches([321.0, 199.0], [320.0, 200.0]));
        assert!(!window_matches([310.0, 200.0], [320.0, 200.0]));
        assert!(!window_matches([320.0, 260.0], [320.0, 200.0]));
    }

    #[test]
    fn private_checks_latch_and_recheck() {
        let calls = Arc::new(Mutex::new(Vec::<[f64; 2]>::new()));
        let seen = calls.clone();
        let check: WindowCheck = Box::new(move |_, points| {
            seen.lock().unwrap().push(points);
            if points == [320.0, 228.0] { Ok(()) } else { Err("not a window of Mail".into()) }
        });
        let raw = |w, h| RawFrame { width: w, height: h, buffer: [w, h], stride: w as usize * 4, order: PixelOrder::Bgrx, data: vec![] };
        let granted = StreamInfo { node: 1, position: None, size: None, source_type: None };
        let target = TargetBinding { pid: 5, start_time: 6 };
        let mut p = Private { target, check, granted: Some(granted), checked: None, failed: None };
        assert!(!p.trusted());
        p.verify(&raw(320, 228)).unwrap();
        p.verify(&raw(320, 228)).unwrap();
        assert_eq!(calls.lock().unwrap().len(), 1, "same size within RECHECK_EVERY: no new check");
        assert!(p.trusted());
        // The size changed: checked again, refused, and refused for good.
        assert!(p.verify(&raw(640, 480)).unwrap_err().contains("no frame was sent"));
        assert!(p.verify(&raw(320, 228)).is_err());
        assert_eq!(calls.lock().unwrap().len(), 2);
        assert!(!p.trusted());
        // A pass older than RECHECK_EVERY is checked again.
        let old = Instant::now().checked_sub(RECHECK_EVERY).unwrap();
        let mut q = Private { failed: None, checked: Some(([320, 228], old)), ..p };
        q.verify(&raw(320, 228)).unwrap();
        assert_eq!(calls.lock().unwrap().len(), 3);
        assert!(pick_notice("Mail").contains("window of Mail"));
    }

    #[test]
    fn crops_to_the_producers_region() {
        assert_eq!(crop_region(1280, 800, Some([26, 23, 320, 237])), [26, 23, 320, 237]);
        assert_eq!(crop_region(1280, 800, None), [0, 0, 1280, 800]);
        // Outside the frame, empty or negative: the whole frame.
        assert_eq!(crop_region(1280, 800, Some([1000, 0, 320, 237])), [0, 0, 1280, 800]);
        assert_eq!(crop_region(1280, 800, Some([0, 0, 0, 10])), [0, 0, 1280, 800]);
        assert_eq!(crop_region(1280, 800, Some([-1, 0, 10, 10])), [0, 0, 1280, 800]);
        assert!(crop_meta_pod().unwrap().len() > 16);
    }

    #[test]
    fn copies_fd_buffers_without_faulting() {
        assert_eq!(frame_bytes(1280, 720, 5120), Some(3_686_400));
        assert_eq!(frame_bytes(4, 2, 20), Some(36));
        assert_eq!(frame_bytes(4, 2, 8), None);
        assert_eq!(frame_bytes(0, 2, 8), None);
        use std::io::Write;
        use std::os::fd::AsRawFd;
        let path = std::env::temp_dir().join(format!("freefall-portal-test-{}", std::process::id()));
        let mut f = std::fs::File::create(&path).unwrap();
        f.write_all(&(0u8..=99).collect::<Vec<_>>()).unwrap();
        let f = std::fs::File::open(&path).unwrap();
        assert_eq!(copy_from_fd(f.as_raw_fd(), 10, 5), Some(vec![10, 11, 12, 13, 14]));
        // Past the end of the file: skipped, not a SIGBUS.
        assert_eq!(copy_from_fd(f.as_raw_fd(), 98, 5), None);
        assert_eq!(copy_from_fd(-1, 0, 5), None);
        std::fs::remove_file(&path).unwrap();
    }

    /// Needs a logged-in Wayland desktop with xdg-desktop-portal and a person
    /// to approve the dialog. FREEFALL_PORTAL_PRIVATE=NAME asks for a window
    /// of the running app NAME (found as `--private NAME` finds it) and checks
    /// the pick over AT-SPI; with FREEFALL_PORTAL_WRONG_PICK=1 the pick is
    /// expected to be another app's window and must be refused.
    /// FREEFALL_PORTAL_JPEG=/path.jpg keeps the frame.
    #[test]
    #[ignore]
    fn live_portal_capture() {
        let private = std::env::var("FREEFALL_PORTAL_PRIVATE").ok().filter(|n| !n.is_empty());
        let wrong_pick = std::env::var("FREEFALL_PORTAL_WRONG_PICK").is_ok();
        let started = match &private {
            Some(name) => {
                let target = crate::atspi_bus::find_app(name).expect("target app");
                PortalCapture::start_private(target, name, atspi_window_check(target, name).ok())
            }
            None => PortalCapture::start(),
        };
        if wrong_pick {
            let e = started.err().expect("a wrong pick must be refused");
            eprintln!("refused as expected: Err({e})");
            assert!(e.contains("not a window of"), "{e}");
            return;
        }
        let mut cap = started.expect("portal capture");
        eprintln!("displays: {:?} windows: {:?}", cap.displays(), cap.windows());
        let bounds = cap.display_bounds(1).unwrap();
        let plan = CapturePlan { region: bounds, keep: None, windows: None };
        let f = cap.grab(1, &plan).expect("frame");
        eprintln!("frame {}x{} {} bytes owner {:?}", f.width, f.height, f.jpeg.len(), f.owner);
        assert!(f.jpeg.starts_with(&[0xFF, 0xD8]));
        assert_eq!(f.owner.is_some(), private.is_some());
        if let Ok(path) = std::env::var("FREEFALL_PORTAL_JPEG") {
            std::fs::write(path, &f.jpeg).unwrap();
        }
    }

    /// Moves the real pointer to the middle of the first shared screen.
    #[test]
    #[ignore]
    fn live_portal_input() {
        let mut input = match PortalInput::connect() {
            Ok(i) => i,
            // wlroots (Sway): no RemoteDesktop portal. The documented answer
            // is the uinput hint, which is what this desktop should say.
            Err(e) if e.starts_with(NO_REMOTE_DESKTOP) => {
                eprintln!("no RemoteDesktop portal, as expected here: {e}");
                return;
            }
            Err(e) => panic!("remote desktop: {e}"),
        };
        eprintln!("streams: {:?}", input.streams());
        let b = input.streams()[0].bounds();
        let ev = [PlannedEvent::MouseMove { x: b[0] + b[2] / 2.0, y: b[1] + b[3] / 2.0 }];
        assert_eq!(input.post(&ev, Mode::Drive, None).unwrap(), "portal-remote-desktop");
    }
}
