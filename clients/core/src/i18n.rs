//! Lightweight, zero-extra-dependency internationalization for the Rust clients.
//!
//! Message catalogs are embedded at compile time from `clients/core/locales/*.json`
//! so standalone binaries and AppImages need no external data files. Adding a
//! new language only requires adding a JSON file and one enum variant below.

use std::collections::BTreeMap;
use std::sync::OnceLock;

const EN_JSON: &str = include_str!("../locales/en.json");
const ZH_CN_JSON: &str = include_str!("../locales/zh-CN.json");

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Locale {
    #[default]
    En,
    ZhCn,
}

impl Locale {
    pub const ALL: [Locale; 2] = [Locale::En, Locale::ZhCn];

    pub fn code(self) -> &'static str {
        match self {
            Locale::En => "en",
            Locale::ZhCn => "zh-CN",
        }
    }

    /// Normalize a BCP-47 or POSIX locale tag into a supported [`Locale`].
    /// Returns `None` for empty/"auto" values or unrecognized tags.
    pub fn parse(raw: &str) -> Option<Self> {
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            return None;
        }
        let first = trimmed.split(':').next().unwrap_or(trimmed);
        let base = first
            .split('.')
            .next()
            .unwrap_or(first)
            .split('@')
            .next()
            .unwrap_or(first)
            .trim()
            .replace('_', "-")
            .to_ascii_lowercase();
        if matches!(base.as_str(), "" | "auto" | "detect" | "system") {
            return None;
        }
        if matches!(base.as_str(), "c" | "posix" | "en") || base.starts_with("en-") {
            return Some(Locale::En);
        }
        if base == "zh" || base.starts_with("zh-") {
            return Some(Locale::ZhCn);
        }
        None
    }

    /// Parse a CLI `--lang` value: accepts `auto`/`detect`/`system` (resolving
    /// from the provided env lookup) or a valid locale tag.
    pub fn parse_flag(raw: &str, lookup: impl Fn(&str) -> Option<String>) -> Result<Self, String> {
        let low = raw.trim().replace('_', "-").to_ascii_lowercase();
        if matches!(low.as_str(), "" | "auto" | "detect" | "system") {
            return Ok(detect_with(lookup));
        }
        if let Some(loc) = Self::parse(raw) {
            return Ok(loc);
        }
        // Check BCP-47 shape so valid-but-unsupported tags (e.g. "fr") fall back
        // to English gracefully, while garbage fails loudly.
        if is_valid_bcp47(&low) {
            return Ok(Locale::En);
        }
        Err(format(Locale::En, "runner.invalid_lang", &[("value", raw)]))
    }
}

fn is_valid_bcp47(tag: &str) -> bool {
    let mut parts = tag.split('-');
    let Some(primary) = parts.next() else {
        return false;
    };
    if !(2..=3).contains(&primary.len()) || !primary.bytes().all(|b| b.is_ascii_lowercase()) {
        return false;
    }
    for sub in parts {
        let valid_sub = (sub.len() == 4 && sub.bytes().all(|b| b.is_ascii_lowercase()))
            || (sub.len() == 2 && sub.bytes().all(|b| b.is_ascii_lowercase()))
            || (sub.len() == 3 && sub.bytes().all(|b| b.is_ascii_digit()));
        if !valid_sub {
            return false;
        }
    }
    true
}

/// Detect the UI locale from process environment variables:
/// `FREEFALL_UI_LANGUAGE` > `FREEFALL_LANG` > `LC_ALL` > `LC_MESSAGES` > `LANG` > `En`.
pub fn detect_from_env() -> Locale {
    detect_with(|k| std::env::var(k).ok())
}

pub fn detect_with(lookup: impl Fn(&str) -> Option<String>) -> Locale {
    for var in ["FREEFALL_UI_LANGUAGE", "FREEFALL_LANG"] {
        if let Some(raw) = lookup(var) {
            let trimmed = raw.trim();
            if trimmed.is_empty() {
                continue;
            }
            let low = trimmed.replace('_', "-").to_ascii_lowercase();
            if matches!(low.as_str(), "auto" | "detect" | "system") {
                break;
            }
            return Locale::parse(trimmed).unwrap_or(Locale::En);
        }
    }
    for var in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Some(raw) = lookup(var)
            && let Some(loc) = Locale::parse(&raw)
        {
            return loc;
        }
    }
    Locale::En
}

