//! On-device speech model manager (`freefall speech-model status|install|remove`),
//! mirror of `app/Sources/FreefallCore/SpeechInstall.swift`, plus voice constants.

use std::collections::HashMap;

use super::brain::{LOCAL_SPEECH_MODELS, LocalSpeechModel};

pub const DEFAULT_SPEECH_MODEL: &str = "parakeet:v3";

pub const CLOUD_VOICES: [&str; 9] = [
    "alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer",
];

#[derive(Debug, Clone, PartialEq)]
pub enum SpeechModelState {
    Checking,
    Missing,
    Downloading(f64),
    Ready,
    Unavailable(String),
    NeedsRuntime(String),
    Failed(String),
}

impl SpeechModelState {
    /// Parse a status or install output line from `freefall speech-model`.
    pub fn parse_line(line: &str) -> Option<Self> {
        let s = line.trim();
        if s == "ready" {
            return Some(SpeechModelState::Ready);
        }
        if s == "missing" {
            return Some(SpeechModelState::Missing);
        }
        if let Some(rest) = s.strip_prefix("progress ") {
            let p = rest.trim().parse::<f64>().ok()?.clamp(0.0, 1.0);
            return Some(SpeechModelState::Downloading(p));
        }
        if let Some(rest) = s.strip_prefix("unavailable") {
            let msg = rest.trim();
            return Some(SpeechModelState::Unavailable(if msg.is_empty() {
                "Not available on this PC".into()
            } else {
                msg.to_string()
            }));
        }
        if let Some(rest) = s.strip_prefix("needs-runtime") {
            let msg = rest.trim();
            return Some(SpeechModelState::NeedsRuntime(if msg.is_empty() {
                "Install the local-stt extra (onnx-asr) in the brain runtime".into()
            } else {
                msg.to_string()
            }));
        }
        if let Some(rest) = s.strip_prefix("error") {
            let msg = rest.trim();
            return Some(SpeechModelState::Failed(if msg.is_empty() {
                "Download failed".into()
            } else {
                msg.to_string()
            }));
        }
        None
    }
}

/// Pure state machine for downloading/checking local speech models.
#[derive(Debug, Clone, Default)]
pub struct SpeechInstall {
    pub states: HashMap<String, SpeechModelState>,
    /// The model currently being downloaded, if any.
    pub working: Option<String>,
    /// True when `speech-model status` reported `needs-runtime` (missing local-stt extra).
    pub needs_runtime: bool,
    /// True when `speech-model status` reported `unavailable` (unsupported Python version).
    pub unavailable: bool,
}

impl SpeechInstall {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn begin_refresh(&mut self) {
        self.needs_runtime = false;
        self.unavailable = false;
    }

    pub fn state(&self, id: &str) -> SpeechModelState {
        self.states.get(id).cloned().unwrap_or(SpeechModelState::Checking)
    }

