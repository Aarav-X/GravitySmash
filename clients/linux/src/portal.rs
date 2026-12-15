//! xdg-desktop-portal rules for Wayland, pure so they are tested on any OS.
//! The D-Bus calls are in `portal_dbus` (Linux only).
//!
//! - ScreenCast: full screen is a monitor source; Private mode a window
//!   source, so the compositor streams that one window and nothing else.
//!   The user picks the source in the compositor's dialog.
//! - RemoteDesktop (drive mode): keyboard and pointer, in the same session
//!   as the screencast so absolute pointer positions map to the stream.
//! - GlobalShortcuts: the stop shortcut (see `monitor`).

use std::time::{Duration, Instant};

use freefall_client_core::privacy::{TargetBinding, WindowInfo};

pub const DESTINATION: &str = "org.freedesktop.portal.Desktop";
pub const OBJECT: &str = "/org/freedesktop/portal/desktop";

/// ScreenCast source types.
pub const SOURCE_MONITOR: u32 = 1;
pub const SOURCE_WINDOW: u32 = 2;
/// RemoteDesktop device types.
pub const DEVICE_KEYBOARD: u32 = 1;
pub const DEVICE_POINTER: u32 = 2;
/// ScreenCast cursor mode: drawn into the frames (so the model sees it).
pub const CURSOR_EMBEDDED: u32 = 2;
/// How long a started stream may take to deliver its first frame.
pub const FIRST_FRAME_TIMEOUT: Duration = Duration::from_secs(5);

pub fn source_type(private: bool) -> u32 {
    if private { SOURCE_WINDOW } else { SOURCE_MONITOR }
}

/// The Request object a portal call will answer on: the sender's unique
/// name without ':' and with '.' as '_', then the handle token.
pub fn request_path(unique_name: &str, token: &str) -> String {
    let sender = unique_name.trim_start_matches(':').replace('.', "_");
    format!("{OBJECT}/request/{sender}/{token}")
}

/// Request.Response codes.
pub fn response(code: u32) -> Result<(), String> {
    match code {
        0 => Ok(()),
        1 => Err("the user cancelled the portal dialog".into()),
        _ => Err("the portal request failed".into()),
    }
}

/// The `[x, y, w, h]` of a `w` x `h` frame that holds the picture: the
/// producer's video crop when it is a valid one inside the frame, else the
/// whole frame. GNOME streams a window inside a larger buffer (the size of
/// the monitor) and marks the window with a crop; without it the window is a
/// small picture in a corner of a black frame.
pub fn crop_region(w: u32, h: u32, crop: Option<[i32; 4]>) -> [u32; 4] {
    let full = [0, 0, w, h];
    let Some(c) = crop else { return full };
    let [Ok(x), Ok(y), Ok(cw), Ok(ch)] = c.map(u32::try_from) else {
        return full;
    };
    let inside = |start: u32, len: u32, max: u32| start.checked_add(len).is_some_and(|end| end <= max);
    if cw == 0 || ch == 0 || !inside(x, cw, w) || !inside(y, ch, h) {
        return full;
    }
    [x, y, cw, ch]
}

/// Pixels per logical point of a stream whose frames come from buffers of
/// `buffer` pixels, against the stream's logical `size`: their ratio when it
/// is one scale for both sides from 1 to 4 (HiDPI), else 1. GNOME's size is
/// that of the monitor-sized buffer a window is cut from, so the ratio holds
/// for the cropped window too; a size that does not fit the buffer (a stale
/// or decoration-less size) gives frames in points.
pub fn stream_scale(size: Option<[i32; 2]>, buffer: [u32; 2]) -> f64 {
    let Some([w, h]) = size else { return 1.0 };
    if w <= 0 || h <= 0 {
        return 1.0;
    }
    let k = f64::from(buffer[0]) / f64::from(w);
    // Rounding slack, in pixels, on the other side.
    let uniform = (f64::from(buffer[1]) - f64::from(h) * k).abs() <= 2.0;
    if uniform && (1.0..=4.0).contains(&k) { k } else { 1.0 }
}

/// One PipeWire stream the portal started.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Stream {
    pub node: u32,
    /// Position in the compositor's logical space (monitor sources).
    pub position: Option<[i32; 2]>,
    pub size: Option<[i32; 2]>,
    pub source_type: Option<u32>,
}

impl Stream {
    /// `[x, y, w, h]` in logical points, from the stream properties (or the
    /// frame size when the compositor gives none, or an empty one).
    pub fn bounds(&self, frame: Option<[u32; 2]>) -> Option<[f64; 4]> {
        let [x, y] = self.position.unwrap_or([0, 0]);
        let [w, h] = match (self.size, frame) {
            (Some(s), _) if s[0] > 0 && s[1] > 0 => s,
            (_, Some(f)) => [f[0] as i32, f[1] as i32],
            (_, None) => return None,
        };
        (w > 0 && h > 0).then_some([x as f64, y as f64, w as f64, h as f64])
    }
}

