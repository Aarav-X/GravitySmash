//! The tray app's settings: one `key=value` file at
//! `$XDG_CONFIG_HOME/freefall/tray.conf`. API keys are never stored here;
//! they live in the Secret Service (see `secrets`).

use std::path::{Path, PathBuf};

use freefall_client_core::protocol::{DEFAULT_BRAIN_URL, Mode};

/// One model vendor the settings window offers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Provider {
    pub name: &'static str,
    pub vendor: &'static str,
    /// The environment variable the brain reads the key from; None for
    /// vendors that need no key.
    pub key_env: Option<&'static str>,
    pub default_model: &'static str,
    pub hint: &'static str,
}

/// Same list and defaults as the macOS app (`BrainLaunch.providers`).
pub const PROVIDERS: [Provider; 7] = [
    Provider {
        name: "OpenRouter",
        vendor: "openrouter",
        key_env: Some("OPENROUTER_API_KEY"),
        default_model: "google/gemini-3.1-flash-lite",
        hint: "One key for many models: openrouter.ai/keys",
    },
    Provider {
        name: "OpenAI",
        vendor: "openai",
        key_env: Some("OPENAI_API_KEY"),
        default_model: "gpt-6-luna",
        hint: "platform.openai.com/api-keys",
    },
    Provider {
        name: "Anthropic",
        vendor: "anthropic",
        key_env: Some("ANTHROPIC_API_KEY"),
        default_model: "claude-haiku-5-5",
        hint: "console.anthropic.com/settings/keys",
    },
    Provider {
        name: "Gemini",
        vendor: "gemini",
        key_env: Some("GEMINI_API_KEY"),
        default_model: "gemini-3.1-flash-lite",
        hint: "aistudio.google.com/apikey",
    },
    Provider {
        name: "Local (Ollama)",
        vendor: "ollama",
        key_env: None,
        default_model: "qwen2.5vl:7b",
        hint: "Runs on this computer with Ollama, no key needed",
    },
    Provider {
        name: "ChatGPT plan",
        vendor: "chatgpt",
        key_env: None,
        default_model: "default",
        hint: "Uses your own Codex CLI (codex login), no API key",
    },
    Provider {
        name: "Demo",
        vendor: "fake",
        key_env: None,
        default_model: "demo",
        hint: "A scripted model for a first look: no key, no network",
    },
];

pub fn provider(vendor: &str) -> Option<&'static Provider> {
    PROVIDERS.iter().find(|p| p.vendor.eq_ignore_ascii_case(vendor))
}

/// Split `vendor:model`. The model may itself hold colons (`ollama:qwen2.5vl:7b`).
pub fn split_spec(spec: &str) -> Option<(&str, &str)> {
    let (vendor, model) = spec.trim().split_once(':')?;
    let ok_vendor = !vendor.is_empty() && vendor.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    (ok_vendor && !model.chars().any(char::is_whitespace)).then_some((vendor, model))
}

/// The key environment variables handed to a brain this app starts: the
/// selected vendor's key, plus the OpenAI key, which the brain uses for
/// push-to-talk speech to text (same rule as the macOS app).
pub fn brain_key_envs(spec: &str) -> Vec<&'static str> {
    let mut out = Vec::new();
    if let Some((vendor, _)) = split_spec(spec)
        && let Some(env) = provider(vendor).and_then(|p| p.key_env)
    {
        out.push(env);
    }
    if !out.contains(&"OPENAI_API_KEY") {
        out.push("OPENAI_API_KEY");
    }
    out
}

#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    /// `vendor:model` for `freefall serve --provider`.
    pub provider: String,
    pub mode: Mode,
    /// The app Background mode works in (AT-SPI or process name).
    pub target_app: String,
    pub allow_drive: bool,
    /// Start `freefall serve` when nothing answers at `brain_url`.
    pub auto_brain: bool,
    pub brain_url: String,
    pub start_at_login: bool,
    pub speak: bool,
    pub onboarded: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            provider: "fake:demo".into(),
            mode: Mode::DryRun,
            target_app: String::new(),
            allow_drive: false,
            auto_brain: true,
            brain_url: DEFAULT_BRAIN_URL.into(),
            start_at_login: false,
            speak: true,
            onboarded: false,
        }
    }
}

fn parse_bool(v: &str) -> Option<bool> {
    match v.trim().to_ascii_lowercase().as_str() {
        "true" | "yes" | "1" | "on" => Some(true),
        "false" | "no" | "0" | "off" => Some(false),
        _ => None,
    }
}

