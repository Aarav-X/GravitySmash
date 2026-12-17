//! Settings and secrets stored under `%APPDATA%\Freefall\`.
//!
//! Model keys are encrypted with Windows DPAPI (the user's own logon
//! credentials) in `secrets.dat`; they are never written to `config.json`, the
//! history file or a log, exactly like the macOS app's Keychain. The keys are
//! handed to a brain this app starts, as environment variables of that one
//! process.

use std::collections::BTreeMap;
use std::path::PathBuf;

use serde::{Deserialize, Serialize};

pub const DEFAULT_BRAIN_URL: &str = "ws://127.0.0.1:8765/v1/session";
pub const DEMO_PROVIDER: &str = "fake:demo";

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Config {
    /// `vendor:model` the planner runs on. The Demo model needs no key.
    pub provider: String,
    /// `--decider` for the brain (local, openai:..., structured:...).
    pub decider: String,
    pub brain_url: String,
    /// Start the brain when nothing answers at `brain_url` (MSI install).
    pub start_brain: bool,
    /// Settings > Safety > Allow Drive mode.
    pub drive_consent: bool,
    /// Ask before sending, deleting, paying or entering a password.
    pub confirmations: bool,
    /// Private mode: the executable name (e.g. `notepad`). Empty = full screen.
    pub private_app: String,
    /// Show the companion overlay.
    pub overlay: bool,
    /// Hold this shortcut to talk (`ctrl+space`).
    pub talk_hotkey: String,
    /// Browse mode picked last: dry-run | background | drive | guide.
    pub mode: freefall_client_core::protocol::Mode,
    /// Speech to text (`openai:gpt-4o-mini-transcribe`, `deepseek:asr`, ...).
    /// Empty = the brain's default.
    pub stt: String,
    /// First-run onboarding has been completed.
    pub onboarded: bool,
}

impl Default for Config {
    fn default() -> Self {
        Config {
            provider: DEMO_PROVIDER.into(),
            decider: "local".into(),
            brain_url: DEFAULT_BRAIN_URL.into(),
            start_brain: true,
            drive_consent: false,
            confirmations: true,
            private_app: String::new(),
            overlay: true,
            mode: freefall_client_core::protocol::Mode::DryRun,
            talk_hotkey: "ctrl+space".into(),
            stt: String::new(),
            onboarded: false,
        }
    }
}

impl Config {
    /// The private app name, or None for full-screen capture.
    pub fn private(&self) -> Option<String> {
        let name = self.private_app.trim();
        (!name.is_empty()).then(|| name.to_string())
    }

    /// The provider vendor prefix (`openrouter` in `openrouter:model`).
    pub fn vendor(&self) -> &str {
        self.provider.split(':').next().unwrap_or("").trim()
    }

    pub fn is_demo(&self) -> bool {
        self.provider == DEMO_PROVIDER || self.provider.trim().is_empty()
    }
}

/// The environment variable a provider reads its key from.
pub fn key_env(vendor: &str) -> Option<&'static str> {
    match vendor {
        "openai" => Some("OPENAI_API_KEY"),
        "anthropic" => Some("ANTHROPIC_API_KEY"),
        "gemini" => Some("GEMINI_API_KEY"),
        "openrouter" => Some("OPENROUTER_API_KEY"),
        "deepseek" => Some("DEEPSEEK_API_KEY"),
        "nvidia" => Some("NVIDIA_API_KEY"),
        "groq" => Some("GROQ_API_KEY"),
        _ => None,
    }
}

/// A provider the onboarding and settings menus offer.
pub struct ProviderOption {
    pub label: &'static str,
    pub vendor: &'static str,
    pub default_model: &'static str,
    pub needs_key: bool,
}

pub const PROVIDERS: &[ProviderOption] = &[
    ProviderOption { label: "Demo (no key, offline)", vendor: "fake", default_model: "demo", needs_key: false },
    ProviderOption { label: "OpenRouter", vendor: "openrouter", default_model: "anthropic/claude-haiku-5.5", needs_key: true },
    ProviderOption { label: "NVIDIA NIM", vendor: "nvidia", default_model: "meta/llama-3.2-90b-vision-instruct", needs_key: true },
    ProviderOption { label: "OpenAI", vendor: "openai", default_model: "gpt-6-luna", needs_key: true },
    ProviderOption { label: "Anthropic", vendor: "anthropic", default_model: "claude-haiku-5.5", needs_key: true },
    ProviderOption { label: "Google Gemini", vendor: "gemini", default_model: "gemini-3.1-flash-lite", needs_key: true },
    ProviderOption { label: "DeepSeek", vendor: "deepseek", default_model: "deepseek-flash", needs_key: true },
    ProviderOption { label: "Ollama (on this PC)", vendor: "ollama", default_model: "qwen3-vl:8b", needs_key: false },
    ProviderOption { label: "LM Studio (on this PC)", vendor: "lmstudio", default_model: "qwen3-vl-8b", needs_key: false },
];

