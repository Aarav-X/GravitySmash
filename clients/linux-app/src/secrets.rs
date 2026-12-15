//! Provider keys in the Secret Service (GNOME Keyring, KWallet, KeePassXC),
//! one item per environment variable name. Values never reach a log, a file
//! or an error message.

use std::collections::HashMap;

use secret_service::EncryptionType;
use secret_service::blocking::SecretService;

fn attrs(account: &str) -> HashMap<&str, &str> {
    HashMap::from([("application", "freefall"), ("account", account)])
}

fn connect() -> Result<SecretService<'static>, String> {
    SecretService::connect(EncryptionType::Dh)
        .map_err(|e| format!("No Secret Service (install gnome-keyring or KWallet, or unlock your keyring): {e}"))
}

/// The saved key for `account` (e.g. `OPENAI_API_KEY`), unlocking the
/// keyring if needed (the desktop may ask for the login password).
pub fn get(account: &str) -> Result<Option<String>, String> {
    let ss = connect()?;
    let found = ss.search_items(attrs(account)).map_err(|e| format!("keyring search failed: {e}"))?;
    let item = match (found.unlocked.into_iter().next(), found.locked.into_iter().next()) {
        (Some(i), _) => i,
        (None, Some(i)) => {
            i.unlock().map_err(|e| format!("keyring is locked: {e}"))?;
            i
        }
        (None, None) => return Ok(None),
    };
    let bytes = item.get_secret().map_err(|e| format!("cannot read the key for {account}: {e}"))?;
    let key = String::from_utf8(bytes).map_err(|_| format!("the saved key for {account} is not text"))?;
    Ok((!key.is_empty()).then_some(key))
}

pub fn set(account: &str, key: &str) -> Result<(), String> {
    let key = key.trim();
    if key.is_empty() {
        return delete(account);
    }
    let ss = connect()?;
    let c = ss.get_default_collection().map_err(|e| format!("no default keyring: {e}"))?;
    c.ensure_unlocked().map_err(|e| format!("keyring is locked: {e}"))?;
    c.create_item(&format!("Freefall {account}"), attrs(account), key.as_bytes(), true, "text/plain")
        .map_err(|e| format!("cannot save the key for {account}: {e}"))?;
    Ok(())
}

pub fn delete(account: &str) -> Result<(), String> {
    let ss = connect()?;
    let found = ss.search_items(attrs(account)).map_err(|e| format!("keyring search failed: {e}"))?;
    for item in found.unlocked.iter().chain(found.locked.iter()) {
        item.delete().map_err(|e| format!("cannot delete the key for {account}: {e}"))?;
    }
    Ok(())
}

/// The keys a brain for `spec` gets, read from the keyring. Errors become
/// a note; missing keys are simply absent.
pub fn brain_keys(spec: &str) -> (Vec<(String, String)>, Option<String>) {
    let mut keys = Vec::new();
    let mut note = None;
    for env in crate::settings::brain_key_envs(spec) {
        match get(env) {
            Ok(Some(k)) => keys.push((env.to_string(), k)),
            Ok(None) => {}
            Err(e) => note = Some(e),
        }
    }
    (keys, note)
}
