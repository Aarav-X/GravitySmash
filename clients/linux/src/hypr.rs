//! Hyprland IPC: displays, windows and the frontmost app for the
//! Hyprland/wlroots lane. The RemoteDesktop portal is missing there, so the
//! compositor's own request socket is the source of truth for layout and
//! window ownership.
//!
//! Pure functions (any OS, fixture-tested) turn Hyprland's JSON into core types:
//!
//! - [`parse_monitors`] (`j/monitors`) -> [`HyprMonitor`]; then
//!   [`display_infos`] -> `Vec<DisplayInfo>` and [`display_bounds`] -> `[x, y, w, h]`.
//! - [`parse_clients`] (`j/clients`) -> [`HyprWindow`]; then
//!   [`window_infos`] -> `Vec<WindowInfo>` (owner bound through the [`ProcessProbe`]).
//! - [`parse_active_window`] (`j/activewindow`) -> `Option<HyprWindow>`; then
//!   [`frontmost`] -> `Option<TargetBinding>`.
//! - [`resolve_target`]: an app name for Private mode -> [`HyprTarget`]
//!   (binding plus the window addresses the capture backend exports).
//!
//! [`Hypr`] (Linux only) does the socket I/O and returns the same values.
//!
//! Units: Hyprland's monitor `x`/`y` and window `at`/`size` are logical layout
//! coordinates, the same space as the core's global points; monitor
//! `width`/`height` are mode pixels before the transform. Display ids are the
//! Hyprland monitor `id` plus one, so display 1 (the core's default) is
//! monitor 0. Hyprland keeps a monitor's id for the session, even across
//! unplug and replug, so the mapping is stable while the client runs.

use freefall_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};
use freefall_client_core::protocol::DisplayInfo;
use serde::Deserialize;

/// One enabled monitor, in the core's units.
#[derive(Debug, Clone, PartialEq)]
pub struct HyprMonitor {
    /// Hyprland's monitor id (windows refer to it).
    pub hypr_id: i64,
    /// The wire display id: `hypr_id + 1`.
    pub display: u32,
    /// Output name (eDP-1, DP-1): how wlr-screencopy finds the wl_output.
    pub name: String,
    /// `[x, y, w, h]` in global logical points.
    pub bounds: [f64; 4],
    pub scale: f64,
    pub focused: bool,
    pub active_workspace: i64,
    /// The special workspace open on this monitor, if any.
    pub special_workspace: Option<i64>,
}

/// One top-level window (a Hyprland "client").
#[derive(Debug, Clone, PartialEq)]
pub struct HyprWindow {
    /// From the "0x..." string; its lower 32 bits are the
    /// hyprland-toplevel-export handle ([`HyprWindow::toplevel_handle`]).
    pub address: u64,
    /// 0 when Hyprland does not know the pid; such a window never binds.
    pub pid: u32,
    /// `[x, y, w, h]` in global logical points (`at` and `size`).
    pub rect: [f64; 4],
    pub monitor: i64,
    pub workspace: i64,
    pub mapped: bool,
    pub hidden: bool,
    pub floating: bool,
    pub fullscreen: bool,
    pub class: String,
    pub initial_class: String,
    pub title: String,
    /// 0 is the focused (most recent) window, -1 never focused.
    pub focus_history_id: i64,
}

/// The lower 32 bits of a Hyprland window address: the `handle` argument of
/// `hyprland_toplevel_export_manager_v1.capture_toplevel`.
pub fn toplevel_handle(address: u64) -> u32 {
    address as u32
}

impl HyprWindow {
    /// The `handle` argument of hyprland_toplevel_export_manager_v1.capture_toplevel.
    pub fn toplevel_handle(&self) -> u32 {
        toplevel_handle(self.address)
    }
}

/// A Private-mode target found by name.
#[derive(Debug, Clone, PartialEq)]
pub struct HyprTarget {
    pub binding: TargetBinding,
    /// The matched window's class, for logs; the wire name stays the user's.
    pub class: String,
    /// Every mapped window of the bound process, in Hyprland's order.
    pub addresses: Vec<u64>,
}