/// Every vendor whose key the Models pane can save: the model providers
/// above, plus speech-only vendors like Groq.
pub const KEY_VENDORS: &[(&str, &str)] = &[
    ("openrouter", "OpenRouter"),
    ("nvidia", "NVIDIA NIM"),
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic"),
    ("gemini", "Google Gemini"),
    ("deepseek", "DeepSeek"),
    ("groq", "Groq (speech)"),
];

/// Split a `vendor:model` string.
pub fn split_provider(provider: &str) -> (&str, &str) {
    match provider.split_once(':') {
        Some((v, m)) => (v, m),
        None => (provider, ""),
    }
}

/// A speech-to-text choice for Settings > Voice (and its one-line note).
pub struct SpeechModel {
    pub spec: &'static str,
    pub label: &'static str,
    pub note: &'static str,
}

/// The brain accepts `groq:<model>`, `openai:<model>`, `deepseek:asr`,
/// `whisper-local:<spec>` and `openai-compatible:<model>`; this is the short
/// list the menu offers (the field itself stays free text).
pub const SPEECH_MODELS: &[SpeechModel] = &[
    SpeechModel {
        spec: "",
        label: "Brain default",
        note: "Whatever the brain picks (usually OpenAI; needs an OpenAI key).",
    },
    SpeechModel {
        spec: "whisper-local:whisper:small",
        label: "On this PC, no key (Whisper small)",
        note: "Runs on this computer, nothing leaves it. The brain downloads the model once; needs the local-stt extra (in the MSI brain and dev .venv).",
    },
    SpeechModel {
        spec: "whisper-local:parakeet:v3",
        label: "On this PC, no key (Parakeet v3)",
        note: "Faster local English/European-language model; downloads once.",
    },
    SpeechModel {
        spec: "groq:whisper-large-v3-turbo",
        label: "Groq (fast, needs a free GROQ_API_KEY)",
        note: "Groq's Whisper large v3 turbo; the key goes in Settings > Models > API keys.",
    },
    SpeechModel {
        spec: "openai:gpt-4o-mini-transcribe",
        label: "OpenAI",
        note: "Uses the saved OPENAI_API_KEY.",
    },
    SpeechModel {
        spec: "deepseek:asr",
        label: "DeepSeek",
        note: "Uses the saved DEEPSEEK_API_KEY.",
    },
];

pub fn data_dir() -> PathBuf {
    if let Some(d) = std::env::var_os("FREEFALL_DATA_DIR") {
        return PathBuf::from(d);
    }
    if let Some(d) = std::env::var_os("APPDATA") {
        return PathBuf::from(d).join("Freefall");
    }
    if let Some(h) = std::env::var_os("HOME") {
        return PathBuf::from(h).join(".freefall");
    }
    PathBuf::from(".freefall")
}

pub fn config_path() -> PathBuf {
    data_dir().join("config.json")
}

pub fn history_path() -> PathBuf {
    data_dir().join("history.json")
}

pub fn secrets_path() -> PathBuf {
    data_dir().join("secrets.dat")
}

impl Config {
    pub fn load() -> Config {
        let path = config_path();
        match std::fs::read_to_string(&path) {
            Ok(text) => serde_json::from_str(&text).unwrap_or_default(),
            Err(_) => Config::default(),
        }
    }

    pub fn save(&self) -> Result<(), String> {
        let dir = data_dir();
        std::fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        std::fs::write(config_path(), text).map_err(|e| format!("cannot write config: {e}"))
    }
}

// ------------------------------------------------------------------ secrets

/// Provider-vendor -> API key. Saved encrypted with DPAPI.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Secrets(BTreeMap<String, String>);

impl Secrets {
    pub fn load() -> Secrets {
        let Ok(bytes) = std::fs::read(secrets_path()) else {
            return Secrets::default();
        };
        match unprotect(&bytes).and_then(|plain| {
            serde_json::from_slice::<Secrets>(&plain).map_err(|e| e.to_string())
        }) {
            Ok(s) => s,
            Err(_) => Secrets::default(),
        }
    }