impl Settings {
    /// Unknown keys and bad values fall back to the defaults, so an old or
    /// hand-edited file never stops the app.
    pub fn parse(text: &str) -> Settings {
        let mut s = Settings::default();
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let Some((k, v)) = line.split_once('=') else { continue };
            let v = v.trim();
            match k.trim() {
                "provider" if split_spec(v).is_some() => s.provider = v.to_string(),
                "mode" => s.mode = Mode::parse(v).unwrap_or(s.mode),
                "target_app" => s.target_app = v.to_string(),
                "allow_drive" => s.allow_drive = parse_bool(v).unwrap_or(s.allow_drive),
                "auto_brain" => s.auto_brain = parse_bool(v).unwrap_or(s.auto_brain),
                "brain_url" if v.starts_with("ws://") => s.brain_url = v.to_string(),
                "start_at_login" => s.start_at_login = parse_bool(v).unwrap_or(s.start_at_login),
                "speak" => s.speak = parse_bool(v).unwrap_or(s.speak),
                "onboarded" => s.onboarded = parse_bool(v).unwrap_or(s.onboarded),
                _ => {}
            }
        }
        s
    }

    pub fn serialize(&self) -> String {
        format!(
            "# Freefall tray settings. API keys are in the Secret Service, never here.\n\
             provider={}\nmode={}\ntarget_app={}\nallow_drive={}\nauto_brain={}\nbrain_url={}\n\
             start_at_login={}\nspeak={}\nonboarded={}\n",
            self.provider,
            self.mode.as_str(),
            self.target_app.replace('\n', " "),
            self.allow_drive,
            self.auto_brain,
            self.brain_url,
            self.start_at_login,
            self.speak,
            self.onboarded
        )
    }

    pub fn vendor(&self) -> &str {
        split_spec(&self.provider).map(|(v, _)| v).unwrap_or("")
    }

    /// The mode a session really runs in. The scripted demo model only does
    /// dry runs; Drive needs "Allow Drive mode"; Background needs a target
    /// app. Each step down is explained by `mode_note`.
    pub fn effective_mode(&self) -> Mode {
        if self.vendor() == "fake" {
            return Mode::DryRun;
        }
        match self.mode {
            Mode::Drive if !self.allow_drive => {
                if self.target_app.trim().is_empty() { Mode::DryRun } else { Mode::Background }
            }
            Mode::Background if self.target_app.trim().is_empty() => Mode::DryRun,
            m => m,
        }
    }

    /// Why the effective mode differs from the picked one, in plain words.
    pub fn mode_note(&self) -> Option<String> {
        let eff = self.effective_mode();
        if eff == self.mode {
            return None;
        }
        Some(if self.vendor() == "fake" {
            "The Demo model only does dry runs.".to_string()
        } else if self.mode == Mode::Drive && !self.allow_drive {
            format!("Drive mode is off in Settings; running {} instead.", eff.as_str())
        } else {
            "Background mode works inside one app: name it below.".to_string()
        })
    }
}

pub fn config_dir() -> PathBuf {
    xdg_dir("XDG_CONFIG_HOME", ".config").join("freefall")
}

pub fn state_dir() -> PathBuf {
    xdg_dir("XDG_STATE_HOME", ".local/state").join("freefall")
}

fn xdg_dir(var: &str, fallback: &str) -> PathBuf {
    match std::env::var_os(var) {
        Some(v) if Path::new(&v).is_absolute() => PathBuf::from(v),
        _ => home().join(fallback),
    }
}

pub fn home() -> PathBuf {
    std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/"))
}

pub fn settings_path() -> PathBuf {
    config_dir().join("tray.conf")
}

pub fn load() -> Settings {
    std::fs::read_to_string(settings_path()).map(|t| Settings::parse(&t)).unwrap_or_default()
}

pub fn save(s: &Settings) -> Result<(), String> {
    let path = settings_path();
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    }
    std::fs::write(&path, s.serialize()).map_err(|e| format!("cannot write {}: {e}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trips_and_ignores_junk() {
        let s = Settings {
            provider: "ollama:qwen2.5vl:7b".into(),
            mode: Mode::Background,
            target_app: "gedit".into(),
            allow_drive: true,
            start_at_login: true,
            ..Settings::default()
        };
        assert_eq!(Settings::parse(&s.serialize()), s);
        let odd = "provider=no colon\nmode=fly\nspeak=maybe\nbrain_url=http://x\nwhat=ever\nnot a pair\nonboarded=yes\n";
        let p = Settings::parse(odd);
        assert_eq!((p.provider.as_str(), p.mode, p.speak, p.onboarded), ("fake:demo", Mode::DryRun, true, true));
        assert_eq!(p.brain_url, DEFAULT_BRAIN_URL);
    }

    #[test]
    fn specs_split_on_the_first_colon() {
        assert_eq!(split_spec("ollama:qwen2.5vl:7b"), Some(("ollama", "qwen2.5vl:7b")));
        assert_eq!(split_spec("openrouter:google/gemini-3.1-flash-lite"), Some(("openrouter", "google/gemini-3.1-flash-lite")));
        assert_eq!(split_spec("nocolon"), None);
        assert_eq!(split_spec(":model"), None);
        assert_eq!(split_spec("bad vendor:x"), None);
    }

    #[test]
    fn brain_gets_the_vendor_key_and_the_speech_key_only() {
        assert_eq!(brain_key_envs("anthropic:claude-haiku-5-5"), vec!["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]);
        assert_eq!(brain_key_envs("openai:gpt-6-luna"), vec!["OPENAI_API_KEY"]);
        assert_eq!(brain_key_envs("fake:demo"), vec!["OPENAI_API_KEY"]);
    }

    #[test]
    fn effective_mode_steps_down_safely() {
        let mut s = Settings { provider: "openai:gpt-6-luna".into(), ..Settings::default() };
        s.mode = Mode::Drive;
        assert_eq!(s.effective_mode(), Mode::DryRun);
        s.target_app = "gedit".into();
        assert_eq!(s.effective_mode(), Mode::Background);
        assert!(s.mode_note().unwrap().contains("Drive mode is off"));
        s.allow_drive = true;
        assert_eq!((s.effective_mode(), s.mode_note()), (Mode::Drive, None));
        s.mode = Mode::Background;
        s.target_app.clear();
        assert_eq!(s.effective_mode(), Mode::DryRun);
        s.provider = "fake:demo".into();
        s.mode = Mode::Drive;
        assert_eq!(s.effective_mode(), Mode::DryRun);
        assert_eq!(s.mode_note().as_deref(), Some("The Demo model only does dry runs."));
    }
}
