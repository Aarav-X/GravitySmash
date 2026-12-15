//! "Start at login": a freedesktop autostart entry at
//! `$XDG_CONFIG_HOME/autostart/freefall.desktop`.

use std::path::{Path, PathBuf};

/// Quote one Exec argument per the Desktop Entry spec: plain when it holds
/// no reserved character, else in double quotes with `"`, `` ` ``, `$` and
/// `\` escaped; a literal `%` is doubled.
pub fn exec_arg(arg: &str) -> String {
    let arg = arg.replace('%', "%%");
    let reserved = |c: char| " \t\n\"'\\><~|&;$*?#()`".contains(c);
    if !arg.is_empty() && !arg.chars().any(reserved) {
        return arg;
    }
    let mut out = String::from("\"");
    for c in arg.chars() {
        if matches!(c, '"' | '`' | '$' | '\\') {
            out.push('\\');
        }
        out.push(c);
    }
    out.push('"');
    out
}

pub fn desktop_entry(exe: &str) -> String {
    format!(
        "[Desktop Entry]\n\
         Type=Application\n\
         Name=Freefall\n\
         Comment=Voice and screen agent: tray icon, push to talk (hold Ctrl+Space)\n\
         Exec={} --background\n\
         Icon=freefall\n\
         Terminal=false\n\
         Categories=Utility;Accessibility;\n\
         X-GNOME-Autostart-enabled=true\n\
         X-GNOME-Autostart-Delay=3\n",
        exec_arg(exe)
    )
}

/// The app's own entry, named after its application id: the desktop portals
/// (GlobalShortcuts) identify a host app by it. Written at start when missing.
pub fn app_entry_path(data_home: &Path, app_id: &str) -> PathBuf {
    data_home.join("applications").join(format!("{app_id}.desktop"))
}

pub const ICON_SVG: &str = include_str!("../freefall.svg");

pub fn ensure_app_entry(data_home: &Path, app_id: &str, exe: &str) -> Result<bool, String> {
    let path = app_entry_path(data_home, app_id);
    let icon = data_home.join("icons/hicolor/scalable/apps/freefall.svg");
    if !icon.is_file() {
        if let Some(dir) = icon.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        }
        std::fs::write(&icon, ICON_SVG).map_err(|e| format!("cannot write {}: {e}", icon.display()))?;
    }
    if path.is_file() {
        return Ok(false);
    }
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    }
    let entry = desktop_entry(exe).replace(" --background\n", "\n").replace("X-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=3\n", "");
    std::fs::write(&path, entry).map_err(|e| format!("cannot write {}: {e}", path.display()))?;
    Ok(true)
}

/// `$XDG_DATA_HOME`, or `~/.local/share`.
pub fn data_home() -> PathBuf {
    match std::env::var_os("XDG_DATA_HOME") {
        Some(v) if Path::new(&v).is_absolute() => PathBuf::from(v),
        _ => crate::settings::home().join(".local/share"),
    }
}

pub fn autostart_path(config_home: &Path) -> PathBuf {
    config_home.join("autostart").join("freefall.desktop")
}

/// Write or remove the entry. `exe` is this binary's absolute path.
pub fn set(config_home: &Path, enabled: bool, exe: &str) -> Result<(), String> {
    let path = autostart_path(config_home);
    if !enabled {
        return match std::fs::remove_file(&path) {
            Ok(()) => Ok(()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(format!("cannot remove {}: {e}", path.display())),
        };
    }
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    }
    std::fs::write(&path, desktop_entry(exe)).map_err(|e| format!("cannot write {}: {e}", path.display()))
}

pub fn is_set(config_home: &Path) -> bool {
    autostart_path(config_home).is_file()
}

/// `$XDG_CONFIG_HOME`, or `~/.config`.
pub fn config_home() -> PathBuf {
    match std::env::var_os("XDG_CONFIG_HOME") {
        Some(v) if Path::new(&v).is_absolute() => PathBuf::from(v),
        _ => crate::settings::home().join(".config"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotes_exec_paths() {
        assert_eq!(exec_arg("/usr/bin/freefall-tray"), "/usr/bin/freefall-tray");
        assert_eq!(exec_arg("/home/a b/freefall-tray"), "\"/home/a b/freefall-tray\"");
        assert_eq!(exec_arg("/x/$HOME\\y"), "\"/x/\\$HOME\\\\y\"");
        assert_eq!(exec_arg("/x/100%"), "/x/100%%");
    }

    #[test]
    fn writes_and_removes_the_entry() {
        let dir = std::env::temp_dir().join(format!("freefall-autostart-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        set(&dir, true, "/opt/free fall/freefall-tray").unwrap();
        assert!(is_set(&dir));
        let text = std::fs::read_to_string(autostart_path(&dir)).unwrap();
        assert!(text.starts_with("[Desktop Entry]\n"));
        assert!(text.contains("Exec=\"/opt/free fall/freefall-tray\" --background\n"));
        set(&dir, false, "").unwrap();
        assert!(!is_set(&dir));
        set(&dir, false, "").unwrap(); // removing twice is fine
        assert!(ensure_app_entry(&dir, "dev.freefall.Tray", "/usr/bin/freefall-tray").unwrap());
        let app = std::fs::read_to_string(app_entry_path(&dir, "dev.freefall.Tray")).unwrap();
        assert!(app.contains("Exec=/usr/bin/freefall-tray\n") && !app.contains("Autostart"));
        assert!(dir.join("icons/hicolor/scalable/apps/freefall.svg").is_file());
        assert!(!ensure_app_entry(&dir, "dev.freefall.Tray", "/other").unwrap(), "an existing entry is kept");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
