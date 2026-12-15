//! Picks the Linux backends for the running session.
//!
//! | | X11 (any EWMH window manager) | Wayland (GNOME, KDE, Hyprland, wlroots) |
//! |---|---|---|
//! | Capture | root window / XComposite per window | ScreenCast portal + PipeWire |
//! | Accessibility | AT-SPI | AT-SPI |
//! | Background input | AT-SPI actions | AT-SPI actions |
//! | Drive input | XTest | RemoteDesktop portal, else uinput (wlroots) |
//! | Esc twice / takeover | XInput2 raw events | evdev (`input` group) |

use freefall_client_core::backend::{Accessibility, AxAction, Backends, Capture, Input};
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{AxNode, TargetBinding};
use freefall_client_core::protocol::{AxElement, Mode};

use crate::Watch;
use crate::atspi_bus::AtspiBackend;
use crate::display::{self, DisplayServer};
use crate::evdev_watch::EvdevWatch;
use crate::portal::{PortalCapture, PortalInput, atspi_window_check};
use crate::proc::ProcProbe;
use crate::uinput::UinputInput;
use crate::x11_capture::X11Capture;
use crate::x11_input::{X11Watch, XTestInput};

pub fn find_app(name: &str) -> Result<TargetBinding, String> {
    crate::atspi_bus::find_app(name)
}

/// Used when AT-SPI is off: no element table, element commands refused.
struct NoAccessibility(String);

impl Accessibility for NoAccessibility {
    fn tree(&mut self, _: TargetBinding, _: [f64; 4], _: [u32; 2]) -> Result<Vec<AxNode>, String> {
        Ok(Vec::new())
    }
    fn act(&mut self, _: TargetBinding, _: &AxElement, _: &AxAction) -> Result<&'static str, String> {
        Err(self.0.clone())
    }
}

/// Stands in when no input backend can start; dry-run never posts.
struct NoInput(String);

impl Input for NoInput {
    fn name(&self) -> &'static str {
        "none"
    }
    fn post(&mut self, _: &[PlannedEvent], _: Mode, _: Option<TargetBinding>) -> Result<&'static str, String> {
        Err(self.0.clone())
    }
}

/// The bounding box of all displays, for the uinput absolute pointer.
fn screen_box(capture: &dyn Capture) -> [f64; 4] {
    let ds = capture.displays();
    if ds.is_empty() {
        return [0.0, 0.0, 1920.0, 1080.0];
    }
    let x0 = ds.iter().map(|d| d.origin[0]).fold(f64::MAX, f64::min);
    let y0 = ds.iter().map(|d| d.origin[1]).fold(f64::MAX, f64::min);
    let x1 = ds.iter().map(|d| d.origin[0] + d.width_pt).fold(f64::MIN, f64::max);
    let y1 = ds.iter().map(|d| d.origin[1] + d.height_pt).fold(f64::MIN, f64::max);
    [x0, y0, x1 - x0, y1 - y0]
}

fn watch_or_warn<W: Watch + 'static>(w: Result<W, String>) -> Option<Box<dyn Watch>> {
    match w {
        Ok(w) => Some(Box::new(w)),
        Err(e) => {
            eprintln!("warning: Esc-twice monitor unavailable: {e}");
            None
        }
    }
}

/// Capture, input and the Esc-twice monitor for one display server.
type Parts = (Box<dyn Capture>, Box<dyn Input>, Option<Box<dyn Watch>>);

/// `target` is the bound app and its name for Private mode.
pub fn backends(mode: Mode, target: Option<(TargetBinding, &str)>) -> Result<(Backends, Option<Box<dyn Watch>>), String> {
    let server = display::detect(&|k| std::env::var(k).ok());
    let (ax, bg_input): (Box<dyn Accessibility>, Box<dyn Input>) = match AtspiBackend::connect() {
        Ok(a) => {
            let i = a.input();
            (Box::new(a), Box::new(i))
        }
        Err(e) => {
            let why = format!("accessibility (AT-SPI) is not available: {e}. Turn on assistive technologies in your desktop settings");
            if mode == Mode::Background {
                return Err(why);
            }
            eprintln!("warning: {why}");
            (Box::new(NoAccessibility(why.clone())), Box::new(NoInput(why)))
        }
    };
    let (capture, input, watch): Parts = match server {
        DisplayServer::None => return Err("no graphical session: neither WAYLAND_DISPLAY nor DISPLAY is set".into()),
        DisplayServer::X11 => {
            let capture = X11Capture::connect()?;
            let input: Box<dyn Input> = match mode {
                Mode::Drive => Box::new(XTestInput::connect(None)?),
                _ => bg_input,
            };
            (Box::new(capture), input, watch_or_warn(X11Watch::connect(None)))
        }
        DisplayServer::Wayland => {
            let capture = match target {
                // Private mode: the portal pick is checked against the target's
                // windows (AT-SPI; a Hyprland pid check can go here first).
                // Without a possible check, Private mode refuses (fail closed).
                Some((t, name)) => PortalCapture::start_private(t, name, atspi_window_check(t, name).ok())?,
                None => PortalCapture::start()?,
            };
            let input: Box<dyn Input> = match mode {
                Mode::Drive => match PortalInput::connect() {
                    Ok(p) => Box::new(p),
                    Err(portal) => match UinputInput::open(screen_box(&capture)) {
                        Ok(u) => Box::new(u),
                        Err(u) => return Err(format!("drive mode has no input backend: {portal}; {u}")),
                    },
                },
                _ => bg_input,
            };
            (Box::new(capture), input, watch_or_warn(EvdevWatch::open()))
        }
    };
    Ok((Backends { capture, ax, input, probe: Box::new(ProcProbe) }, watch))
}