    pub fn save(&self) -> Result<(), String> {
        let dir = data_dir();
        std::fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        let plain = serde_json::to_vec(self).map_err(|e| e.to_string())?;
        let encrypted = protect(&plain)?;
        std::fs::write(secrets_path(), encrypted).map_err(|e| format!("cannot write secrets: {e}"))
    }

    pub fn get(&self, vendor: &str) -> Option<&str> {
        self.0.get(vendor).map(String::as_str).filter(|k| !k.is_empty())
    }

    pub fn set(&mut self, vendor: &str, key: &str) {
        if key.trim().is_empty() {
            self.0.remove(vendor);
        } else {
            self.0.insert(vendor.to_string(), key.trim().to_string());
        }
    }

    /// `(env name, value)` pairs for the brain, saved keys and the process's
    /// own environment (a key in the environment is used when none is saved).
    pub fn env_for_brain(&self) -> Vec<(String, String)> {
        let mut out: BTreeMap<String, String> = BTreeMap::new();
        for vendor in [
            "openai",
            "anthropic",
            "gemini",
            "openrouter",
            "deepseek",
            "nvidia",
            "groq",
        ] {
            let Some(name) = key_env(vendor) else { continue };
            let value = self
                .get(vendor)
                .map(str::to_string)
                .or_else(|| std::env::var(name).ok().filter(|v| !v.is_empty()));
            if let Some(v) = value {
                out.insert(name.to_string(), v);
            }
        }
        out.into_iter().collect()
    }
}

#[cfg(windows)]
fn protect(plain: &[u8]) -> Result<Vec<u8>, String> {
    dpapi(plain, true)
}

#[cfg(windows)]
fn unprotect(cipher: &[u8]) -> Result<Vec<u8>, String> {
    dpapi(cipher, false)
}

#[cfg(windows)]
fn dpapi(data: &[u8], encrypt: bool) -> Result<Vec<u8>, String> {
    use windows::Win32::Foundation::HLOCAL;
    use windows::Win32::Security::Cryptography::{
        CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData,
    };
    use windows::Win32::Foundation::LocalFree;

    let input = CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr() as *mut u8,
    };
    let mut out = CRYPT_INTEGER_BLOB::default();
    let result = unsafe {
        if encrypt {
            CryptProtectData(&input, None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, &mut out)
        } else {
            CryptUnprotectData(&input, None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, &mut out)
        }
    };
    result.map_err(|e| format!("DPAPI: {e}"))?;
    let slice = unsafe { std::slice::from_raw_parts(out.pbData, out.cbData as usize) };
    let bytes = slice.to_vec();
    unsafe {
        let _ = LocalFree(Some(HLOCAL(out.pbData as _)));
    }
    Ok(bytes)
}

#[cfg(not(windows))]
fn protect(_plain: &[u8]) -> Result<Vec<u8>, String> {
    Err("the Windows app stores keys with Windows DPAPI only".into())
}

#[cfg(not(windows))]
fn unprotect(_cipher: &[u8]) -> Result<Vec<u8>, String> {
    Err("the Windows app stores keys with Windows DPAPI only".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_strings_split_into_vendor_and_model() {
        assert_eq!(split_provider("openrouter:anthropic/claude-haiku-5.5"), ("openrouter", "anthropic/claude-haiku-5.5"));
        assert_eq!(split_provider("fake:demo"), ("fake", "demo"));
        assert_eq!(split_provider("openai"), ("openai", ""));
    }

    #[test]
    fn each_hosted_vendor_has_one_environment_variable() {
        assert_eq!(key_env("openai"), Some("OPENAI_API_KEY"));
        assert_eq!(key_env("openrouter"), Some("OPENROUTER_API_KEY"));
        assert_eq!(key_env("ollama"), None);
        assert_eq!(key_env("fake"), None);
    }

    #[test]
    fn config_defaults_are_safe() {
        let c = Config::default();
        assert!(c.confirmations);
        assert!(!c.drive_consent);
        assert!(c.private().is_none());
        assert!(c.is_demo());
        assert!(!c.onboarded);
    }

    #[test]
    fn empty_keys_are_removed_and_blank_private_is_none() {
        let mut s = Secrets::default();
        s.set("openai", " sk-1 ");
        assert_eq!(s.get("openai"), Some("sk-1"));
        s.set("openai", "  ");
        assert_eq!(s.get("openai"), None);
        let mut c = Config::default();
        c.private_app = "  ".into();
        assert!(c.private().is_none());
        c.private_app = "notepad".into();
        assert_eq!(c.private().as_deref(), Some("notepad"));
    }
}
