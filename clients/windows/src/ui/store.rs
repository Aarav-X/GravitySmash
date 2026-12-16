//! What the app keeps between runs, in `%APPDATA%\Freefall`: settings
//! (consent, mode, companion) and the task history. Plain JSON; a missing
//! or unreadable file means defaults, never an error.

use std::path::{Path, PathBuf};

use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};

use super::model::{HISTORY_LIMIT, Record};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// The user agreed to what is shared (the first-run card).
    pub consent: bool,
    pub mode: Mode,
    /// Show the Drop beside the pointer.
    pub show_companion: bool,
    /// The Drop follows the pointer when idle (else it stays where it is).
    pub follow_pointer: bool,
    /// Start the brain when nothing answers at the brain URL.
    pub start_brain: bool,
    pub brain: String,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            consent: false,
            mode: Mode::DryRun,
            show_companion: true,
            follow_pointer: true,
            start_brain: true,
            brain: freefall_client_core::protocol::DEFAULT_BRAIN_URL.to_string(),
        }
    }
}

impl Settings {
    pub fn sanitized(mut self) -> Settings {
        // Drive needs a consent flow the app does not have yet.
        if self.mode == Mode::Drive {
            self.mode = Mode::DryRun;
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
        let s = Settings {
            consent: true,
            mode: Mode::Guide,
            ..Settings::default()
        };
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
        let _ = std::fs::remove_dir_all(dir);
    }
}
