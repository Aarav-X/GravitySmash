//! Freefall client for Linux.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Linux backends:
//!
//! - X11: full screen from the root window; Private mode composites only the
//!   bound process's top-level windows (XComposite, `_NET_WM_PID` plus the
//!   /proc start time). Drive-mode input with XTest.
//! - Wayland: the xdg-desktop-portal ScreenCast picker. Full screen is a
//!   monitor source; Private mode a window source, so the compositor sends
//!   that one window only. Drive-mode input through the RemoteDesktop portal,
//!   which asks the user first.
//! - Accessibility on both: AT-SPI over D-Bus, the target's application only
//!   ([`atspi`]). Background mode acts through AT-SPI actions (Action,
//!   EditableText, Component.GrabFocus), never the pointer.
//!
//! [`real_backends`] picks the backends for the running session.

pub mod atspi;
pub mod cli;
pub mod display;
pub mod frame;
pub mod proc;
#[cfg(target_os = "linux")]
pub mod x11;

// ---- Contract between the Linux modules. Each module owns its file. ----
//
// atspi_bus  (AT-SPI over D-Bus, X11 and Wayland):
//   pub struct AtspiBackend;    impl Accessibility;  pub fn connect() -> Result<Self, String>
//   pub struct AtspiInput;      impl Input (Background mode only: pointer-free,
//                               hit-test + Action, EditableText, keys only while
//                               the target holds focus); name() = "at-spi"
//   pub fn find_app(name: &str) -> Result<TargetBinding, String>
//                               the running application whose AT-SPI name or
//                               /proc comm matches, as pid plus start time
// x11_capture (X11, any EWMH window manager):
//   pub struct X11Capture;      impl Capture;  pub fn connect() -> Result<Self, String>
// x11_input:
//   pub struct XTestInput;      impl Input (Drive mode, XTest); name() = "xtest"
//   pub struct X11Watch;        impl Watch (XInput2 raw events; XTest device = agent)
// portal (Wayland: GNOME, KDE, Hyprland, any xdg-desktop-portal with ScreenCast):
//   pub struct PortalCapture;   impl Capture;  pub fn start() / start_private(target, name, check)
//                               Private mode trusts no portal pick: a WindowCheck must pass first
//   pub struct PortalInput;     impl Input (Drive mode, RemoteDesktop portal); name() = "portal-remote-desktop"
// uinput (Drive mode where no RemoteDesktop portal exists, e.g. wlroots/Sway):
//   pub struct UinputInput;     impl Input; name() = "uinput"
// evdev_watch (Wayland Esc twice and takeover; needs read access to /dev/input):
//   pub struct EvdevWatch;      impl Watch
#[cfg(target_os = "linux")]
pub mod atspi_bus;
#[cfg(target_os = "linux")]
pub mod evdev_watch;
#[cfg(target_os = "linux")]
pub mod portal;
#[cfg(target_os = "linux")]
pub mod uinput;
#[cfg(target_os = "linux")]
pub mod x11_capture;
#[cfg(target_os = "linux")]
pub mod x11_input;

use freefall_client_core::backend::Backends;
use freefall_client_core::safety::UserEvent;

pub const CLIENT_NAME: &str = "freefall-linux/0.1";

/// User input from the OS monitor: Esc twice stops everything, other input
/// pauses the agent. Agent-posted events carry `safety::EVENT_TAG`.
pub trait Watch {
    /// Events since the last call; never blocks.
    fn poll(&mut self) -> Vec<UserEvent>;
}

/// The Linux backends for the running session.
#[cfg(target_os = "linux")]
pub fn real_backends() -> Result<Backends, String> {
    wiring::backends(freefall_client_core::protocol::Mode::DryRun, None).map(|(b, _)| b)
}

#[cfg(not(target_os = "linux"))]
pub fn real_backends() -> Result<Backends, String> {
    Err("the Linux backends run on Linux only; use --fake here".into())
}

#[cfg(target_os = "linux")]
pub mod wiring;
