//! The local brain this app starts: `freefall serve` on loopback, found on
//! `$FREEFALL_BRAIN` or `PATH`. Keys come from the Secret Service and go to
//! the child's environment only: never arguments, files, logs or the socket.
//! The brain exits when this app closes its stdin (`FREEFALL_EXIT_WITH_APP`),
//! so a crashed app never leaves a brain holding keys behind.

use std::collections::hash_map::RandomState;
use std::ffi::OsString;
use std::fs::File;
use std::hash::BuildHasher;
use std::io::{Read, Seek, SeekFrom};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use freefall_client_core::transport::loopback_addr;

/// The `freefall` executable: `$FREEFALL_BRAIN` when it names a file, else
/// `freefall` on `PATH`, else `~/.local/bin/freefall`.
pub fn find_freefall(override_path: Option<OsString>, path: Option<OsString>, home: &Path) -> Option<PathBuf> {
    if let Some(p) = override_path.map(PathBuf::from) {
        return p.is_file().then_some(p);
    }
    let dirs = path.map(|p| std::env::split_paths(&p).collect::<Vec<_>>()).unwrap_or_default();
    dirs.into_iter()
        .chain([home.join(".local/bin")])
        .map(|d| d.join("freefall"))
        .find(|p| is_executable(p))
}

fn is_executable(p: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        p.metadata().map(|m| m.is_file() && m.permissions().mode() & 0o111 != 0).unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        p.is_file()
    }
}

pub fn serve_args(provider: &str, addr: SocketAddr) -> Vec<String> {
    vec![
        "serve".into(),
        "--host".into(),
        addr.ip().to_string(),
        "--port".into(),
        addr.port().to_string(),
        "--provider".into(),
        provider.into(),
    ]
}

/// Extra environment for the child: the keys (non-empty only), their names
/// (never values) so the brain can say where a key came from, and the
/// exit-with-app switch.
pub fn child_env(keys: &[(String, String)]) -> Vec<(String, String)> {
    let given: Vec<&(String, String)> = keys.iter().filter(|(_, v)| !v.is_empty()).collect();
    let mut env: Vec<(String, String)> = given.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
    let mut names: Vec<&str> = given.iter().map(|(k, _)| k.as_str()).collect();
    names.sort_unstable();
    env.push(("FREEFALL_APP_KEYS".into(), names.join(",")));
    env.push(("FREEFALL_EXIT_WITH_APP".into(), "1".into()));
    env.push(("PYTHONUNBUFFERED".into(), "1".into()));
    env
}

/// In-memory fingerprint of the keys a brain started with, so a changed key
/// restarts it. Seeded per process; never stored or logged.
pub fn fingerprint(keys: &[(String, String)]) -> u64 {
    static SEED: OnceLock<RandomState> = OnceLock::new();
    let mut sorted: Vec<&(String, String)> = keys.iter().filter(|(_, v)| !v.is_empty()).collect();
    sorted.sort();
    SEED.get_or_init(RandomState::new).hash_one(&sorted)
}