    pub fn installed(&self) -> Vec<&'static str> {
        LOCAL_SPEECH_MODELS
            .iter()
            .filter(|m| self.states.get(m.id) == Some(&SpeechModelState::Ready))
            .map(|m| m.id)
            .collect()
    }

    pub fn find_model(id: &str) -> Option<&'static LocalSpeechModel> {
        LOCAL_SPEECH_MODELS.iter().find(|m| m.id == id)
    }

    /// Feed a `speech-model status` line: standalone `"unavailable"` / `"needs-runtime"`
    /// or per-model `"<spec> <state...>"`.
    pub fn feed_status(&mut self, line: &str) {
        let trimmed = line.trim();
        if trimmed == "unavailable" {
            self.unavailable = true;
            for m in LOCAL_SPEECH_MODELS {
                if self.working.as_deref() != Some(m.id) {
                    self.states.insert(
                        m.id.to_string(),
                        SpeechModelState::Unavailable("On-device speech needs Python 3.12 or 3.13".into()),
                    );
                }
            }
            return;
        }
        if trimmed == "needs-runtime" {
            self.needs_runtime = true;
            for m in LOCAL_SPEECH_MODELS {
                if self.working.as_deref() != Some(m.id) {
                    self.states.insert(
                        m.id.to_string(),
                        SpeechModelState::NeedsRuntime(
                            "Install the local-stt extra (onnx-asr) in the brain runtime".into(),
                        ),
                    );
                }
            }
            return;
        }
        let mut parts = trimmed.splitn(2, char::is_whitespace);
        let Some(id) = parts.next() else { return };
        let Some(rest) = parts.next() else { return };
        if self.working.as_deref() == Some(id) {
            return;
        }
        if Self::find_model(id).is_none() {
            return;
        }
        if let Some(st) = SpeechModelState::parse_line(rest) {
            let final_state = if self.needs_runtime && st == SpeechModelState::Missing {
                SpeechModelState::NeedsRuntime("Install the local-stt extra (onnx-asr) in the brain runtime".into())
            } else {
                st
            };
            self.states.insert(id.to_string(), final_state);
        }
    }

    /// Begin downloading model `id`.
    pub fn begin(&mut self, id: &str) -> bool {
        if self.working.is_some()
            || self.unavailable
            || self.needs_runtime
            || Self::find_model(id).is_none()
            || self.states.get(id) == Some(&SpeechModelState::Ready)
        {
            return false;
        }
        self.working = Some(id.to_string());
        self.states.insert(id.to_string(), SpeechModelState::Downloading(0.0));
        true
    }

    /// Feed one line from `speech-model install <id>`.
    pub fn feed_install(&mut self, line: &str) {
        let Some(id) = self.working.clone() else { return };
        let Some(st) = SpeechModelState::parse_line(line) else {
            return;
        };
        if let SpeechModelState::Downloading(p) = st
            && let Some(SpeechModelState::Downloading(prev)) = self.states.get(&id)
            && p < *prev
        {
            return;
        }
        self.states.insert(id, st);
    }

    /// Called when the installer process exits. Returns `Some(id)` if ready.
    pub fn ended(&mut self) -> Option<String> {
        let id = self.working.take()?;
        match self.states.get(&id) {
            Some(SpeechModelState::Ready) => Some(id),
            Some(SpeechModelState::Failed(_)) | Some(SpeechModelState::Unavailable(_)) => None,
            _ => {
                self.states
                    .insert(id, SpeechModelState::Failed("The download stopped. Try again.".into()));
                None
            }
        }
    }

    pub fn cancel(&mut self) {
        if let Some(id) = self.working.take() {
            self.states.insert(id, SpeechModelState::Missing);
        }
    }

    pub fn removed(&mut self, id: &str) {
        if self.working.as_deref() == Some(id) {
            return;
        }
        self.states.insert(id.to_string(), SpeechModelState::Missing);
    }

    pub fn progress(&self, id: &str) -> Option<f64> {
        match self.states.get(id) {
            Some(SpeechModelState::Downloading(p)) => Some(*p),
            _ => None,
        }
    }
}

/// Convert a 0..=1 voice rate into SAPI5 `-10..=10` (0.5 -> 0).
pub fn sapi_rate(rate: f32) -> i32 {
    let clamped = rate.clamp(0.0, 1.0);
    ((clamped - 0.5) * 14.0).round().clamp(-10.0, 10.0) as i32
}

/// Convert a 0..=1 voice rate into OpenAI TTS speed `0.5..=2.0` (0.5 -> 1.0).
pub fn openai_speed(rate: f32) -> f64 {
    let clamped = rate.clamp(0.0, 1.0) as f64;
    let s = 2.0_f64.powf((clamped - 0.5) * 2.0);
    (s * 100.0).round() / 100.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn install_machine_tracks_progress_and_ready() {
        let mut sm = SpeechInstall::new();
        sm.feed_status("parakeet:v3 missing");
        assert_eq!(sm.state("parakeet:v3"), SpeechModelState::Missing);
        assert!(sm.begin("parakeet:v3"));
        sm.feed_install("progress 0.42");
        assert_eq!(sm.progress("parakeet:v3"), Some(0.42));
        sm.feed_install("progress 0.20"); // never goes backwards
        assert_eq!(sm.progress("parakeet:v3"), Some(0.42));
        sm.feed_install("ready");
        assert_eq!(sm.ended().as_deref(), Some("parakeet:v3"));
        assert_eq!(sm.installed(), vec!["parakeet:v3"]);
    }

    #[test]
    fn voice_rates_map_cleanly() {
        assert_eq!(sapi_rate(0.5), 0);
        assert!(sapi_rate(0.0) < 0 && sapi_rate(1.0) > 0);
        assert!((openai_speed(0.5) - 1.0).abs() < 1e-6);
        assert!((openai_speed(0.0) - 0.5).abs() < 1e-6);
        assert!((openai_speed(1.0) - 2.0).abs() < 1e-6);
    }

    #[test]
    fn standalone_needs_runtime_and_unavailable_block_downloads() {
        let mut sm = SpeechInstall::new();
        sm.begin_refresh();
        sm.feed_status("needs-runtime");
        sm.feed_status("parakeet:v3 missing");
        assert!(matches!(sm.state("parakeet:v3"), SpeechModelState::NeedsRuntime(_)));
        assert!(!sm.begin("parakeet:v3"));

        sm.begin_refresh();
        sm.feed_status("unavailable");
        assert!(matches!(sm.state("parakeet:v3"), SpeechModelState::Unavailable(_)));
        assert!(!sm.begin("parakeet:v3"));
    }
}