impl HyprTarget {
    /// The `hyprland_toplevel_export_manager_v1` handle for each window in [`Self::addresses`].
    pub fn toplevel_handles(&self) -> Vec<u32> {
        self.addresses.iter().copied().map(toplevel_handle).collect()
    }
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct RawWorkspace {
    id: Option<i64>,
    name: String,
}

#[derive(Deserialize)]
#[serde(default, rename_all = "camelCase")]
struct RawMonitor {
    id: i64,
    name: String,
    width: f64,
    height: f64,
    x: f64,
    y: f64,
    scale: f64,
    transform: i64,
    focused: bool,
    disabled: bool,
    mirror_of: String,
    active_workspace: RawWorkspace,
    special_workspace: RawWorkspace,
}

impl Default for RawMonitor {
    fn default() -> Self {
        RawMonitor {
            id: -1,
            name: String::new(),
            width: 0.0,
            height: 0.0,
            x: 0.0,
            y: 0.0,
            scale: 1.0,
            transform: 0,
            focused: false,
            disabled: false,
            mirror_of: "none".into(),
            active_workspace: RawWorkspace::default(),
            special_workspace: RawWorkspace::default(),
        }
    }
}

#[derive(Deserialize)]
#[serde(default, rename_all = "camelCase")]
struct RawClient {
    address: String,
    mapped: bool,
    hidden: bool,
    at: [f64; 2],
    size: [f64; 2],
    workspace: RawWorkspace,
    floating: bool,
    monitor: i64,
    class: String,
    title: String,
    initial_class: String,
    pid: i64,
    /// 0 none, 1 maximized, 2 fullscreen, 3 both (Hyprland's fullscreen mode
    /// bits). Hyprland before about 0.42 sends a bool.
    #[serde(deserialize_with = "int_or_bool")]
    fullscreen: i64,
    #[serde(rename = "focusHistoryID")]
    focus_history_id: i64,
}

/// Read a number that older Hyprland releases sent as a bool (true is 1).
fn int_or_bool<'de, D: serde::Deserializer<'de>>(d: D) -> Result<i64, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum IntOrBool {
        Int(i64),
        Bool(bool),
    }
    Ok(match IntOrBool::deserialize(d)? {
        IntOrBool::Int(n) => n,
        IntOrBool::Bool(b) => i64::from(b),
    })
}

impl Default for RawClient {
    fn default() -> Self {
        RawClient {
            address: String::new(),
            mapped: false,
            hidden: false,
            at: [0.0; 2],
            size: [0.0; 2],
            workspace: RawWorkspace::default(),
            floating: false,
            monitor: -1,
            class: String::new(),
            title: String::new(),
            initial_class: String::new(),
            pid: -1,
            fullscreen: 0,
            focus_history_id: -1,
        }
    }
}

/// The wire display id of a Hyprland monitor id (`hypr_id + 1`, or `0` if out of range).
pub fn display_id(hypr_id: i64) -> u32 {
    hypr_id.checked_add(1).and_then(|id| u32::try_from(id).ok()).unwrap_or(0)
}

/// "0x55609fe2fa10" -> 0x55609fe2fa10.
pub fn parse_address(s: &str) -> Option<u64> {
    let hex = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X"))?;
    u64::from_str_radix(hex, 16).ok()
}

/// `j/monitors` -> enabled, non-mirrored monitors ordered by display id.
/// Mirrors show another monitor's pixels at its position, so listing them
/// would only duplicate a display.
pub fn parse_monitors(json: &str) -> Result<Vec<HyprMonitor>, String> {
    let raw: Vec<RawMonitor> = serde_json::from_str(json).map_err(|e| format!("hyprland monitors: {e}"))?;
    let mut out: Vec<HyprMonitor> = raw
        .into_iter()
        .filter(|m| m.id >= 0 && display_id(m.id) > 0 && !m.disabled && (m.mirror_of.is_empty() || m.mirror_of == "none"))
        .map(|m| {
            let scale = if m.scale.is_finite() && m.scale > 0.0 { m.scale } else { 1.0 };
            // wl_output transforms 1, 3, 5, 7 rotate by 90 or 270 degrees.
            let (pw, ph) = if matches!(m.transform, 1 | 3 | 5 | 7) { (m.height, m.width) } else { (m.width, m.height) };
            // Hyprland rounds the logical size the same way for its own layout.
            let bounds = [m.x, m.y, (pw / scale).round(), (ph / scale).round()];
            let special = m.special_workspace.id.filter(|&id| id != 0 && !m.special_workspace.name.is_empty());
            HyprMonitor {
                hypr_id: m.id,
                display: display_id(m.id),
                name: m.name,
                bounds,
                scale,
                focused: m.focused,
                active_workspace: m.active_workspace.id.unwrap_or(0),
                special_workspace: special,
            }
        })
        .collect();
    out.sort_by_key(|m| m.display);
    Ok(out)
}

/// The `displays` of session.create. `origin` is the top-left in global
/// points and `scale` pixels per point, as on macOS.
pub fn display_infos(monitors: &[HyprMonitor]) -> Vec<DisplayInfo> {
    monitors
        .iter()
        .map(|m| DisplayInfo {
            id: m.display,
            width_pt: m.bounds[2],
            height_pt: m.bounds[3],
            scale: m.scale,
            origin: [m.bounds[0], m.bounds[1]],
        })
        .collect()
}

