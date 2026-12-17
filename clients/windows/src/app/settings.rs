//! What the app remembers between runs, in `%APPDATA%\Freefall\windows-app.txt`
//! as `key=value` lines. No keys, transcripts or tasks are ever kept here.

use freefall_client_core::protocol::{DEFAULT_BRAIN_URL, Mode};

#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub brain: String,
    /// Dry-run, Background or Guide. Drive needs a consent flow this app
    /// does not have yet, so it is never stored or offered.
    pub mode: Mode,
    /// Private mode: the one app Freefall sees and acts in (its executable
    /// name, `notepad`). None: the full screen, and nothing to act in.
    pub private: Option<String>,
    /// Live answers aloud.
    pub speak: bool,
    /// The microphone and the speaker, as (Windows endpoint id, name);
    /// None: the Windows default.
    pub mic: Option<(String, String)>,
    pub speaker: Option<(String, String)>,
    /// The user allowed Drive mode (Freefall moves the real pointer and
    /// types): asked once, in the window, before Drive is first used.
    pub drive_consent: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            brain: DEFAULT_BRAIN_URL.into(),
            mode: Mode::DryRun,
            private: None,
            speak: true,
            mic: None,
            speaker: None,
            drive_consent: false,
        }
    }
}

impl Settings {
    /// Unknown keys and bad values keep the default: an old or hand-edited
    /// file never stops the app from starting.
    pub fn parse(text: &str) -> Settings {
        let mut s = Settings::default();
        for line in text.lines() {
            let Some((key, value)) = line.split_once('=') else {
                continue;
            };
            let value = value.trim();
            match key.trim() {
                "brain" if !value.is_empty() => s.brain = value.to_string(),
                "mode" => {
                    if let Some(m) = Mode::parse(value) {
                        s.mode = m;
                    }
                }
                "private" => s.private = (!value.is_empty()).then(|| value.to_string()),
                "speak" => s.speak = value != "false",
                "mic" => s.mic = device(value),
                "speaker" => s.speaker = device(value),
                "drive" => s.drive_consent = value == "allowed",
                _ => {}
            }
        }
        s.fix();
        s
    }

    pub fn render(&self) -> String {
        let dev =
            |d: &Option<(String, String)>| d.as_ref().map(|(id, name)| format!("{id}|{name}")).unwrap_or_default();
        format!(
            "brain={}\nmode={}\nprivate={}\nspeak={}\nmic={}\nspeaker={}\ndrive={}\n",
            self.brain,
            self.mode.as_str(),
            self.private.as_deref().unwrap_or_default(),
            self.speak,
            dev(&self.mic),
            dev(&self.speaker),
            if self.drive_consent { "allowed" } else { "off" }
        )
    }

    /// A device's name for the window, or "Default".
    pub fn device_name(d: &Option<(String, String)>) -> String {
        d.as_ref().map_or_else(|| "Default".into(), |(_, name)| name.clone())
    }

    /// Background acts in one app only: without one it would refuse every
    /// action (#1155), so it falls back to Dry-run.
    /// Background acts in one app only, and Drive only with the user's
    /// consent: otherwise Dry-run. Drive may use the full screen; sharing
    /// one app keeps its real pointer and keys inside that app.
    pub fn fix(&mut self) {
        if self.mode == Mode::Background && self.private.is_none() || self.mode == Mode::Drive && !self.drive_consent {
            self.mode = Mode::DryRun;
        }
    }

    /// The scope in words, for the footer.
    pub fn sharing(&self) -> String {
        match &self.private {
            Some(app) => format!("Only {app}"),
            None => "Full screen".into(),
        }
    }
}

/// `id|name`, as `render` writes it; an id without a name keeps the id.
fn device(value: &str) -> Option<(String, String)> {
    let (id, name) = value.split_once('|').unwrap_or((value, value));
    (!id.trim().is_empty()).then(|| (id.trim().to_string(), name.trim().to_string()))
}

/// "Microphone (HD Pro Webcam C920)" reads as "HD Pro Webcam C920".
pub fn short_device_name(name: &str) -> String {
    for kind in ["Microphone", "Speakers", "Headphones", "Headset", "Line"] {
        if let Some(rest) = name.strip_prefix(kind).map(str::trim)
            && let Some(inner) = rest.strip_prefix('(').and_then(|r| r.strip_suffix(')'))
        {
            return inner.to_string();
        }
    }
    name.to_string()
}

