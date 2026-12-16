//! What the app keeps between runs, in `%APPDATA%\Freefall`: settings
//! (consent, mode, companion) and the task history. Plain JSON; a missing
//! or unreadable file means defaults, never an error.

use std::path::{Path, PathBuf};

use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};

use super::disclosure::Consent;
use super::model::{HISTORY_LIMIT, Record};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// The plain flag an earlier version kept for its first-run card; read
    /// once into `disclosure` and never written again.
    #[serde(skip_serializing)]
    pub consent: bool,
    /// The companies named in the disclosure the user accepted.
    pub disclosure: Consent,
    /// The first-run window was finished.
    pub onboarded: bool,
    /// Where an unfinished first run left off (`onboarding::Step::key`).
    pub onboarding_step: Option<String>,
    /// The planner, as `brain::PROVIDERS` names it, and its model id.
    pub provider: String,
    pub model: String,
    pub mode: Mode,
    /// Show the Drop beside the pointer.
    pub show_companion: bool,
    /// The Drop follows the pointer when idle (else it stays where it is).
    pub follow_pointer: bool,
    /// Start the brain when nothing answers at the brain URL.
    pub start_brain: bool,
    pub brain: String,
    /// The interface language; Chinese unless the user picks English.
    pub language: super::i18n::Lang,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            consent: false,
            disclosure: Consent::default(),
            onboarded: false,
            onboarding_step: None,
            provider: "OpenAI".into(),
            model: "gpt-6-luna".into(),
            mode: Mode::DryRun,
            show_companion: true,
            follow_pointer: true,
            start_brain: true,
            brain: freefall_client_core::protocol::DEFAULT_BRAIN_URL.to_string(),
            language: super::i18n::Lang::Zh,
        }
    }
}

impl Settings {
    pub fn sanitized(mut self) -> Settings {
        // Drive needs a consent flow the app does not have yet.
        if self.mode == Mode::Drive {
            self.mode = Mode::DryRun;
        }
        if self.consent && self.disclosure.accepted.is_none() {
            // That card named no company: it covers a setup that sends nothing.
            self.disclosure = Consent::from_legacy(true, &[]);
        }
        self.consent = false;
        // A provider this version does not offer (or a typo) falls back to the default.
        let p = super::brain::provider(&self.provider);
        if !p.name.eq_ignore_ascii_case(&self.provider) {
            self.provider = Settings::default().provider;
            self.model = Settings::default().model;
        } else {
            self.provider = p.name.to_string();
        }
        self
    }
}

pub struct Store {
    dir: PathBuf,
}

impl Store {
    pub fn new(dir: impl Into<PathBuf>) -> Store {
        Store { dir: dir.into() }
    }

    fn path(&self, name: &str) -> PathBuf {
        self.dir.join(name)
    }

    pub fn settings(&self) -> Settings {
        read(&self.path("settings.json"))
            .map(Settings::sanitized)
            .unwrap_or_default()
    }

    pub fn save_settings(&self, s: &Settings) {
        write(&self.dir, &self.path("settings.json"), s);
    }

    pub fn history(&self) -> Vec<Record> {
        read(&self.path("history.json")).unwrap_or_default()
    }

    pub fn save_history(&self, h: &[Record]) {
        write(&self.dir, &self.path("history.json"), &h[..h.len().min(HISTORY_LIMIT)]);
    }
}

fn read<T: for<'de> Deserialize<'de>>(p: &Path) -> Option<T> {
    serde_json::from_slice(&std::fs::read(p).ok()?).ok()
}

/// Write to a temporary file, then rename: a crash never leaves half a file.
fn write<T: Serialize + ?Sized>(dir: &Path, p: &Path, v: &T) {
    let Ok(bytes) = serde_json::to_vec_pretty(v) else {
        return;
    };
    let _ = std::fs::create_dir_all(dir);
    let tmp = p.with_extension("json.tmp");
    if std::fs::write(&tmp, bytes).is_ok() {
        let _ = std::fs::rename(&tmp, p);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_and_history_round_trip() {
        let dir = std::env::temp_dir().join(format!("freefall-store-{}", std::process::id()));
        let store = Store::new(&dir);
        assert_eq!(store.settings(), Settings::default());
        let mut s = Settings {
            mode: Mode::Guide,
            provider: "Anthropic".into(),
            model: "claude-haiku-5-5".into(),
            onboarded: true,
            ..Settings::default()
        };
        s.disclosure.accept(&["Anthropic".to_string()]);
        store.save_settings(&s);
        assert_eq!(store.settings(), s);
        let r = Record {
            title: "x".into(),
            started: 1,
            duration: 2.0,
            landed: true,
            steps: vec![],
            step_seconds: vec![],
            lines: vec![],
            mode: "Dry-run".into(),
        };
        store.save_history(std::slice::from_ref(&r));
        assert_eq!(store.history(), vec![r]);
        store.save_settings(&Settings {
            mode: Mode::Drive,
            ..Settings::default()
        });
        assert_eq!(store.settings().mode, Mode::DryRun, "drive is never restored");
        // An earlier version's plain consent flag, and a provider no longer offered.
        std::fs::write(
            dir.join("settings.json"),
            r#"{"consent": true, "provider": "ChatGPT plan"}"#,
        )
        .unwrap();
        let old = store.settings();
        assert!(old.disclosure.covers(&[]) && !old.disclosure.covers(&["OpenAI".to_string()]));
        assert_eq!(old.provider, "OpenAI");
        store.save_settings(&old);
        assert!(
            !std::fs::read_to_string(dir.join("settings.json"))
                .unwrap()
                .contains("\"consent\"")
        );
        let _ = std::fs::remove_dir_all(dir);
    }
}