/// `[x, y, w, h]` of a wire display in global points.
pub fn display_bounds(monitors: &[HyprMonitor], display: u32) -> Option<[f64; 4]> {
    monitors.iter().find(|m| m.display == display).map(|m| m.bounds)
}

fn to_window(c: RawClient) -> Option<HyprWindow> {
    Some(HyprWindow {
        address: parse_address(&c.address)?,
        pid: u32::try_from(c.pid).unwrap_or(0),
        rect: [c.at[0], c.at[1], c.size[0], c.size[1]],
        monitor: c.monitor,
        workspace: c.workspace.id.unwrap_or(0),
        mapped: c.mapped,
        hidden: c.hidden,
        floating: c.floating,
        fullscreen: c.fullscreen != 0,
        class: c.class,
        initial_class: c.initial_class,
        title: c.title,
        focus_history_id: c.focus_history_id,
    })
}

/// `j/clients` -> windows. Entries without a parsable address are dropped.
pub fn parse_clients(json: &str) -> Result<Vec<HyprWindow>, String> {
    let raw: Vec<RawClient> = serde_json::from_str(json).map_err(|e| format!("hyprland clients: {e}"))?;
    Ok(raw.into_iter().filter_map(to_window).collect())
}

/// `j/activewindow` -> the focused window; Hyprland answers `{}` when none is.
pub fn parse_active_window(json: &str) -> Result<Option<HyprWindow>, String> {
    let raw: RawClient = serde_json::from_str(json).map_err(|e| format!("hyprland activewindow: {e}"))?;
    if raw.address.is_empty() {
        return Ok(None);
    }
    to_window(raw)
        .map(Some)
        .ok_or_else(|| "hyprland activewindow: invalid window address".into())
}

/// Visible: mapped, not hidden (a background tab of a group, or minimized
/// by a plugin), and on the active or open special workspace of its monitor.
/// Windows of other workspaces keep their rects, so the rect alone would put
/// them on screen. Workspace id `0` means unassigned/invalid in Hyprland.
pub fn on_screen(w: &HyprWindow, monitors: &[HyprMonitor]) -> bool {
    w.mapped
        && !w.hidden
        && w.workspace != 0
        && monitors
            .iter()
            .find(|m| m.hypr_id == w.monitor)
            .is_some_and(|m| m.active_workspace == w.workspace || m.special_workspace == Some(w.workspace))
}

fn bind(pid: u32, probe: &dyn ProcessProbe) -> Option<TargetBinding> {
    if pid == 0 {
        return None;
    }
    Some(TargetBinding { pid, start_time: probe.start_time(pid)? })
}

/// Windows for Private mode. A window whose process is unknown or gone is
/// left out: it cannot be bound, so it could never be the target's.
pub fn window_infos(windows: &[HyprWindow], monitors: &[HyprMonitor], probe: &dyn ProcessProbe) -> Vec<WindowInfo> {
    windows
        .iter()
        .filter_map(|w| {
            Some(WindowInfo { owner: bind(w.pid, probe)?, rect: w.rect, on_screen: on_screen(w, monitors) })
        })
        .collect()
}

/// The frontmost app instance, for `client.state` (only the target's name is
/// ever sent; see `privacy::frontmost_for_wire`).
pub fn frontmost(active: Option<&HyprWindow>, probe: &dyn ProcessProbe) -> Option<TargetBinding> {
    bind(active?.pid, probe)
}

/// How well a window matches an app name; lower is better, None is no match.
/// Exact matches only, like the macOS client (bundle id, then name): a loose
/// substring could bind Private mode to the wrong app. Never the title: page
/// content sets it, so a browser tab titled "Chat - Signal" must not bind the
/// whole browser when the user asked for Signal.
fn match_rank(w: &HyprWindow, q: &str) -> Option<u8> {
    let eq = |s: &str| !s.is_empty() && s.to_lowercase() == q;
    let last = |s: &str| s.rsplit('.').next().unwrap_or(s).to_string();
    if eq(&w.class) || eq(&w.initial_class) {
        return Some(0);
    }
    if eq(&last(&w.class)) || eq(&last(&w.initial_class)) {
        return Some(1);
    }
    None
}

/// Find the Private-mode target named `name`: class or initialClass
/// (case-insensitive, whole or its last dotted part, so "firefox" and
/// "Terminal" both work for reverse-DNS classes); never the title. Among equal
/// matches the most recently focused wins, so the focused instance is
/// preferred. The binding is that window's process; `addresses` lists every
/// window of it.
pub fn resolve_target(windows: &[HyprWindow], name: &str, probe: &dyn ProcessProbe) -> Option<HyprTarget> {
    let q = name.trim().to_lowercase();
    if q.is_empty() {
        return None;
    }
    let recency = |w: &HyprWindow| if w.focus_history_id < 0 { i64::MAX } else { w.focus_history_id };
    let (best, binding) = windows
        .iter()
        .filter(|w| w.mapped)
        .filter_map(|w| Some((match_rank(w, &q)?, w)))
        .filter_map(|(rank, w)| Some((rank, w, bind(w.pid, probe)?)))
        .min_by_key(|(rank, w, _)| (*rank, recency(w)))
        .map(|(_, w, b)| (w, b))?;
    Some(HyprTarget {
        binding,
        class: if best.class.is_empty() { best.initial_class.clone() } else { best.class.clone() },
        addresses: windows.iter().filter(|w| w.pid == binding.pid && w.mapped).map(|w| w.address).collect(),
    })
}

