//! What Freefall tells people about the data it sends, and to whom: the
//! macOS app's `Disclosure`, in the same words, less voice (not on Windows
//! yet). Pure, so the wording is tested and the same in the first-run
//! window and the popover.

use serde::{Deserialize, Serialize};

use super::brain;

/// The company that receives data for a brain vendor prefix; None when
/// nothing leaves the PC (a local model, the scripted Demo).
pub fn company(vendor: &str) -> Option<&'static str> {
    Some(match vendor.to_ascii_lowercase().as_str() {
        "openrouter" => "OpenRouter",
        "openai" | "openai-realtime" | "realtime" | "chatgpt" | "codex" => "OpenAI",
        "anthropic" => "Anthropic",
        "gemini" | "gemini-live" | "gemini-computer-use" => "Google",
        "deepseek" => "DeepSeek",
        "dashscope" | "qwen" | "qwen-omni" => "Alibaba Cloud",
        _ => return None,
    })
}

/// The company behind a routed model id (`google/gemini-3.1-flash-lite`
/// on OpenRouter -> Google).
pub fn model_company(model: &str) -> Option<&'static str> {
    let (prefix, _) = model.split_once('/')?;
    Some(match prefix.to_ascii_lowercase().as_str() {
        "google" => "Google",
        "openai" => "OpenAI",
        "anthropic" => "Anthropic",
        "meta-llama" | "meta" => "Meta",
        "mistralai" | "mistral" => "Mistral",
        "qwen" => "Alibaba Cloud",
        "x-ai" | "xai" => "xAI",
        "deepseek" => "DeepSeek",
        "moonshotai" => "Moonshot AI",
        "z-ai" => "Zhipu AI",
        "amazon" => "Amazon",
        "microsoft" => "Microsoft",
        "cohere" => "Cohere",
        _ => return None,
    })
}

/// "OpenAI", or for a router that passes the request on, "OpenRouter (Google model)".
pub fn planner_name(provider: &str, model: &str) -> Option<String> {
    let c = company(brain::provider(provider).vendor)?;
    match model_company(model) {
        Some(routed) if routed != c => Some(format!("{c} ({routed} model)")),
        _ => Some(c.to_string()),
    }
}

/// True for localhost and loopback addresses, the brain's rule.
pub fn is_loopback(host: &str) -> bool {
    let h = host.to_ascii_lowercase();
    let h = h.trim_matches(|c| c == '[' || c == ']');
    if matches!(h, "localhost" | "::1" | "0:0:0:0:0:0:0:1") {
        return true;
    }
    let parts: Vec<&str> = h.split('.').collect();
    parts.len() == 4 && parts[0] == "127" && parts.iter().all(|p| p.parse::<u8>().is_ok())
}

/// The host of an http(s) URL.
pub fn url_host(url: &str) -> Option<&str> {
    let rest = url.trim().split_once("://")?.1;
    let authority = rest.split(['/', '?', '#']).next()?;
    let authority = authority.rsplit_once('@').map_or(authority, |(_, a)| a);
    let host = if authority.starts_with('[') {
        authority.split_once(']').map(|(h, _)| &h[1..])?
    } else {
        authority.split(':').next()?
    };
    (!host.is_empty()).then_some(host)
}

/// The Local model's server when it is not on this PC.
pub fn local_server(base_url: Option<&str>) -> Option<String> {
    let raw = base_url?.trim();
    if raw.is_empty() {
        return None;
    }
    match url_host(raw) {
        None => Some(format!("the Ollama server at {raw}")),
        Some(h) if is_loopback(h) => None,
        Some(h) => Some(format!("the Ollama server at {h}")),
    }
}

/// Who receives data while Freefall runs: the planner's company (with the
/// model's company when a router forwards it), the Ollama server when it is
/// not on this PC, and OpenAI when its key is saved (the safety check).
pub fn recipients(provider: &str, model: &str, openai_key: bool, local_base_url: Option<&str>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut add = |n: Option<String>| {
        if let Some(n) = n
            && !out.contains(&n)
        {
            out.push(n);
        }
    };
    add(planner_name(provider, model));
    if brain::provider(provider).vendor == "ollama" {
        add(local_server(local_base_url));
    }
    if openai_key {
        add(Some("OpenAI".into()));
    }
    out
}

/// A vendor's base URL as the brain the app starts reads it:
/// FREEFALL_<VENDOR>_BASE_URL, else `<vendor>` under `[base_urls]` (or
/// `base_urls.<vendor>`) in the brain's config file.
pub fn base_url(vendor: &str, env: &dyn Fn(&str) -> Option<String>, config_text: Option<&str>) -> Option<String> {
    let name = format!("FREEFALL_{}_BASE_URL", vendor.to_ascii_uppercase().replace('-', "_"));
    if let Some(v) = env(&name).filter(|v| !v.is_empty()) {
        return Some(v);
    }
    let mut section = String::new();
    for raw in config_text?.lines() {
        let line = raw.split('#').next().unwrap_or("").trim();
        if line.starts_with('[') {
            section = line.trim_matches(|c| c == '[' || c == ']' || c == ' ').to_string();
            continue;
        }
        let Some((k, v)) = line.split_once('=') else {
            continue;
        };
        let key = k.trim().replace('"', "");
        let value = v.trim().trim_matches(|c| c == '"' || c == '\'');
        if (section == "base_urls" && key == vendor) || (section.is_empty() && key == format!("base_urls.{vendor}")) {
            return (!value.is_empty()).then(|| value.to_string());
        }
    }
    None
}

