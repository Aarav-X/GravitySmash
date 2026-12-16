use std::env;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use freefall_client_core::backend::Launcher;

pub const REFUSED: &str = "open_scheme_refused: use an HTTP or HTTPS link or a mailto draft";
pub const INVALID: &str = "open_invalid_url: check the address and encode spaces as %20";
pub const NOT_FOUND: &str = "open_not_found: no app or folder by that name";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Resolved {
    Url(String),
    Path(PathBuf),
    Desktop { path: PathBuf, id: String },
}

pub fn has_scheme(s: &str) -> bool {
    let Some((scheme, _)) = s.split_once(':') else {
        return false;
    };
    let mut bytes = scheme.bytes();
    match bytes.next() {
        Some(b) if b.is_ascii_alphabetic() => {}
        _ => return false,
    }
    bytes.all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'-' | b'.'))
}

fn hex(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn decoded_is_printable(s: &str) -> bool {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            let Some(hi) = bytes.get(i + 1).copied().and_then(hex) else {
                return false;
            };
            let Some(lo) = bytes.get(i + 2).copied().and_then(hex) else {
                return false;
            };
            out.push(hi * 16 + lo);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).chars().all(|c| !c.is_control())
}

fn invalid_port(port: &str) -> bool {
    if port.is_empty() || !port.bytes().all(|b| b.is_ascii_digit()) {
        return true;
    }
    match port.parse::<u32>() {
        Ok(n) => n == 0 || n > 65535,
        Err(_) => true,
    }
}

pub fn validate_link(target: &str) -> Result<(), String> {
    if target
        .chars()
        .any(|c| c.is_whitespace() || matches!(c, '\\' | '"' | '<' | '>'))
        || !decoded_is_printable(target)
    {
        return Err(INVALID.into());
    }
    let (scheme, rest) = target.split_once(':').ok_or_else(|| INVALID.to_string())?;
    let low = scheme.to_ascii_lowercase();
    if !matches!(low.as_str(), "http" | "https" | "mailto") {
        return Err(REFUSED.into());
    }
    if low == "mailto" {
        if rest.starts_with("//") || rest.contains('#') {
            return Err(INVALID.into());
        }
        let (path, query) = match rest.split_once('?') {
            Some((p, q)) => (p, Some(q)),
            None => (rest, None),
        };
        let Some((local, domain)) = path.split_once('@') else {
            return Err(INVALID.into());
        };
        let bad_local = local.is_empty()
            || local
                .chars()
                .any(|c| matches!(c, '@' | '/' | ':' | ',' | ';' | '?' | '&' | '%'));
        let bad_domain = domain.is_empty()
            || !domain
                .chars()
                .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.' | '-'));
        if path.matches('@').count() != 1 || bad_local || bad_domain {
            return Err(INVALID.into());
        }
        if let Some(query) = query
            && !query.is_empty()
        {
            for field in query.split('&') {
                let Some((key, _)) = field.split_once('=') else {
                    return Err(INVALID.into());
                };
                if !matches!(key.to_ascii_lowercase().as_str(), "subject" | "body") {
                    return Err(INVALID.into());
                }
            }
        }
        return Ok(());
    }
    let Some(after) = rest.strip_prefix("//") else {
        return Err(INVALID.into());
    };
    let end = after.find(['/', '?', '#']).unwrap_or(after.len());
    let netloc = &after[..end];
    if netloc.is_empty()
        || netloc.contains('@')
        || netloc.contains('%')
        || netloc.ends_with(':')
        || netloc.chars().any(|c| c.is_whitespace())
    {
        return Err(INVALID.into());
    }
    if let Some(bracketed) = netloc.strip_prefix('[') {
        let Some(close) = bracketed.find(']') else {
            return Err(INVALID.into());
        };
        if close == 0 {
            return Err(INVALID.into());
        }
        let tail = &bracketed[close + 1..];
        if !tail.is_empty() {
            let Some(port) = tail.strip_prefix(':') else {
                return Err(INVALID.into());
            };
            if invalid_port(port) {
                return Err(INVALID.into());
            }
        }
        return Ok(());
    }
    let mut parts = netloc.split(':');
    let host = parts.next().unwrap_or_default();
    if host.is_empty() {
        return Err(INVALID.into());
    }
    if let Some(port) = parts.next() {
        if parts.next().is_some() || invalid_port(port) {
            return Err(INVALID.into());
        }
    }
    Ok(())
}