/// Where the request socket may be: the runtime dir since Hyprland 0.40,
/// /tmp/hypr before. Empty when no Hyprland instance is in the environment.
pub fn socket_paths(env: &dyn Fn(&str) -> Option<String>) -> Vec<std::path::PathBuf> {
    let Some(sig) = env("HYPRLAND_INSTANCE_SIGNATURE")
        .filter(|s| !s.is_empty() && s != "." && s != ".." && !s.contains(['/', '\\', '\0']))
    else {
        return Vec::new();
    };
    let mut out = Vec::new();
    if let Some(run) = env("XDG_RUNTIME_DIR").filter(|s| !s.is_empty()) {
        out.push(std::path::Path::new(&run).join("hypr").join(&sig).join(".socket.sock"));
    }
    out.push(std::path::Path::new("/tmp/hypr").join(&sig).join(".socket.sock"));
    out
}

#[cfg(unix)]
pub use socket::Hypr;

#[cfg(unix)]
mod socket {
    use super::*;
    use std::io::{Read, Write};
    use std::os::unix::net::UnixStream;
    use std::path::{Path, PathBuf};
    use std::time::Duration;

    /// Hyprland answers in well under a millisecond; a stuck compositor must
    /// not stall the session loop.
    const DEFAULT_TIMEOUT: Duration = Duration::from_millis(500);
    /// `j/clients` with hundreds of windows is tens of KiB; refuse runaway replies.
    const MAX_REPLY: u64 = 16 << 20;

    /// Hyprland's request socket. One connection per request, as Hyprland
    /// closes it after each reply.
    #[derive(Debug, Clone)]
    pub struct Hypr {
        socket: PathBuf,
        timeout: Duration,
    }

    impl Hypr {
        /// The running instance from HYPRLAND_INSTANCE_SIGNATURE.
        pub fn from_env() -> Result<Hypr, String> {
            let paths = socket_paths(&|k| std::env::var(k).ok());
            if paths.is_empty() {
                return Err("not a Hyprland session (HYPRLAND_INSTANCE_SIGNATURE unset)".into());
            }
            paths
                .into_iter()
                .find(|p| p.exists())
                .map(Hypr::at)
                .ok_or_else(|| "Hyprland request socket not found".into())
        }

        pub fn at(socket: PathBuf) -> Hypr {
            Hypr { socket, timeout: DEFAULT_TIMEOUT }
        }

        pub fn with_timeout(mut self, timeout: Duration) -> Self {
            self.timeout = timeout;
            self
        }

        pub fn socket_path(&self) -> &Path {
            &self.socket
        }

        /// Send one request (e.g. `j/monitors`) and read the reply to EOF.
        pub fn request(&self, cmd: &str) -> Result<String, String> {
            let err = |e: std::io::Error| format!("hyprland ipc {cmd}: {e}");
            let mut s = UnixStream::connect(&self.socket).map_err(err)?;
            s.set_read_timeout(Some(self.timeout)).map_err(err)?;
            s.set_write_timeout(Some(self.timeout)).map_err(err)?;
            s.write_all(cmd.as_bytes()).map_err(err)?;
            let mut buf = Vec::new();
            s.take(MAX_REPLY + 1).read_to_end(&mut buf).map_err(err)?;
            if buf.len() as u64 > MAX_REPLY {
                return Err(format!("hyprland ipc {cmd}: reply exceeds {MAX_REPLY} bytes"));
            }
            String::from_utf8(buf).map_err(|e| format!("hyprland ipc {cmd}: invalid utf-8: {e}"))
        }

        pub fn monitors(&self) -> Result<Vec<HyprMonitor>, String> {
            parse_monitors(&self.request("j/monitors")?)
        }

        pub fn clients(&self) -> Result<Vec<HyprWindow>, String> {
            parse_clients(&self.request("j/clients")?)
        }

        pub fn active_window(&self) -> Result<Option<HyprWindow>, String> {
            parse_active_window(&self.request("j/activewindow")?)
        }

        pub fn displays(&self) -> Result<Vec<DisplayInfo>, String> {
            Ok(display_infos(&self.monitors()?))
        }

        pub fn display_bounds(&self, display: u32) -> Result<Option<[f64; 4]>, String> {
            Ok(display_bounds(&self.monitors()?, display))
        }

