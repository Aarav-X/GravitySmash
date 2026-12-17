//! The push-to-talk shortcut: `ctrl+space` (the default) or any
//! `mod+mod+KEY` string the user types in Settings > Shortcuts.
//!
//! Parsing is OS-neutral and tested everywhere; the Windows platform layer
//! maps the virtual-key code to `GetAsyncKeyState`.

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct TalkKeys {
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    pub win: bool,
    /// Windows virtual-key code (VK_SPACE = 0x20, 'A' = 0x41, ...).
    pub vk: u32,
}

/// Parse `ctrl+space`, `alt+shift+d`, ... Returns `None` unless there is at
/// least one modifier and a known key (a bare key would fire while typing).
pub fn parse_talk(s: &str) -> Option<TalkKeys> {
    let parts: Vec<&str> = s.split('+').map(str::trim).filter(|p| !p.is_empty()).collect();
    if parts.len() < 2 {
        return None;
    }
    let (key, mods) = parts.split_last()?;
    let mut k = TalkKeys::default();
    for m in mods {
        match m.to_ascii_lowercase().as_str() {
            "ctrl" | "control" => k.ctrl = true,
            "alt" | "option" => k.alt = true,
            "shift" => k.shift = true,
            "win" | "super" | "cmd" => k.win = true,
            _ => return None,
        }
    }
    let key_lc = key.to_ascii_lowercase();
    k.vk = match key_lc.as_str() {
        "space" => 0x20,
        "enter" | "return" => 0x0D,
        "tab" => 0x09,
        "backspace" => 0x08,
        "esc" | "escape" => 0x1B,
        _ if key_lc.len() == 1 => {
            let b = key_lc.as_bytes()[0];
            if b.is_ascii_alphanumeric() {
                b.to_ascii_uppercase() as u32
            } else {
                return None;
            }
        }
        _ => return None,
    };
    Some(k)
}

/// "ctrl+space" -> "Ctrl + Space", for the hint under the ask field.
pub fn display_talk(s: &str) -> String {
    if parse_talk(s).is_none() {
        return s.trim().to_string();
    }
    s.split('+')
        .map(str::trim)
        .filter(|p| !p.is_empty())
        .map(|p| match p.to_ascii_lowercase().as_str() {
            "ctrl" | "control" => "Ctrl".to_string(),
            "alt" | "option" => "Alt".to_string(),
            "shift" => "Shift".to_string(),
            "win" | "super" | "cmd" => "Win".to_string(),
            "space" => "Space".to_string(),
            "enter" | "return" => "Enter".to_string(),
            "tab" => "Tab".to_string(),
            "backspace" => "Backspace".to_string(),
            "esc" | "escape" => "Esc".to_string(),
            other => other.to_ascii_uppercase(),
        })
        .collect::<Vec<_>>()
        .join(" + ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_shortcut_parses_to_ctrl_space() {
        let k = parse_talk("ctrl+space").unwrap();
        assert!(k.ctrl && !k.alt && !k.shift && !k.win);
        assert_eq!(k.vk, 0x20);
        assert_eq!(display_talk("ctrl+space"), "Ctrl + Space");
    }

    #[test]
    fn letters_and_multiple_modifiers() {
        let k = parse_talk("Alt + Shift + d").unwrap();
        assert!(k.alt && k.shift && !k.ctrl);
        assert_eq!(k.vk, 'D' as u32);
        assert_eq!(display_talk("alt+shift+d"), "Alt + Shift + D");
    }

    #[test]
    fn bare_or_unknown_keys_are_refused() {
        assert!(parse_talk("space").is_none());
        assert!(parse_talk("ctrl+").is_none());
        assert!(parse_talk("hyper+space").is_none());
        assert!(parse_talk("ctrl+f13").is_none());
        assert!(parse_talk("").is_none());
    }
}