fn user_dirs(home: &Path, config_home: &Path) -> Vec<(String, PathBuf)> {
    let text = fs::read_to_string(config_home.join("user-dirs.dirs")).unwrap_or_default();
    let mut out = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with('#') {
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let key = key.trim();
        if !key.starts_with("XDG_") || !key.ends_with("_DIR") {
            continue;
        }
        let value = value.trim().trim_matches('"');
        if let Some(rest) = value.strip_prefix("$HOME") {
            let path = if rest.is_empty() {
                home.to_path_buf()
            } else {
                home.join(rest.trim_start_matches('/'))
            };
            out.push((key.to_string(), path));
        } else if value.starts_with('/') {
            out.push((key.to_string(), PathBuf::from(value)));
        }
    }
    out
}

fn folder_alias(name: &str) -> Option<(&'static str, &'static str)> {
    match name {
        "download" | "downloads" => Some(("XDG_DOWNLOAD_DIR", "Downloads")),
        "document" | "documents" => Some(("XDG_DOCUMENTS_DIR", "Documents")),
        "desktop" => Some(("XDG_DESKTOP_DIR", "Desktop")),
        "music" => Some(("XDG_MUSIC_DIR", "Music")),
        "picture" | "pictures" => Some(("XDG_PICTURES_DIR", "Pictures")),
        "video" | "videos" => Some(("XDG_VIDEOS_DIR", "Videos")),
        "public" => Some(("XDG_PUBLICSHARE_DIR", "Public")),
        "template" | "templates" => Some(("XDG_TEMPLATES_DIR", "Templates")),
        _ => None,
    }
}

