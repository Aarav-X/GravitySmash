//! First-run checks: accessibility (AT-SPI), the desktop portals, read access
//! to /dev/input for Esc twice, a tray host, a speech engine. Each says what
//! to do when it fails. Parsing is pure; probing runs the real commands.

use std::process::Command;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Check {
    pub name: &'static str,
    /// None when it could not be checked.
    pub ok: Option<bool>,
    pub detail: String,
    /// What to run or do when it fails.
    pub fix: Option<String>,
}

/// `gsettings get` prints `true` or `false`.
pub fn parse_gsettings_bool(out: &str) -> Option<bool> {
    match out.trim() {
        "true" => Some(true),
        "false" => Some(false),
        _ => None,
    }
}

pub fn accessibility(gsettings: Option<bool>, a11y_bus: Option<bool>) -> Check {
    let fix = Some("gsettings set org.gnome.desktop.interface toolkit-accessibility true (then log out and in)".to_string());
    match (gsettings, a11y_bus) {
        (Some(true), _) | (_, Some(true)) => Check {
            name: "Accessibility (AT-SPI)",
            ok: Some(true),
            detail: "On: Freefall can read and press controls in the app it works in.".into(),
            fix: None,
        },
        (None, None) => Check {
            name: "Accessibility (AT-SPI)",
            ok: None,
            detail: "Could not check. Background mode needs the AT-SPI bus (at-spi2-core).".into(),
            fix,
        },
        _ => Check {
            name: "Accessibility (AT-SPI)",
            ok: Some(false),
            detail: "Off: Background mode cannot read or press controls in other apps.".into(),
            fix,
        },
    }
}

/// `versions` of ScreenCast, RemoteDesktop and GlobalShortcuts (None = missing).
pub fn portals(wayland: bool, screencast: Option<u32>, remote: Option<u32>, shortcuts: Option<u32>) -> Check {
    let have = |v: Option<u32>, name: &str| v.map(|v| format!("{name} v{v}")).unwrap_or_else(|| format!("no {name}"));
    let detail = format!("{}, {}, {}.", have(screencast, "ScreenCast"), have(remote, "RemoteDesktop"), have(shortcuts, "GlobalShortcuts"));
    if !wayland {
        return Check { name: "Desktop portals", ok: Some(true), detail: format!("X11 session: not needed. {detail}"), fix: None };
    }
    let ok = screencast.is_some();
    let mut fix = Vec::new();
    if screencast.is_none() {
        fix.push("install xdg-desktop-portal and your desktop's backend (-gnome, -kde or -wlr)".to_string());
    }
    if shortcuts.is_none() {
        fix.push("push to talk: no GlobalShortcuts portal, so use the mic button or bind a key to `freefall-tray --talk-start` / `--talk-stop`".to_string());
    }
    Check { name: "Desktop portals", ok: Some(ok), detail, fix: (!fix.is_empty()).then(|| fix.join("; ")) }
}

/// Esc twice on Wayland reads /dev/input (the `input` group).
pub fn input_devices(readable: bool, in_group: bool, wayland: bool) -> Check {
    if readable {
        return Check { name: "Esc twice (input devices)", ok: Some(true), detail: "Freefall can watch for Esc twice in every app.".into(), fix: None };
    }
    if !wayland {
        return Check { name: "Esc twice (input devices)", ok: Some(true), detail: "X11: Esc twice is watched through XInput2.".into(), fix: None };
    }
    let fix = if in_group {
        "You are in the input group, but this session started before: log out and in.".to_string()
    } else {
        "sudo usermod -aG input $USER, then log out and in".to_string()
    };
    Check {
        name: "Esc twice (input devices)",
        ok: Some(false),
        detail: "Cannot read /dev/input: Esc twice works only while the Freefall window has focus.".into(),
        fix: Some(fix),
    }
}

pub fn tray_host(watcher: Option<bool>, desktop: &str) -> Check {
    let gnome = desktop.to_ascii_lowercase().contains("gnome");
    match watcher {
        Some(true) => Check { name: "Tray icon", ok: Some(true), detail: "A tray host is running.".into(), fix: None },
        _ => Check {
            name: "Tray icon",
            ok: Some(false),
            detail: "No StatusNotifierItem host: the tray icon will not show. Open Freefall from the app grid instead.".into(),
            fix: Some(if gnome {
                "sudo apt install gnome-shell-extension-appindicator, then enable it in Extensions".into()
            } else {
                "Sway: add a tray to waybar (\"tray\" module). Others: enable the system tray applet.".into()
            }),
        },
    }
}

pub fn speech(engine: Option<&str>) -> Check {
    match engine {
        Some(e) => Check { name: "Spoken replies", ok: Some(true), detail: format!("Spoken with {e}."), fix: None },
        None => Check {
            name: "Spoken replies",
            ok: Some(false),
            detail: "No speech engine: replies are shown, not spoken.".into(),
            fix: Some("sudo apt install speech-dispatcher (or espeak-ng)".into()),
        },
    }
}

fn run(prog: &str, args: &[&str]) -> Option<String> {
    let out = Command::new(prog).args(args).output().ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

pub fn wayland() -> bool {
    std::env::var_os("WAYLAND_DISPLAY").is_some() || std::env::var("XDG_SESSION_TYPE").map(|t| t == "wayland").unwrap_or(false)
}

pub fn input_readable() -> bool {
    let Ok(dir) = std::fs::read_dir("/dev/input") else { return false };
    dir.flatten()
        .filter(|e| e.file_name().to_string_lossy().starts_with("event"))
        .any(|e| std::fs::File::open(e.path()).is_ok())
}

pub fn in_input_group() -> bool {
    run("id", &["-nG"]).map(|g| g.split_whitespace().any(|g| g == "input")).unwrap_or(false)
}

pub fn gsettings_a11y() -> Option<bool> {
    run("gsettings", &["get", "org.gnome.desktop.interface", "toolkit-accessibility"]).and_then(|o| parse_gsettings_bool(&o))
}

pub fn enable_a11y() -> Result<(), String> {
    let st = Command::new("gsettings")
        .args(["set", "org.gnome.desktop.interface", "toolkit-accessibility", "true"])
        .status()
        .map_err(|e| format!("cannot run gsettings: {e}"))?;
    if st.success() { Ok(()) } else { Err("gsettings refused the change".into()) }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_say_what_to_fix() {
        assert_eq!(parse_gsettings_bool("true\n"), Some(true));
        assert_eq!(parse_gsettings_bool("No such schema"), None);
        assert_eq!(accessibility(Some(false), Some(true)).ok, Some(true));
        let off = accessibility(Some(false), None);
        assert_eq!(off.ok, Some(false));
        assert!(off.fix.unwrap().contains("toolkit-accessibility true"));
        assert_eq!(accessibility(None, None).ok, None);

        let p = portals(true, Some(5), Some(2), None);
        assert_eq!(p.ok, Some(true));
        assert!(p.fix.unwrap().contains("--talk-start"));
        assert_eq!(portals(true, None, None, None).ok, Some(false));
        assert_eq!(portals(false, None, None, None).ok, Some(true));

        assert!(input_devices(false, false, true).fix.unwrap().contains("usermod -aG input"));
        assert!(input_devices(false, true, true).fix.unwrap().contains("log out"));
        assert_eq!(input_devices(false, false, false).ok, Some(true));

        assert!(tray_host(Some(false), "ubuntu:GNOME").fix.unwrap().contains("appindicator"));
        assert!(tray_host(None, "sway").fix.unwrap().contains("waybar"));
        assert_eq!(speech(Some("espeak-ng")).ok, Some(true));
    }
}
