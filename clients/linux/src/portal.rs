//! xdg-desktop-portal rules for Wayland, pure so they are tested on any OS.
//! The D-Bus calls are in `portal_dbus` (Linux only).
//!
//! - ScreenCast: full screen is a monitor source; Private mode a window
//!   source, so the compositor streams that one window and nothing else.
//!   The user picks the source in the compositor's dialog.
//! - RemoteDesktop (drive mode): keyboard and pointer, in the same session
//!   as the screencast so absolute pointer positions map to the stream.
//! - Grants persist: a full-screen ScreenCast session (and a RemoteDesktop
//!   session, only with `--remember-drive`) asks the portal to keep the grant
//!   until the user revokes it, and the next run passes the restore token it
//!   got, so the dialog shows once. A Private mode window pick is never kept:
//!   each run's window is a fresh pick. `--forget-grants` deletes the tokens.
//! - GlobalShortcuts: the stop shortcut (see `monitor`).

use std::path::PathBuf;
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

/// `persist_mode`: keep the grant until the user revokes it.
pub const PERSIST_UNTIL_REVOKED: u32 = 2;

/// One value of an `a{sv}` options dict, as plain data so it is tested on
/// any OS (`portal_dbus` turns it into D-Bus values).
#[derive(Debug, Clone, PartialEq)]
pub enum Opt {
    U32(u32),
    Bool(bool),
    Str(String),
}

pub type Opts = Vec<(&'static str, Opt)>;

/// A grant the portal can keep with a restore token.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Grant {
    /// A full-screen ScreenCast session.
    ScreenCast,
    /// A RemoteDesktop session (drive mode), with its screencast.
    RemoteDesktop,
}

impl Grant {
    /// The interface version that first takes `persist_mode`.
    fn min_version(self) -> u32 {
        match self {
            Grant::ScreenCast => 4,
            Grant::RemoteDesktop => 2,
        }
    }

    /// Where the grant's restore token is kept, under the state directory.
    pub fn token_file(self) -> &'static str {
        match self {
            Grant::ScreenCast => "portal-screencast-token",
            Grant::RemoteDesktop => "portal-remote-desktop-token",
        }
    }

    /// Whether to ask the portal to keep this grant: never for a Private
    /// mode window pick, only where the interface version takes it, and a
    /// Drive mode (RemoteDesktop) grant only when the user opted in with
    /// `--remember-drive`: without it Drive mode asks every time.
    pub fn persists(self, version: u32, private: bool, remember_drive: bool) -> bool {
        !private && version >= self.min_version() && (self == Grant::ScreenCast || remember_drive)
    }
}

/// The `persist_mode` and `restore_token` options for a grant (empty when
/// it does not persist). They go into SelectSources for a ScreenCast
/// session and into SelectDevices for a RemoteDesktop one: a RemoteDesktop
/// session's SelectSources must not carry them.
pub fn persist_options(grant: Grant, version: u32, private: bool, remember_drive: bool, restore: Option<&str>) -> Opts {
    if !grant.persists(version, private, remember_drive) {
        return Vec::new();
    }
    let mut o = vec![("persist_mode", Opt::U32(PERSIST_UNTIL_REVOKED))];
    if let Some(t) = restore.map(str::trim).filter(|t| !t.is_empty()) {
        o.push(("restore_token", Opt::Str(t.to_string())));
    }
    o
}

/// SelectSources options: one source of the mode's type, the cursor drawn
/// into the frames when `cursor` is set, and the grant's persist options.
pub fn select_sources_options(handle_token: &str, private: bool, cursor: bool, persist: Opts) -> Opts {
    let mut o = vec![
        ("handle_token", Opt::Str(handle_token.to_string())),
        ("types", Opt::U32(source_type(private))),
        ("multiple", Opt::Bool(false)),
    ];
    if cursor {
        o.push(("cursor_mode", Opt::U32(CURSOR_EMBEDDED)));
    }
    o.extend(persist);
    o
}

/// SelectDevices options: keyboard and pointer, and the grant's persist options.
pub fn select_devices_options(handle_token: &str, persist: Opts) -> Opts {
    let mut o = vec![
        ("handle_token", Opt::Str(handle_token.to_string())),
        ("types", Opt::U32(DEVICE_KEYBOARD | DEVICE_POINTER)),
    ];
    o.extend(persist);
    o
}