fn collect_desktop_files(dir: &Path, out: &mut Vec<PathBuf>, depth: u8) {
    if depth > 6 {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    for path in paths {
        if path.is_dir() {
            collect_desktop_files(&path, out, depth + 1);
        } else if path.extension().and_then(OsStr::to_str) == Some("desktop") {
            out.push(path);
        }
    }
}

fn desktop_names(path: &Path) -> Option<Vec<String>> {
    let text = fs::read_to_string(path).ok()?;
    let mut in_entry = false;
    let mut seen_entry = false;
    let mut names = Vec::new();
    let mut kind = None;
    let mut hidden = false;
    let mut no_display = false;
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with('[') && line.ends_with(']') {
            in_entry = line == "[Desktop Entry]";
            if in_entry {
                seen_entry = true;
            }
            continue;
        }
        if !in_entry || line.starts_with('#') {
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let key = key.trim();
        let value = value.trim();
        if key == "Name" || (key.starts_with("Name[") && key.ends_with(']')) {
            if !value.is_empty() {
                names.push(value.to_string());
            }
        } else if key == "Type" {
            kind = Some(value.to_string());
        } else if key == "Hidden" {
            hidden = value.eq_ignore_ascii_case("true");
        } else if key == "NoDisplay" {
            no_display = value.eq_ignore_ascii_case("true");
        }
    }
    if !seen_entry || hidden || no_display || kind.as_deref().is_some_and(|k| k != "Application") {
        return None;
    }
    Some(names)
}

fn desktop_id(root: &Path, path: &Path) -> Option<String> {
    let rel = path.strip_prefix(root).ok()?;
    let parts: Vec<String> = rel
        .components()
        .map(|c| c.as_os_str().to_string_lossy().to_string())
        .collect();
    Some(parts.join("-"))
}

fn find_desktop(name: &str, data_home: &Path, data_dirs: &[PathBuf]) -> Option<Resolved> {
    let wanted = name.trim().to_ascii_lowercase();
    let wanted_stem = wanted.strip_suffix(".desktop").unwrap_or(&wanted);
    let mut roots = vec![data_home.join("applications")];
    for dir in data_dirs {
        roots.push(dir.join("applications"));
    }
    for (root, file) in roots.iter().flat_map(|root| {
        let mut direct = Vec::new();
        collect_desktop_files(root, &mut direct, 0);
        direct.into_iter().map(move |f| (root.clone(), f))
    }) {
        let Some(id) = desktop_id(&root, &file) else {
            continue;
        };
        let stem = file
            .file_stem()
            .and_then(OsStr::to_str)
            .unwrap_or_default()
            .to_ascii_lowercase();
        let id_low = id.to_ascii_lowercase();
        let file_low = file
            .file_name()
            .and_then(OsStr::to_str)
            .unwrap_or_default()
            .to_ascii_lowercase();
        let Some(names) = desktop_names(&file) else {
            continue;
        };
        if stem == wanted_stem
            || id_low == wanted
            || id_low == format!("{wanted_stem}.desktop")
            || file_low == format!("{wanted_stem}.desktop")
            || names.iter().any(|n| n.to_ascii_lowercase() == wanted)
        {
            return Some(Resolved::Desktop { path: file, id });
        }
    }
    None
}

fn env_paths(name: &str, fallback: &str) -> Vec<PathBuf> {
    match env::var(name) {
        Ok(value) if !value.is_empty() => env::split_paths(&value).collect(),
        _ => env::split_paths(fallback).collect(),
    }
}

fn folder_in(parent: &Path, wanted: &str) -> Option<PathBuf> {
    let mut ci = None;
    let mut paths: Vec<PathBuf> = fs::read_dir(parent).ok()?.flatten().map(|e| e.path()).collect();
    paths.sort();
    for path in paths {
        if !path.is_dir() {
            continue;
        }
        let Some(name) = path.file_name().and_then(OsStr::to_str) else {
            continue;
        };
        if name.starts_with('.') && !wanted.starts_with('.') {
            continue;
        }
        if name == wanted {
            return Some(path);
        }
        if ci.is_none() && name.to_ascii_lowercase() == wanted.to_ascii_lowercase() {
            ci = Some(path);
        }
    }
    ci
}

fn find_folder(name: &str, home: &Path, config_home: &Path) -> Option<PathBuf> {
    if let Some(found) = folder_in(home, name) {
        return Some(found);
    }
    let mut roots = vec![home.join("Desktop"), home.join("Documents"), home.join("Downloads")];
    for (key, path) in user_dirs(home, config_home) {
        if matches!(
            key.as_str(),
            "XDG_DESKTOP_DIR" | "XDG_DOCUMENTS_DIR" | "XDG_DOWNLOAD_DIR"
        ) {
            roots.push(path);
        }
    }
    roots.sort();
    roots.dedup();
    roots.into_iter().find_map(|root| folder_in(&root, name))
}

pub fn resolve_in(
    target: &str,
    home: &Path,
    config_home: &Path,
    data_home: &Path,
    data_dirs: &[PathBuf],
) -> Result<Resolved, String> {
    let name = target.trim();
    if name.is_empty() {
        return Err(NOT_FOUND.into());
    }
    if has_scheme(name) {
        validate_link(name)?;
        return Ok(Resolved::Url(name.to_string()));
    }
    if name == "~" {
        return Ok(Resolved::Path(home.to_path_buf()));
    }
    if let Some(rest) = name.strip_prefix("~/") {
        let path = home.join(rest);
        if path.exists() {
            return Ok(Resolved::Path(path));
        }
        return Err(NOT_FOUND.into());
    }
    let path = PathBuf::from(name);
    if path.is_absolute() || name.contains('/') {
        if path.exists() {
            return Ok(Resolved::Path(path));
        }
        let relative = home.join(name);
        if relative.exists() {
            return Ok(Resolved::Path(relative));
        }
        return Err(NOT_FOUND.into());
    }
    let low = name.to_ascii_lowercase();
    let stripped = low.strip_suffix('/').unwrap_or(&low);
    let stripped = stripped
        .strip_prefix("my ")
        .or_else(|| stripped.strip_prefix("the "))
        .unwrap_or(stripped);
    let folder_name = stripped.strip_suffix(" folder").unwrap_or(stripped);
    if matches!(folder_name, "home" | "home directory") {
        return Ok(Resolved::Path(home.to_path_buf()));
    }
    if let Some((key, default_name)) = folder_alias(folder_name) {
        let dirs = user_dirs(home, config_home);
        let found = dirs
            .iter()
            .find(|(k, _)| k == key)
            .map(|(_, p)| p.clone())
            .unwrap_or_else(|| home.join(default_name));
        if found.exists() {
            return Ok(Resolved::Path(found));
        }
        return Err(NOT_FOUND.into());
    }
    if let Some(found) = find_desktop(name, data_home, data_dirs) {
        return Ok(found);
    }
    if let Some(found) = find_folder(folder_name, home, config_home) {
        return Ok(Resolved::Path(found));
    }
    Err(NOT_FOUND.into())
}

fn run_status(mut cmd: Command, label: &str) -> Result<(), String> {
    let status = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("bad_command: cannot run {label}: {e}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!(
            "bad_command: {label} exited with {}",
            status.code().unwrap_or(-1)
        ))
    }
}