/// "OpenAI", "OpenAI and Google", "OpenRouter, Google and OpenAI".
pub fn list(names: &[String]) -> String {
    match names {
        [] => String::new(),
        [one] => one.clone(),
        [rest @ .., last] => format!("{} and {last}", rest.join(", ")),
    }
}

/// The first-run text, shown before any frame is sent.
pub fn first_run(recipients: &[String]) -> String {
    if recipients.is_empty() {
        return "Freefall reads your screen and the text of the app you are using on this PC only, while it is running."
            .into();
    }
    format!(
        "Freefall sends your screen and the text of the app you are using to {}, while it is running.",
        list(recipients)
    )
}

/// What the user agreed to: the companies named in the disclosure they
/// accepted (None before the first acceptance). Switching the model can add
/// a company; nothing goes to it until the user accepts a text that names it.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Consent {
    pub accepted: Option<Vec<String>>,
}

impl Consent {
    /// Companies in `recipients` not accepted yet, in order.
    pub fn unaccepted(&self, recipients: &[String]) -> Vec<String> {
        let a = self.accepted.as_deref().unwrap_or(&[]);
        recipients.iter().filter(|r| !a.contains(r)).cloned().collect()
    }

    /// Accepted once and covering everyone in `recipients`. An empty list
    /// (everything stays on this PC) still needs the first acceptance.
    pub fn covers(&self, recipients: &[String]) -> bool {
        self.accepted.is_some() && self.unaccepted(recipients).is_empty()
    }

    pub fn accept(&mut self, recipients: &[String]) {
        let mut a = self.accepted.take().unwrap_or_default();
        for r in recipients {
            if !a.contains(r) {
                a.push(r.clone());
            }
        }
        a.sort();
        self.accepted = Some(a);
    }

    /// Before an accepted set existed the app kept a plain flag, which
    /// agreed to what that screen named.
    pub fn from_legacy(legacy_accepted: bool, legacy_recipients: &[String]) -> Consent {
        let mut c = Consent::default();
        if legacy_accepted {
            c.accept(legacy_recipients);
        }
        c
    }
}

/// The extra line when the disclosure is shown again: who is new.
pub fn new_recipients_line(new: &[String]) -> Option<String> {
    (!new.is_empty()).then(|| format!("New since you last agreed: {}.", list(new)))
}

/// Who receives data with this provider, for the agent page.
pub fn data_line(recipients: &[String]) -> String {
    if recipients.is_empty() {
        "Data stays on this PC".into()
    } else {
        format!("Data goes to {}", list(recipients))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn recipients_follow_the_mac_rules() {
        assert_eq!(recipients("OpenAI", "gpt-6-luna", true, None), s(&["OpenAI"]));
        assert_eq!(
            recipients("OpenRouter", "google/gemini-3.1-flash-lite", false, None),
            s(&["OpenRouter (Google model)"])
        );
        assert_eq!(
            recipients("Anthropic", "claude-haiku-5-5", true, None),
            s(&["Anthropic", "OpenAI"])
        );
        assert!(recipients("Demo", "demo", false, None).is_empty());
        assert!(recipients("Local", "x", false, Some("http://127.0.0.1:11434/v1")).is_empty());
        assert_eq!(
            recipients("Local", "x", false, Some("http://gpu-box.lan:11434/v1")),
            s(&["the Ollama server at gpu-box.lan"])
        );
    }

    #[test]
    fn wording() {
        assert_eq!(list(&s(&["A", "B", "C"])), "A, B and C");
        assert_eq!(
            first_run(&s(&["Anthropic", "OpenAI"])),
            "Freefall sends your screen and the text of the app you are using to Anthropic and OpenAI, while it is running."
        );
        assert!(first_run(&[]).contains("on this PC only"));
        assert_eq!(data_line(&[]), "Data stays on this PC");
        assert_eq!(
            new_recipients_line(&s(&["Google"])).unwrap(),
            "New since you last agreed: Google."
        );
    }

    #[test]
    fn consent_covers_only_what_was_named() {
        let mut c = Consent::default();
        assert!(!c.covers(&[]));
        c.accept(&s(&["OpenAI"]));
        assert!(c.covers(&[]));
        assert!(c.covers(&s(&["OpenAI"])));
        assert!(!c.covers(&s(&["Anthropic", "OpenAI"])));
        assert_eq!(c.unaccepted(&s(&["Anthropic", "OpenAI"])), s(&["Anthropic"]));
        assert!(Consent::from_legacy(true, &[]).covers(&[]));
        assert!(!Consent::from_legacy(false, &[]).covers(&[]));
    }

    #[test]
    fn base_urls_from_env_and_config() {
        let none = |_: &str| None;
        let env = |k: &str| (k == "FREEFALL_OLLAMA_BASE_URL").then(|| "http://box:1/v1".to_string());
        assert_eq!(base_url("ollama", &env, None).as_deref(), Some("http://box:1/v1"));
        let cfg = "provider = \"x\"\n[base_urls]\nopenai = \"https://gw.example/v1\" # gateway\n";
        assert_eq!(
            base_url("openai", &none, Some(cfg)).as_deref(),
            Some("https://gw.example/v1")
        );
        assert_eq!(base_url("anthropic", &none, Some(cfg)), None);
        assert_eq!(
            base_url("ollama", &none, Some("base_urls.ollama = 'http://h:2'")).as_deref(),
            Some("http://h:2")
        );
        assert_eq!(url_host("https://user@h.example:9/x"), Some("h.example"));
        assert_eq!(url_host("http://[::1]:1/"), Some("::1"));
    }
}