        /// Windows with on-screen state; two requests, so a workspace switch
        /// between them can misjudge one frame's visibility.
        pub fn window_infos(&self, probe: &dyn ProcessProbe) -> Result<Vec<WindowInfo>, String> {
            let monitors = self.monitors()?;
            Ok(window_infos(&self.clients()?, &monitors, probe))
        }

        pub fn frontmost(&self, probe: &dyn ProcessProbe) -> Result<Option<TargetBinding>, String> {
            Ok(frontmost(self.active_window()?.as_ref(), probe))
        }

        pub fn resolve(&self, name: &str, probe: &dyn ProcessProbe) -> Result<Option<HyprTarget>, String> {
            Ok(resolve_target(&self.clients()?, name, probe))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MONITORS: &str = include_str!("../tests/fixtures/hypr/monitors.json");
    const CLIENTS: &str = include_str!("../tests/fixtures/hypr/clients.json");
    const ACTIVE: &str = include_str!("../tests/fixtures/hypr/activewindow.json");

    const TERMINAL: TargetBinding = TargetBinding { pid: 4242, start_time: 100 };
    const FIREFOX: TargetBinding = TargetBinding { pid: 1717, start_time: 200 };

    /// Knows the fixture pids; every other process is gone.
    struct Probe;
    impl ProcessProbe for Probe {
        fn start_time(&self, pid: u32) -> Option<u64> {
            match pid {
                4242 => Some(100),
                1717 => Some(200),
                _ => None,
            }
        }
    }

    #[test]
    fn monitors_become_displays_in_logical_points() {
        // Captured on a two-monitor Hyprland 0.57 session, both at scale 1.6.
        let monitors = parse_monitors(MONITORS).unwrap();
        assert_eq!(
            monitors.iter().map(|m| (m.display, m.name.as_str())).collect::<Vec<_>>(),
            [(1, "eDP-1"), (2, "DP-1")]
        );
        assert_eq!(
            display_infos(&monitors),
            [
                DisplayInfo { id: 1, width_pt: 1600.0, height_pt: 1000.0, scale: 1.6, origin: [0.0, 0.0] },
                DisplayInfo { id: 2, width_pt: 1600.0, height_pt: 900.0, scale: 1.6, origin: [-1600.0, 0.0] },
            ]
        );
        assert_eq!(display_bounds(&monitors, 2), Some([-1600.0, 0.0, 1600.0, 900.0]));
        assert_eq!(display_bounds(&monitors, 3), None);
        assert_eq!((monitors[0].active_workspace, monitors[0].special_workspace), (1, None));
        assert!(monitors[1].focused);
    }

    #[test]
    fn rotated_disabled_and_mirrored_monitors() {
        let json = r#"[
            {"id": 0, "name": "A", "width": 2560, "height": 1440, "x": 0, "y": 0, "scale": 2.0, "transform": 1,
             "activeWorkspace": {"id": 3, "name": "3"}, "specialWorkspace": {"id": -98, "name": "special:scratch"}},
            {"id": 2, "name": "B", "width": 1920, "height": 1080, "x": 720, "y": 0, "scale": 1.0, "transform": 2},
            {"id": 4, "name": "E", "width": 2000, "height": 1000, "x": 0, "y": 0, "scale": 0.0, "transform": 3},
            {"id": 5, "name": "F", "width": 2000, "height": 1000, "x": 0, "y": 0, "scale": 2.0, "transform": 7,
             "specialWorkspace": {"id": 0, "name": ""}},
            {"id": 6, "name": "G", "width": 2000, "height": 1000, "x": 0, "y": 0, "scale": 2.0, "transform": 4},
            {"id": 1, "name": "C", "width": 1920, "height": 1080, "x": 0, "y": 0, "scale": 1.0, "disabled": true},
            {"id": 3, "name": "D", "width": 1920, "height": 1080, "x": 0, "y": 0, "scale": 1.0, "mirrorOf": "A"}
        ]"#;
        let m = parse_monitors(json).unwrap();
        assert_eq!(m.len(), 5);
        assert_eq!((m[0].display, m[0].bounds), (1, [0.0, 0.0, 720.0, 1280.0]), "90 degrees swaps width and height");
        assert_eq!((m[1].display, m[1].bounds), (3, [720.0, 0.0, 1920.0, 1080.0]), "180 degrees does not");
        assert_eq!((m[2].display, m[2].bounds, m[2].scale), (5, [0.0, 0.0, 1000.0, 2000.0], 1.0), "270 swaps; scale<=0 falls back to 1.0");
        assert_eq!((m[3].display, m[3].bounds, m[3].special_workspace), (6, [0.0, 0.0, 500.0, 1000.0], None), "flipped-270 swaps; id 0 special ignored");
        assert_eq!((m[4].display, m[4].bounds), (7, [0.0, 0.0, 1000.0, 500.0]), "flipped-0 does not swap");
        assert_eq!(m[0].special_workspace, Some(-98));
        assert_eq!(display_id(-1), 0);
        assert_eq!(display_id(i64::MAX), 0);
        assert_eq!(display_id(u32::MAX as i64), 0);
        assert!(parse_monitors("unknown request").is_err());
    }