fn catalog(locale: Locale) -> &'static BTreeMap<String, String> {
    static EN: OnceLock<BTreeMap<String, String>> = OnceLock::new();
    static ZH_CN: OnceLock<BTreeMap<String, String>> = OnceLock::new();
    match locale {
        Locale::En => EN.get_or_init(|| serde_json::from_str(EN_JSON).expect("valid en.json")),
        Locale::ZhCn => ZH_CN.get_or_init(|| serde_json::from_str(ZH_CN_JSON).expect("valid zh-CN.json")),
    }
}

/// Look up `key` in `locale`, falling back to English when absent.
pub fn t(locale: Locale, key: &str) -> &'static str {
    if let Some(val) = catalog(locale).get(key) {
        return val.as_str();
    }
    if locale != Locale::En
        && let Some(val) = catalog(Locale::En).get(key)
    {
        return val.as_str();
    }
    ""
}

/// Format `key` in `locale` by substituting `{name}` placeholders.
pub fn format(locale: Locale, key: &str, vars: &[(&str, &str)]) -> String {
    let mut out = t(locale, key).to_string();
    for (name, value) in vars {
        let token = format!("{{{name}}}");
        out = out.replace(&token, value);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    fn placeholders(s: &str) -> BTreeSet<String> {
        let mut out = BTreeSet::new();
        let bytes = s.as_bytes();
        let mut i = 0;
        while i < bytes.len() {
            if bytes[i] == b'{'
                && let Some(end) = s[i + 1..].find('}')
            {
                out.insert(s[i + 1..i + 1 + end].to_string());
                i += end + 2;
                continue;
            }
            i += 1;
        }
        out
    }

    #[test]
    fn catalogs_have_identical_keys_and_placeholders() {
        let en = catalog(Locale::En);
        assert!(!en.is_empty());
        for loc in Locale::ALL {
            let cat = catalog(loc);
            assert_eq!(cat.get("meta.code").map(String::as_str), Some(loc.code()));
            let en_keys: BTreeSet<&String> = en.keys().collect();
            let loc_keys: BTreeSet<&String> = cat.keys().collect();
            assert_eq!(loc_keys, en_keys, "key mismatch in {}", loc.code());
            for (k, en_val) in en {
                let val = &cat[k];
                assert!(!val.trim().is_empty(), "empty value for {k} in {}", loc.code());
                assert_eq!(
                    placeholders(val),
                    placeholders(en_val),
                    "placeholder mismatch for {k} in {}",
                    loc.code()
                );
            }
        }
    }

    #[test]
    fn locale_parsing_and_env_precedence() {
        assert_eq!(Locale::parse("zh_CN.UTF-8"), Some(Locale::ZhCn));
        assert_eq!(Locale::parse("zh-Hans"), Some(Locale::ZhCn));
        assert_eq!(Locale::parse("zh_TW"), Some(Locale::ZhCn));
        assert_eq!(Locale::parse("en_US.UTF-8"), Some(Locale::En));
        assert_eq!(Locale::parse("C"), Some(Locale::En));
        assert_eq!(Locale::parse("auto"), None);

        let from_freefall = detect_with(|k| match k {
            "FREEFALL_UI_LANGUAGE" => Some("zh-CN".into()),
            "LANG" => Some("en_US.UTF-8".into()),
            _ => None,
        });
        assert_eq!(from_freefall, Locale::ZhCn);

        let from_lang = detect_with(|k| match k {
            "FREEFALL_UI_LANGUAGE" => Some("auto".into()),
            "LANG" => Some("zh_CN.UTF-8".into()),
            _ => None,
        });
        assert_eq!(from_lang, Locale::ZhCn);

        assert!(Locale::parse_flag("not valid!", |_| None).is_err());
        assert_eq!(Locale::parse_flag("fr-FR", |_| None).unwrap(), Locale::En);
    }

    #[test]
    fn formatting_substitutes_placeholders() {
        let zh = format(
            Locale::ZhCn,
            "runner.session",
            &[("session", "s_1"), ("brain", "freefall/0.2")],
        );
        assert!(zh.contains("s_1") && zh.contains("freefall/0.2"));
    }
}
