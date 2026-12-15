//! D-Bus probes for onboarding: portal interface versions, the AT-SPI status,
//! and whether a tray host (StatusNotifierWatcher) is running.

use zbus::blocking::Connection;
use zbus::zvariant::OwnedValue;

use crate::checks::{self, Check};

fn property(conn: &Connection, dest: &str, path: &str, iface: &str, name: &str) -> Option<OwnedValue> {
    let reply = conn.call_method(Some(dest), path, Some("org.freedesktop.DBus.Properties"), "Get", &(iface, name)).ok()?;
    reply.body().deserialize::<OwnedValue>().ok()
}

fn portal_version(conn: &Connection, iface: &str) -> Option<u32> {
    let v = property(conn, "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", iface, "version")?;
    u32::try_from(v).ok()
}

fn has_owner(conn: &Connection, name: &str) -> Option<bool> {
    let reply = conn
        .call_method(Some("org.freedesktop.DBus"), "/org/freedesktop/DBus", Some("org.freedesktop.DBus"), "NameHasOwner", &(name,))
        .ok()?;
    reply.body().deserialize::<bool>().ok()
}

pub fn a11y_bus_enabled(conn: &Connection) -> Option<bool> {
    let v = property(conn, "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled")?;
    bool::try_from(v).ok()
}

/// Every onboarding check, in order. Blocks for a moment: run off the UI thread.
pub fn run_all(speech_engine: Option<&str>) -> Vec<Check> {
    let conn = Connection::session().ok();
    let wayland = checks::wayland();
    let desktop = std::env::var("XDG_CURRENT_DESKTOP").unwrap_or_default();
    let (sc, rd, gs, a11y, tray) = match &conn {
        Some(c) => (
            portal_version(c, "org.freedesktop.portal.ScreenCast"),
            portal_version(c, "org.freedesktop.portal.RemoteDesktop"),
            portal_version(c, "org.freedesktop.portal.GlobalShortcuts"),
            a11y_bus_enabled(c),
            has_owner(c, "org.kde.StatusNotifierWatcher"),
        ),
        None => (None, None, None, None, None),
    };
    vec![
        checks::accessibility(checks::gsettings_a11y(), a11y),
        checks::portals(wayland, sc, rd, gs),
        checks::input_devices(checks::input_readable(), checks::in_input_group(), wayland),
        checks::tray_host(tray, &desktop),
        checks::speech(speech_engine),
    ]
}