fn xdg_open(target: &OsStr) -> Result<(), String> {
    let mut gio = Command::new("gio");
    gio.arg("open").arg(target);
    match run_status(gio, "gio open") {
        Ok(()) => Ok(()),
        Err(first) => {
            let mut cmd = Command::new("xdg-open");
            cmd.arg(target);
            run_status(cmd, "xdg-open").map_err(|second| format!("{first}; {second}"))
        }
    }
}

fn launch_desktop(path: &Path, id: &str) -> Result<(), String> {
    let mut gio = Command::new("gio");
    gio.arg("launch").arg(path);
    match run_status(gio, "gio launch") {
        Ok(()) => Ok(()),
        Err(first) => {
            let mut gtk = Command::new("gtk-launch");
            gtk.arg(id);
            run_status(gtk, "gtk-launch").map_err(|second| format!("{first}; {second}"))
        }
    }
}

pub fn open_in(
    target: &str,
    home: &Path,
    config_home: &Path,
    data_home: &Path,
    data_dirs: &[PathBuf],
) -> Result<(), String> {
    match resolve_in(target, home, config_home, data_home, data_dirs)? {
        Resolved::Url(url) => xdg_open(OsStr::new(&url)),
        Resolved::Path(path) => xdg_open(path.as_os_str()),
        Resolved::Desktop { path, id } => launch_desktop(&path, &id),
    }
}

pub struct LinuxLauncher;

