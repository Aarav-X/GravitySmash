//! Task history: `%APPDATA%\Freefall\history.json`.
//!
//! Every finished task is one entry (title, when, how long, whether it
//! landed, the answer in words). The popover shows the latest three and
//! History shows the rest; clicking one puts its request back in the ask
//! field to run again. Only user requests are stored; a key is never here.

use serde::{Deserialize, Serialize};

use crate::config::history_path;

pub const KEEP: usize = 200;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct Entry {
    pub title: String,
    /// "done", "stopped" or "failed".
    pub state: String,
    pub started: f64,
    pub duration_s: f64,
    pub answer: Option<String>,
    pub provider: Option<String>,
}

impl Default for Entry {
    fn default() -> Self {
        Entry {
            title: String::new(),
            state: "done".into(),
            started: 0.0,
            duration_s: 0.0,
            answer: None,
            provider: None,
        }
    }
}

impl Entry {
    pub fn landed(&self) -> bool {
        self.state == "done"
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct History {
    pub entries: Vec<Entry>,
}

impl History {
    pub fn load() -> History {
        let Ok(text) = std::fs::read_to_string(history_path()) else {
            return History::default();
        };
        serde_json::from_str(&text).unwrap_or_default()
    }

    pub fn save(&self) -> Result<(), String> {
        let dir = crate::config::data_dir();
        std::fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        std::fs::write(history_path(), text).map_err(|e| format!("cannot write history: {e}"))
    }

    /// Add the newest entry at the front and keep the latest [`KEEP`].
    pub fn push(&mut self, entry: Entry) {
        if entry.title.trim().is_empty() {
            return;
        }
        self.entries.insert(0, entry);
        self.entries.truncate(KEEP);
    }

    /// Newest first: the popover's three most recent tasks.
    pub fn recent(&self, n: usize) -> &[Entry] {
        &self.entries[..n.min(self.entries.len())]
    }

    pub fn clear(&mut self) {
        self.entries.clear();
    }
}

/// Seconds since the Unix epoch, for entry timestamps.
pub fn unix_now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(title: &str, state: &str) -> Entry {
        Entry {
            title: title.into(),
            state: state.into(),
            ..Entry::default()
        }
    }

    #[test]
    fn newest_first_and_capped() {
        let mut h = History::default();
        for i in 0..(KEEP + 5) {
            h.push(entry(&format!("task {i}"), "done"));
        }
        assert_eq!(h.entries.len(), KEEP);
        assert_eq!(h.entries[0].title, format!("task {}", KEEP + 4));
        assert_eq!(h.recent(3).len(), 3);
        assert_eq!(h.recent(3)[0].title, format!("task {}", KEEP + 4));
    }

    #[test]
    fn empty_titles_are_not_remembered() {
        let mut h = History::default();
        h.push(entry("  ", "done"));
        assert!(h.entries.is_empty());
    }

    #[test]
    fn entries_round_trip_and_only_done_landed() {
        let e = Entry {
            title: "Open Notepad".into(),
            state: "stopped".into(),
            started: 100.0,
            duration_s: 2.5,
            answer: Some("Stopped".into()),
            provider: Some("fake:demo".into()),
        };
        let text = serde_json::to_string(&e).unwrap();
        let back: Entry = serde_json::from_str(&text).unwrap();
        assert_eq!(back, e);
        assert!(!back.landed());
        assert!(entry("x", "done").landed());
    }

    #[test]
    fn older_files_with_missing_fields_still_load() {
        let e: Entry = serde_json::from_str(r#"{"title":"Old"}"#).unwrap();
        assert_eq!(e.state, "done");
        assert_eq!(e.duration_s, 0.0);
    }
}
