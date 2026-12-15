//! Freefall client for Linux.
//!
//! The session, protocol, safety and privacy rules come from
//! `freefall-client-core`. This crate adds the Linux backends:
//!
//! - X11: full screen from the root window; Private mode composites only the
//!   bound process's top-level windows (XComposite, `_NET_WM_PID` plus the
//!   /proc start time). Drive-mode input with XTest.
//! - Wayland on GNOME and KDE: the xdg-desktop-portal ScreenCast picker. Full
//!   screen is a monitor source; Private mode a window source, so the
//!   compositor sends that one window only. Drive-mode input through the
//!   RemoteDesktop portal, which asks the user first.
//! - Wayland on Hyprland (proposed, see #63): xdg-desktop-portal-hyprland has
//!   no RemoteDesktop portal, so this lane talks to the compositor directly.
//!   Hyprland IPC ([`hypr`]) for displays, windows and the Private-mode
//!   target; later `hyprland-toplevel-export-v1`, which captures the bound
//!   window's own buffer (never a crop of the screen, so a window on top of
//!   the target cannot leak), `wlr-screencopy` for full screen, and
//!   `wlr-virtual-pointer` with `zwp-virtual-keyboard` for drive mode.
//! - Accessibility on both: AT-SPI over D-Bus, the target's application only
//!   ([`atspi`]). Background mode acts through AT-SPI actions (Action,
//!   EditableText, Component.GrabFocus), never the pointer.
//!
//! The real backends are not built yet: [`real_backends`] says so, and the
//! binary runs with `--fake` until they are.

pub mod atspi;
pub mod display;
pub mod hypr;
pub mod proc;

use freefall_client_core::backend::Backends;

pub const CLIENT_NAME: &str = "freefall-linux/0.1";

/// The Linux backends. Not built yet: the Linux client's first task.
pub fn real_backends() -> Result<Backends, String> {
    let server = display::detect(&|k| std::env::var(k).ok());
    Err(format!("the real Linux backends are not built yet ({server:?} session); run with --fake"))
}