impl Launcher for LinuxLauncher {
    fn open(&mut self, target: &str) -> Result<&'static str, String> {
        let home = env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/"));
        let config_home = env::var_os("XDG_CONFIG_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".config"));
        let data_home = env::var_os("XDG_DATA_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".local/share"));
        let data_dirs = env_paths("XDG_DATA_DIRS", "/usr/local/share:/usr/share");
        open_in(target, &home, &config_home, &data_home, &data_dirs)?;
        Ok("system-open")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmpdir(tag: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!("freefall-open-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn validates_links_like_the_brain() {
        for ok in [
            "https://example.org/a",
            "http://example.org:8080/a",
            "https://example.org/a!",
            "HTTPS://example.org",
            "mailto:me@example.org?subject=Hi%20there&body=Hello",
        ] {
            assert_eq!(validate_link(ok), Ok(()), "{ok}");
        }
        assert!(
            validate_link("file:///tmp/test")
                .unwrap_err()
                .starts_with("open_scheme_refused")
        );
        assert!(
            validate_link("ftp://example.org")
                .unwrap_err()
                .starts_with("open_scheme_refused")
        );
        for bad in [
            "https:///missing",
            "http://user@example.org",
            "https://example.org:99999",
            "https://example.org/%00",
            "https://example.org/%zz",
            "mailto://other@example.org",
            "mailto:a@example.org?attach=example",
            "mailto:a@example.org?subject=test%0D%0Aheader",
            "mailto:missing",
        ] {
            assert!(validate_link(bad).unwrap_err().starts_with("open_invalid_url"), "{bad}");
        }
    }

    #[test]
    fn resolves_folders_paths_and_apps() {
        let root = tmpdir("resolve");
        let home = root.join("home");
        let config = home.join(".config");
        let data_home = home.join(".local/share");
        let data = root.join("share");
        fs::create_dir_all(home.join("Downloads")).unwrap();
        fs::create_dir_all(home.join("coding/freefall")).unwrap();
        fs::create_dir_all(home.join("Documents/Reports")).unwrap();
        fs::create_dir_all(config.join("freefall")).unwrap();
        fs::create_dir_all(data_home.join("applications")).unwrap();
        fs::create_dir_all(data.join("applications")).unwrap();
        fs::write(config.join("user-dirs.dirs"), "XDG_DOWNLOAD_DIR=\"$HOME/Downloads\"\n").unwrap();
        fs::write(
            data.join("applications/org.gnome.Nautilus.desktop"),
            "[Desktop Entry]\nType=Application\nName=Files\nExec=nautilus\n",
        )
        .unwrap();
        assert_eq!(
            resolve_in("Downloads", &home, &config, &data_home, std::slice::from_ref(&data)),
            Ok(Resolved::Path(home.join("Downloads")))
        );
        assert_eq!(
            resolve_in(
                "my Downloads folder",
                &home,
                &config,
                &data_home,
                std::slice::from_ref(&data)
            ),
            Ok(Resolved::Path(home.join("Downloads")))
        );
        assert_eq!(
            resolve_in(
                "Downloads folder",
                &home,
                &config,
                &data_home,
                std::slice::from_ref(&data)
            ),
            Ok(Resolved::Path(home.join("Downloads")))
        );
        assert_eq!(
            resolve_in(
                "https://example.org",
                &home,
                &config,
                &data_home,
                std::slice::from_ref(&data)
            ),
            Ok(Resolved::Url("https://example.org".into()))
        );
        let found = resolve_in("Files", &home, &config, &data_home, std::slice::from_ref(&data)).unwrap();
        assert!(matches!(found, Resolved::Desktop { id, .. } if id == "org.gnome.Nautilus.desktop"));
        assert_eq!(
            resolve_in("coding", &home, &config, &data_home, &[data.clone()]),
            Ok(Resolved::Path(home.join("coding")))
        );
        assert_eq!(
            resolve_in("Coding folder", &home, &config, &data_home, &[data.clone()]),
            Ok(Resolved::Path(home.join("coding")))
        );
        assert_eq!(
            resolve_in("reports", &home, &config, &data_home, &[data.clone()]),
            Ok(Resolved::Path(home.join("Documents/Reports")))
        );
        assert_eq!(
            resolve_in("coding/freefall", &home, &config, &data_home, &[data.clone()]),
            Ok(Resolved::Path(home.join("coding/freefall")))
        );
        assert_eq!(
            resolve_in("Missing", &home, &config, &data_home, &[data]),
            Err(NOT_FOUND.into())
        );
        let _ = fs::remove_dir_all(root);
    }
}