pub fn listening(addr: SocketAddr) -> bool {
    TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

/// Plain words for a brain that did not come up, from its log tail.
pub fn explain(log_tail: &str, port: u16) -> String {
    let lower = log_tail.to_lowercase();
    if lower.contains("already in use") {
        return format!("Port {port} is in use by another program. Stop it, or change the brain URL in Settings.");
    }
    if lower.contains("modulenotfounderror") || lower.contains("no module named") {
        return "The brain is missing a Python package. Reinstall it: pipx install freefall (or uv tool install freefall).".into();
    }
    if lower.contains("api key") || lower.contains("api_key") {
        return "The brain needs a key for this model. Paste it in Settings, or pick the Demo model.".into();
    }
    let last = log_tail.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("").trim();
    if last.is_empty() {
        format!("The brain did not start listening on port {port}.")
    } else {
        format!("The brain did not start: {}", last.chars().take(240).collect::<String>())
    }
}

pub struct Brain {
    child: Child,
    pub provider: String,
    pub keys: u64,
}

impl Brain {
    /// Start `exe serve ...` and wait until it accepts connections.
    pub fn start(exe: &Path, provider: &str, addr: SocketAddr, keys: &[(String, String)], log: &Path, wait: Duration) -> Result<Brain, String> {
        if let Some(dir) = log.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        }
        let out = File::create(log).map_err(|e| format!("cannot write the brain log {}: {e}", log.display()))?;
        let err = out.try_clone().map_err(|e| e.to_string())?;
        let mut cmd = Command::new(exe);
        cmd.args(serve_args(provider, addr)).stdin(Stdio::piped()).stdout(out).stderr(err);
        for (k, v) in child_env(keys) {
            cmd.env(k, v);
        }
        let mut child = cmd.spawn().map_err(|e| format!("cannot run {}: {e}", exe.display()))?;
        let deadline = Instant::now() + wait;
        loop {
            if listening(addr) {
                return Ok(Brain { child, provider: provider.into(), keys: fingerprint(keys) });
            }
            if let Ok(Some(_)) = child.try_wait() {
                return Err(explain(&tail(log, 4096), addr.port()));
            }
            if Instant::now() >= deadline {
                let _ = child.kill();
                let _ = child.wait();
                return Err(explain(&tail(log, 4096), addr.port()));
            }
            std::thread::sleep(Duration::from_millis(150));
        }
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    /// Close stdin (the brain exits by itself), then kill after a grace period.
    pub fn stop(mut self) {
        drop(self.child.stdin.take());
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The last `max` bytes of a file, as text.
pub fn tail(path: &Path, max: u64) -> String {
    let Ok(mut f) = File::open(path) else { return String::new() };
    let len = f.metadata().map(|m| m.len()).unwrap_or(0);
    let _ = f.seek(SeekFrom::Start(len.saturating_sub(max)));
    let mut buf = Vec::new();
    let _ = f.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).into_owned()
}

/// The brain address from a `ws://` URL (loopback only).
pub fn endpoint(url: &str) -> Result<SocketAddr, String> {
    loopback_addr(url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keys_go_to_env_only() {
        let keys = vec![("OPENAI_API_KEY".to_string(), "sk-secret".to_string()), ("GEMINI_API_KEY".to_string(), String::new())];
        let addr: SocketAddr = "127.0.0.1:8765".parse().unwrap();
        let args = serve_args("openai:gpt-6-luna", addr);
        assert_eq!(args, ["serve", "--host", "127.0.0.1", "--port", "8765", "--provider", "openai:gpt-6-luna"]);
        assert!(!args.iter().any(|a| a.contains("sk-")));
        let env = child_env(&keys);
        assert!(env.contains(&("OPENAI_API_KEY".into(), "sk-secret".into())));
        assert!(!env.iter().any(|(k, _)| k == "GEMINI_API_KEY"), "empty keys are not passed");
        assert!(env.contains(&("FREEFALL_APP_KEYS".into(), "OPENAI_API_KEY".into())));
        assert!(env.contains(&("FREEFALL_EXIT_WITH_APP".into(), "1".into())));
        assert_eq!(fingerprint(&keys), fingerprint(&keys[..1]));
        assert_ne!(fingerprint(&keys), fingerprint(&[("OPENAI_API_KEY".into(), "other".into())]));
    }

    #[test]
    fn finds_the_executable() {
        let dir = std::env::temp_dir().join(format!("freefall-find-{}", std::process::id()));
        let bin = dir.join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        let exe = bin.join("freefall");
        std::fs::write(&exe, "#!/bin/sh\n").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&exe, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        let path = std::env::join_paths([dir.join("nothing"), bin.clone()]).unwrap();
        assert_eq!(find_freefall(None, Some(path.clone()), &dir), Some(exe.clone()));
        assert_eq!(find_freefall(Some(exe.clone().into()), None, &dir), Some(exe.clone()));
        assert_eq!(find_freefall(Some(dir.join("missing").into()), Some(path), &dir), None, "a bad override is not ignored");
        assert_eq!(find_freefall(None, None, &dir), None);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn explains_failures_in_plain_words() {
        assert!(explain("error: port 8765 is already in use.", 8765).contains("Port 8765 is in use"));
        assert!(explain("ModuleNotFoundError: No module named 'websockets'", 1).contains("missing a Python package"));
        assert_eq!(explain("", 9), "The brain did not start listening on port 9.");
        assert!(explain("note: a\nboom\n\n", 9).ends_with("boom"));
        assert!(endpoint("ws://10.1.2.3:8765/v1/session").is_err());
    }
}