    #[test]
    fn fullscreen_is_read_as_a_number_or_an_older_bool() {
        let one = |v: &str| format!(r#"[{{"address": "0xa", "mapped": true, "pid": 1, "fullscreen": {v}}}]"#);
        let full = |v: &str| parse_clients(&one(v)).unwrap()[0].fullscreen;
        assert!(full("2") && full("true"));
        assert!(!full("0") && !full("false"));
        assert!(parse_clients(&one(r#""yes""#)).is_err(), "anything else still fails closed");
    }

    #[test]
    fn clients_parse_with_addresses_and_logical_rects() {
        let w = parse_clients(CLIENTS).unwrap();
        assert_eq!(w.len(), 2);
        assert_eq!(w[0].address, 0x5560_9fe2_fa10);
        assert_eq!(w[0].toplevel_handle(), 0x9fe2_fa10);
        assert_eq!((w[0].pid, w[0].rect, w[0].monitor, w[0].workspace), (4242, [12.0, 36.0, 1576.0, 952.0], 0, 1));
        assert_eq!((w[1].class.as_str(), w[1].rect), ("firefox", [-1588.0, 36.0, 1576.0, 852.0]));
        assert!(w[1].mapped && !w[1].hidden && !w[1].floating && !w[1].fullscreen);
        assert_eq!(parse_address("0xdeadbeef"), Some(0xdead_beef));
        assert_eq!(parse_address("deadbeef"), None);
    }

    #[test]
    fn window_infos_bind_owners_and_judge_visibility() {
        let monitors = parse_monitors(MONITORS).unwrap();
        let infos = window_infos(&parse_clients(CLIENTS).unwrap(), &monitors, &Probe);
        assert_eq!(
            infos,
            [
                WindowInfo { owner: TERMINAL, rect: [12.0, 36.0, 1576.0, 952.0], on_screen: true },
                WindowInfo { owner: FIREFOX, rect: [-1588.0, 36.0, 1576.0, 852.0], on_screen: true },
            ]
        );
    }

    fn win(address: u64, pid: u32, monitor: i64, workspace: i64) -> HyprWindow {
        HyprWindow {
            address,
            pid,
            rect: [0.0, 0.0, 100.0, 100.0],
            monitor,
            workspace,
            mapped: true,
            hidden: false,
            floating: false,
            fullscreen: false,
            class: "org.example.Terminal".into(),
            initial_class: "org.example.Terminal".into(),
            title: "Terminal".into(),
            focus_history_id: 1,
        }
    }

    #[test]
    fn only_the_active_or_open_special_workspace_is_on_screen() {
        let json = r#"[{"id": 0, "name": "A", "width": 100, "height": 100, "scale": 1,
            "activeWorkspace": {"id": 1, "name": "1"}, "specialWorkspace": {"id": -98, "name": "special:s"}},
            {"id": 1, "name": "B", "width": 100, "height": 100, "x": 100, "scale": 1,
            "activeWorkspace": {"id": 2, "name": "2"}, "specialWorkspace": {"name": ""}}]"#;
        let m = parse_monitors(json).unwrap();
        assert!(on_screen(&win(1, 1, 0, 1), &m));
        assert!(on_screen(&win(1, 1, 0, -98), &m), "open special workspace");
        assert!(!on_screen(&win(1, 1, 0, 2), &m), "workspace 2 is active on the other monitor");
        assert!(on_screen(&win(1, 1, 1, 2), &m));
        assert!(!on_screen(&win(1, 1, 1, -98), &m), "special open only on monitor A");
        assert!(!on_screen(&win(1, 1, 7, 1), &m), "unknown monitor");
        let mut hidden = win(1, 1, 0, 1);
        hidden.hidden = true;
        assert!(!on_screen(&hidden, &m));
        let mut unmapped = win(1, 1, 0, 1);
        unmapped.mapped = false;
        assert!(!on_screen(&unmapped, &m));

        // Missing workspace ids on both monitor and client must never compare equal.
        let missing_m = parse_monitors(r#"[{"id": 0, "name": "A", "width": 100, "height": 100, "scale": 1}]"#).unwrap();
        let missing_w = parse_clients(r#"[{"address": "0x1", "mapped": true, "monitor": 0, "pid": 1}]"#).unwrap();
        assert!(!on_screen(&missing_w[0], &missing_m));
    }

    #[test]
    fn frontmost_from_activewindow() {
        let active = parse_active_window(ACTIVE).unwrap();
        assert_eq!(active.as_ref().map(|w| w.address), Some(0x5560_9f80_ecd0));
        assert_eq!(frontmost(active.as_ref(), &Probe), Some(FIREFOX));
        assert_eq!(parse_active_window("{}").unwrap(), None, "nothing focused");
        assert!(parse_active_window(r#"{"address": "not-hex", "pid": 1717}"#).is_err());
        let gone = win(1, 9999, 0, 1);
        assert_eq!(frontmost(Some(&gone), &Probe), None, "process exited");
    }

    #[test]
    fn resolves_a_target_by_class_preferring_the_focused_one() {
        let w = parse_clients(CLIENTS).unwrap();
        let t = resolve_target(&w, "Firefox", &Probe).unwrap();
        assert_eq!(
            (t.binding, t.class.as_str(), t.addresses.as_slice(), t.toplevel_handles()),
            (FIREFOX, "firefox", &[0x5560_9f80_ecd0][..], vec![0x9f80_ecd0])
        );
        // Last dotted part of a reverse-DNS class.
        assert_eq!(resolve_target(&w, "terminal", &Probe).unwrap().binding, TERMINAL);
        assert_eq!(resolve_target(&w, "org.example.terminal", &Probe).unwrap().binding, TERMINAL);
        // Never the title (page content sets it), never a loose substring.
        assert_eq!(resolve_target(&w, "mozilla firefox", &Probe), None);
        assert_eq!(resolve_target(&w, "example", &Probe), None);
        assert_eq!(resolve_target(&w, "  ", &Probe), None);

        // Two instances: the more recently focused wins; all its mapped windows come along.
        let mut a = win(0xa, 4242, 0, 1);
        a.focus_history_id = 3;
        let mut b = win(0xb, 1717, 0, 1);
        b.focus_history_id = 0;
        let mut b2 = win(0xc, 1717, 0, 2);
        b2.class = "org.example.Dialog".into();
        let mut b_unmapped = win(0xf, 1717, 0, 1);
        b_unmapped.mapped = false;
        let t = resolve_target(&[a.clone(), b, b2, b_unmapped], "Terminal", &Probe).unwrap();
        assert_eq!((t.binding, t.addresses.as_slice(), t.toplevel_handles()), (FIREFOX, &[0xb, 0xc][..], vec![0xb, 0xc]));

        // Never-focused (-1) loses to a previously focused window.
        let mut never = win(0x10, 1717, 0, 1);
        never.focus_history_id = -1;
        assert_eq!(resolve_target(&[never, a.clone()], "Terminal", &Probe).unwrap().binding, TERMINAL);

        // initialClass match when class is empty; an exact title is no match.
        let mut init_only = win(0x11, 4242, 0, 1);
        init_only.class = String::new();
        init_only.initial_class = "org.example.Editor".into();
        init_only.title = "Scratchpad".into();
        let t = resolve_target(std::slice::from_ref(&init_only), "editor", &Probe).unwrap();
        assert_eq!((t.binding, t.class.as_str()), (TERMINAL, "org.example.Editor"));
        assert_eq!(resolve_target(&[init_only], "scratchpad", &Probe), None);

        // A browser tab titled "Chat - Signal" does not bind the browser, even
        // when it is the most recent window.
        let mut tab = win(0xd, 1717, 0, 1);
        tab.class = "firefox".into();
        tab.initial_class = "firefox".into();
        tab.title = "Chat - Signal".into();
        tab.focus_history_id = 0;
        assert_eq!(resolve_target(&[a.clone(), tab.clone()], "signal", &Probe), None);
        assert_eq!(resolve_target(&[a, tab], "terminal", &Probe).unwrap().binding, TERMINAL);
        // A process that cannot be bound is never the target.
        assert_eq!(resolve_target(&[win(0xe, 0, 0, 1)], "terminal", &Probe), None);
    }

    #[test]
    fn integrates_with_core_privacy_planning_and_frontmost() {
        use freefall_client_core::privacy::{CaptureScope, Refusal, frontmost_for_wire, plan_capture};

        let monitors = parse_monitors(MONITORS).unwrap();
        let clients = parse_clients(CLIENTS).unwrap();
        let active = parse_active_window(ACTIVE).unwrap();
        let infos = window_infos(&clients, &monitors, &Probe);
        let target = resolve_target(&clients, "firefox", &Probe).unwrap();

        let dp1_bounds = display_bounds(&monitors, 2).unwrap();
        let edp1_bounds = display_bounds(&monitors, 1).unwrap();
        let scope_dp1 = CaptureScope::Private { display: 2, binding: target.binding, name: "Firefox".into() };
        let scope_edp1 = CaptureScope::Private { display: 1, binding: target.binding, name: "Firefox".into() };

        let plan = plan_capture(&scope_dp1, dp1_bounds, &infos).unwrap();
        assert_eq!(plan.region, [-1596.0, 28.0, 1592.0, 868.0]);
        assert_eq!(plan.windows, Some(1));
        assert_eq!(plan_capture(&scope_edp1, edp1_bounds, &infos), Err(Refusal::NoTargetWindow));

        let fm = frontmost(active.as_ref(), &Probe);
        assert_eq!(frontmost_for_wire(fm, &scope_dp1).as_deref(), Some("Firefox"));
        let other_scope = CaptureScope::Private { display: 1, binding: TERMINAL, name: "Terminal".into() };
        assert_eq!(frontmost_for_wire(fm, &other_scope), None);
    }

    #[test]
    fn socket_path_from_the_environment() {
        let env = |k: &str| match k {
            "HYPRLAND_INSTANCE_SIGNATURE" => Some("abc_1_2".to_string()),
            "XDG_RUNTIME_DIR" => Some("/run/user/1000".to_string()),
            _ => None,
        };
        let paths = socket_paths(&env);
        assert_eq!(paths[0], std::path::Path::new("/run/user/1000/hypr/abc_1_2/.socket.sock"));
        assert_eq!(paths[1], std::path::Path::new("/tmp/hypr/abc_1_2/.socket.sock"));

        let no_runtime = |k: &str| (k == "HYPRLAND_INSTANCE_SIGNATURE").then(|| "abc_1_2".to_string());
        assert_eq!(socket_paths(&no_runtime), [std::path::Path::new("/tmp/hypr/abc_1_2/.socket.sock")]);

        assert!(socket_paths(&|_| None).is_empty());
        for bad in ["", ".", "..", "../x", "a/b", r"a\b", "a\0b"] {
            assert!(
                socket_paths(&|k| (k == "HYPRLAND_INSTANCE_SIGNATURE").then(|| bad.to_string())).is_empty(),
                "must reject {bad:?}"
            );
        }
    }

    #[cfg(unix)]
    struct TempDir(std::path::PathBuf);

    #[cfg(unix)]
    impl TempDir {
        fn new(label: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("freefall-hypr-test-{label}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).unwrap();
            TempDir(dir)
        }
    }

    #[cfg(unix)]
    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    /// A fake Hyprland on a temporary socket: the real request/reply framing
    /// without a compositor.
    #[cfg(unix)]
    #[test]
    fn hypr_reads_each_reply_to_eof() {
        use std::io::{Read, Write};
        use std::os::unix::net::UnixListener;
        let dir = TempDir::new("eof");
        let path = dir.0.join(".socket.sock");
        let listener = UnixListener::bind(&path).unwrap();
        let server = std::thread::spawn(move || {
            for _ in 0..6 {
                let (mut s, _) = listener.accept().unwrap();
                let mut buf = [0u8; 64];
                let n = s.read(&mut buf).unwrap();
                let reply = match &buf[..n] {
                    b"j/monitors" => MONITORS,
                    b"j/clients" => CLIENTS,
                    b"j/activewindow" => ACTIVE,
                    _ => "unknown request",
                };
                s.write_all(reply.as_bytes()).unwrap();
            }
        });
        let h = Hypr::at(path.clone());
        assert_eq!(h.socket_path(), path.as_path());
        assert_eq!(h.displays().unwrap().len(), 2);
        assert_eq!(h.display_bounds(2).unwrap(), Some([-1600.0, 0.0, 1600.0, 900.0]));
        assert_eq!(h.window_infos(&Probe).unwrap().len(), 2);
        assert_eq!(h.resolve("firefox", &Probe).unwrap().unwrap().binding, FIREFOX);
        assert_eq!(h.frontmost(&Probe).unwrap(), Some(FIREFOX));
        server.join().unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn hypr_enforces_timeout_and_reports_missing_socket() {
        use std::os::unix::net::UnixListener;
        use std::sync::mpsc;
        use std::time::Duration;

        let dir = TempDir::new("timeout");
        let missing = dir.0.join("missing.sock");
        assert!(Hypr::at(missing).monitors().is_err());

        let path = dir.0.join(".socket.sock");
        let listener = UnixListener::bind(&path).unwrap();
        let (tx, rx) = mpsc::channel();
        let server = std::thread::spawn(move || {
            let (_stream, _) = listener.accept().unwrap();
            // Hold the connection open without replying until the client times out.
            let _ = rx.recv_timeout(Duration::from_secs(2));
        });
        let h = Hypr::at(path).with_timeout(Duration::from_millis(50));
        let err = h.request("j/monitors").unwrap_err();
        assert!(err.contains("j/monitors"), "error should include request name: {err}");
        let _ = tx.send(());
        server.join().unwrap();
    }
}