/// The window list a Wayland session can offer: in Private mode the one
/// window the user picked for the target, filling the stream. Wayland does
/// not say which process owns that window; the binding is the user's pick.
pub fn private_window(stream: &Stream, target: TargetBinding, frame: Option<[u32; 2]>) -> Vec<WindowInfo> {
    match (stream.source_type, stream.bounds(frame)) {
        (Some(SOURCE_WINDOW), Some(b)) => vec![WindowInfo {
            owner: target,
            rect: [0.0, 0.0, b[2], b[3]],
            on_screen: true,
        }],
        _ => Vec::new(),
    }
}

/// Polls `latest` until it gives a frame or `timeout` passes. The portal
/// starts the stream before the compositor has drawn into it, and until the
/// first frame there is nothing to send and (KDE window streams) no size.
pub fn first_frame<T>(timeout: Duration, mut latest: impl FnMut() -> Option<T>) -> Option<T> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(f) = latest() {
            return Some(f);
        }
        if Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scales_hidpi_streams() {
        assert_eq!(stream_scale(Some([400, 300]), [800, 600]), 2.0);
        assert_eq!(stream_scale(Some([1280, 800]), [1600, 1000]), 1.25);
        assert_eq!(stream_scale(Some([1280, 800]), [1280, 800]), 1.0);
        // No size, an empty one, or one that does not fit the buffer: points.
        assert_eq!(stream_scale(None, [800, 600]), 1.0);
        assert_eq!(stream_scale(Some([0, 300]), [800, 600]), 1.0);
        assert_eq!(stream_scale(Some([320, 200]), [320, 228]), 1.0);
        assert_eq!(stream_scale(Some([1280, 800]), [320, 237]), 1.0);
    }

    #[test]
    fn crops_to_the_producers_region() {
        assert_eq!(crop_region(1280, 800, Some([26, 23, 320, 237])), [26, 23, 320, 237]);
        assert_eq!(crop_region(1280, 800, None), [0, 0, 1280, 800]);
        // Outside the frame, empty or negative: the whole frame.
        assert_eq!(crop_region(1280, 800, Some([1000, 0, 320, 237])), [0, 0, 1280, 800]);
        assert_eq!(crop_region(1280, 800, Some([0, 0, 0, 10])), [0, 0, 1280, 800]);
        assert_eq!(crop_region(1280, 800, Some([-1, 0, 10, 10])), [0, 0, 1280, 800]);
        assert_eq!(crop_region(1280, 800, Some([0, 0, 1280, 800])), [0, 0, 1280, 800]);
    }

    #[test]
    fn paths_codes_and_streams() {
        assert_eq!(
            request_path(":1.42", "ff_1"),
            "/org/freedesktop/portal/desktop/request/1_42/ff_1"
        );
        assert!(response(0).is_ok());
        assert!(response(1).unwrap_err().contains("cancelled"));
        assert!(response(2).is_err());
        assert_eq!(source_type(true), SOURCE_WINDOW);
        let monitor = Stream {
            node: 40,
            position: Some([1920, 0]),
            size: Some([2560, 1440]),
            source_type: Some(SOURCE_MONITOR),
        };
        assert_eq!(monitor.bounds(None), Some([1920.0, 0.0, 2560.0, 1440.0]));
        let t = TargetBinding { pid: 5, start_time: 6 };
        assert!(
            private_window(&monitor, t, None).is_empty(),
            "a monitor stream is never a Private-mode window"
        );
        let window = Stream {
            node: 41,
            position: None,
            size: None,
            source_type: Some(SOURCE_WINDOW),
        };
        assert_eq!(window.bounds(None), None);
        let empty = Stream {
            size: Some([0, 0]),
            ..window.clone()
        };
        assert_eq!(empty.bounds(None), None, "a 0 x 0 size is no size");
        assert_eq!(empty.bounds(Some([800, 600])), Some([0.0, 0.0, 800.0, 600.0]));
        let w = private_window(&window, t, Some([800, 600]));
        assert_eq!(
            w,
            vec![WindowInfo {
                owner: t,
                rect: [0.0, 0.0, 800.0, 600.0],
                on_screen: true
            }]
        );
    }

    #[test]
    fn waits_for_the_first_frame() {
        let mut polls = 0;
        let f = first_frame(Duration::from_secs(5), || {
            polls += 1;
            (polls == 3).then_some([800u32, 600])
        });
        assert_eq!((f, polls), (Some([800, 600]), 3));
        let start = Instant::now();
        assert_eq!(first_frame::<u32>(Duration::from_millis(50), || None), None);
        assert!(start.elapsed() >= Duration::from_millis(50));
    }
}