/// The restore token file of a grant: `$XDG_STATE_HOME/freefall/`, or
/// `~/.local/state/freefall/` when XDG_STATE_HOME is unset or not absolute.
pub fn token_path(grant: Grant, env: &dyn Fn(&str) -> Option<String>) -> Option<PathBuf> {
    let base = match env("XDG_STATE_HOME").filter(|v| v.starts_with('/')) {
        Some(state) => PathBuf::from(state),
        None => PathBuf::from(env("HOME").filter(|h| h.starts_with('/'))?).join(".local/state"),
    };
    Some(base.join("freefall").join(grant.token_file()))
}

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

    fn get<'a>(o: &'a Opts, k: &str) -> Option<&'a Opt> {
        o.iter().find(|(n, _)| *n == k).map(|(_, v)| v)
    }

    #[test]
    fn builds_option_dicts_and_persists_only_whole_screen_grants() {
        let sc = |private, version, restore| persist_options(Grant::ScreenCast, version, private, false, restore);
        // Full screen on ScreenCast v4+: kept until revoked, restored with the token.
        let full = select_sources_options("t1", false, true, sc(false, 5, Some("tok")));
        assert_eq!(get(&full, "types"), Some(&Opt::U32(SOURCE_MONITOR)));
        assert_eq!(get(&full, "multiple"), Some(&Opt::Bool(false)));
        assert_eq!(get(&full, "cursor_mode"), Some(&Opt::U32(CURSOR_EMBEDDED)));
        assert_eq!(get(&full, "persist_mode"), Some(&Opt::U32(PERSIST_UNTIL_REVOKED)));
        assert_eq!(get(&full, "restore_token"), Some(&Opt::Str("tok".into())));
        // No token yet, or an empty one: persisted, nothing to restore.
        let first = select_sources_options("t2", false, false, sc(false, 4, Some(" ")));
        assert_eq!(get(&first, "persist_mode"), Some(&Opt::U32(PERSIST_UNTIL_REVOKED)));
        assert_eq!(get(&first, "restore_token"), None);
        assert_eq!(get(&first, "cursor_mode"), None);
        // Private mode: a window, never persisted or restored.
        let private = select_sources_options("t3", true, true, sc(true, 5, Some("tok")));
        assert_eq!(get(&private, "types"), Some(&Opt::U32(SOURCE_WINDOW)));
        assert_eq!(get(&private, "persist_mode"), None);
        assert_eq!(get(&private, "restore_token"), None);
        // ScreenCast before v4 has no persist_mode.
        assert!(sc(false, 3, Some("tok")).is_empty());
        // RemoteDesktop (Drive mode): never kept unless the user opted in.
        assert!(persist_options(Grant::RemoteDesktop, 2, false, false, Some("r")).is_empty());
        let asks = select_devices_options("t5", persist_options(Grant::RemoteDesktop, 2, false, false, Some("r")));
        assert_eq!(get(&asks, "persist_mode"), None);
        assert_eq!(get(&asks, "restore_token"), None);
        // Opted in: v2+ persists in SelectDevices.
        let rd = select_devices_options("t4", persist_options(Grant::RemoteDesktop, 2, false, true, Some("r")));
        assert_eq!(get(&rd, "types"), Some(&Opt::U32(DEVICE_KEYBOARD | DEVICE_POINTER)));
        assert_eq!(get(&rd, "persist_mode"), Some(&Opt::U32(PERSIST_UNTIL_REVOKED)));
        assert_eq!(get(&rd, "restore_token"), Some(&Opt::Str("r".into())));
        assert!(persist_options(Grant::RemoteDesktop, 1, false, true, Some("r")).is_empty());
        assert!(persist_options(Grant::RemoteDesktop, 2, true, true, Some("r")).is_empty());
        // Private mode is never kept, opted in or not.
        assert!(!Grant::ScreenCast.persists(5, true, true));
        assert!(!Grant::RemoteDesktop.persists(5, true, true));
        // The full-screen ScreenCast grant does not need the opt-in.
        assert!(Grant::ScreenCast.persists(4, false, false));
    }

    #[test]
    fn keeps_tokens_under_the_state_directory() {
        let env = |state: Option<&'static str>| {
            move |k: &str| match k {
                "XDG_STATE_HOME" => state.map(str::to_string),
                "HOME" => Some("/home/u".to_string()),
                _ => None,
            }
        };
        assert_eq!(
            token_path(Grant::ScreenCast, &env(Some("/s"))),
            Some(PathBuf::from("/s/freefall/portal-screencast-token"))
        );
        assert_eq!(
            token_path(Grant::RemoteDesktop, &env(None)),
            Some(PathBuf::from(
                "/home/u/.local/state/freefall/portal-remote-desktop-token"
            ))
        );
        assert_eq!(
            token_path(Grant::ScreenCast, &env(Some("rel"))),
            Some(PathBuf::from("/home/u/.local/state/freefall/portal-screencast-token")),
            "a relative XDG_STATE_HOME is ignored"
        );
        assert_eq!(token_path(Grant::ScreenCast, &|_: &str| None), None);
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