/// The apps the user can share, from the executable paths of the visible
/// top-level windows: by name, once each, sorted, without Freefall itself.
/// Windows Terminal is left out because Private mode refuses it (its tabs
/// hold other programs), and so are the hosts that only frame other apps.
pub fn app_choices(windows: &[(String, bool)], own: &str) -> Vec<(String, bool)> {
    let skip = [
        "explorer",
        "SearchHost",
        "ShellExperienceHost",
        "StartMenuExperienceHost",
        "TextInputHost",
        "WindowsTerminal",
    ];
    let mut apps: Vec<(String, bool)> = Vec::new();
    for (path, on_screen) in windows {
        if crate::winlist::is_frame_host_image(path) {
            continue;
        }
        let Some(file) = path.rsplit(['\\', '/']).next() else {
            continue;
        };
        let stem = file
            .strip_suffix(".exe")
            .or_else(|| file.strip_suffix(".EXE"))
            .unwrap_or(file);
        if stem.is_empty() || stem.eq_ignore_ascii_case(own) || skip.iter().any(|s| stem.eq_ignore_ascii_case(s)) {
            continue;
        }
        match apps.iter_mut().find(|(n, _)| n.eq_ignore_ascii_case(stem)) {
            Some((_, seen)) => *seen |= on_screen,
            None => apps.push((stem.to_string(), *on_screen)),
        }
    }
    apps.sort_by_key(|(n, _)| n.to_lowercase());
    apps
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_and_safe_defaults() {
        let s = Settings {
            mode: Mode::Background,
            private: Some("notepad".into()),
            speak: false,
            mic: Some((
                "{0.0.1.00000000}.{abc}".into(),
                "Microphone (HD Pro Webcam C920)".into(),
            )),
            ..Settings::default()
        };
        assert_eq!(Settings::parse(&s.render()), s);
        assert_eq!(Settings::device_name(&s.speaker), "Default");
        assert_eq!(
            short_device_name("Microphone (HD Pro Webcam C920)"),
            "HD Pro Webcam C920"
        );
        assert_eq!(short_device_name("Speakers (Realtek(R) Audio)"), "Realtek(R) Audio");
        assert_eq!(short_device_name("USB Audio"), "USB Audio");
        assert_eq!(Settings::parse(""), Settings::default());
        assert_eq!(Settings::parse("mode=drive\nnonsense\nspeak=maybe").mode, Mode::DryRun);
        assert_eq!(
            Settings::parse("mode=drive\nprivate=notepad").mode,
            Mode::DryRun,
            "drive needs consent"
        );
        let drive = Settings::parse("mode=drive\nprivate=notepad\ndrive=allowed");
        assert_eq!((drive.mode, drive.drive_consent), (Mode::Drive, true));
        assert_eq!(Settings::parse(&drive.render()), drive);
        assert_eq!(
            Settings::parse("mode=drive\ndrive=allowed").mode,
            Mode::Drive,
            "Drive may use the full screen"
        );
        assert!(Settings::parse("speak=maybe").speak);
        let no_app = Settings::parse("mode=background\nprivate=");
        assert_eq!(
            (no_app.mode, no_app.private.clone()),
            (Mode::DryRun, None),
            "background needs an app"
        );
        assert_eq!(no_app.sharing(), "Full screen");
        assert_eq!(s.sharing(), "Only notepad");
    }

    #[test]
    fn apps_to_share_are_named_once_without_freefall_or_terminals() {
        let windows = [
            (r"C:\Windows\System32\notepad.exe", false),
            (r"C:\Windows\notepad.exe", true),
            (
                r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal\WindowsTerminal.exe",
                true,
            ),
            (r"C:\Users\a\AppData\Local\freefall-run\freefall-app.exe", true),
            (r"C:\Windows\System32\ApplicationFrameHost.exe", true),
            (r"C:\Windows\explorer.exe", true),
            (r"C:\Program Files\Google\Chrome\Application\chrome.exe", false),
        ]
        .map(|(p, on)| (p.to_string(), on));
        assert_eq!(
            app_choices(&windows, "freefall-app"),
            [("chrome".to_string(), false), ("notepad".to_string(), true)],
            "chrome is only minimized; notepad has a window on screen"
        );
    }
}
