//! Spoken `say` replies on Linux, through the system speech service.
//!
//! speech-dispatcher (`spd-say`) is preferred, `espeak-ng` is the fallback;
//! with neither installed replies print only. Each utterance is a child
//! process this client owns (`spd-say --wait`, so the child lives exactly as
//! long as the utterance), never a shell: the text is one argv entry after
//! `--`, so a reply starting with `-` cannot become an option. Stopping
//! kills our child; it never runs `spd-say --stop`/`--cancel`, which act on
//! every message in speech-dispatcher, including other apps' speech.
//! Speech is local: the text goes to the OS speech service and nowhere else.

use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

use freefall_client_core::backend::Speech;

/// Which system speech command speaks, in preference order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Engine {
    /// speech-dispatcher.
    SpdSay,
    /// espeak-ng, when speech-dispatcher is not installed.
    EspeakNg,
}

impl Engine {
    fn program(self) -> &'static str {
        match self {
            Engine::SpdSay => "spd-say",
            Engine::EspeakNg => "espeak-ng",
        }
    }

    /// The argv for one utterance. `--wait` keeps `spd-say` alive until the
    /// utterance ends, so killing the child stops exactly our speech.
    fn args(self, text: &str) -> Vec<String> {
        match self {
            Engine::SpdSay => vec!["--wait".into(), "--".into(), text.into()],
            Engine::EspeakNg => vec!["--".into(), text.into()],
        }
    }
}

/// The first executable `name` on `path` (a `PATH` value), if any.
fn find_in_path(name: &str, path: &OsStr) -> Option<PathBuf> {
    std::env::split_paths(path)
        .map(|dir| dir.join(name))
        .find(|candidate| is_executable(candidate))
}

#[cfg(unix)]
fn is_executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    std::fs::metadata(path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
}

#[cfg(not(unix))]
fn is_executable(path: &Path) -> bool {
    path.is_file()
}

/// The speech backend for this machine: the preferred engine found on
/// `path`, or none (replies then print only).
pub struct SystemSpeech {
    engine: Option<(Engine, PathBuf)>,
    /// The utterance in progress, if any. A new `speak` replaces it.
    child: Option<Child>,
}

impl SystemSpeech {
    /// Detect from this process's `PATH`.
    pub fn detect() -> Self {
        Self::detect_in(std::env::var_os("PATH").as_deref().unwrap_or_default())
    }

    /// Detect from a given `PATH` value (tests point it at stubs).
    pub fn detect_in(path: &OsStr) -> Self {
        let engine = [Engine::SpdSay, Engine::EspeakNg]
            .into_iter()
            .find_map(|engine| find_in_path(engine.program(), path).map(|program| (engine, program)));
        SystemSpeech { engine, child: None }
    }

    /// Which engine will speak, for the disclosure line and tests.
    pub fn engine(&self) -> Option<Engine> {
        self.engine.as_ref().map(|(engine, _)| *engine)
    }

    /// Forget an utterance that already finished, so `stop` stays a no-op
    /// and no zombie is left behind.
    fn reap(&mut self) {
        if let Some(child) = &mut self.child
            && child.try_wait().is_ok_and(|status| status.is_some())
        {
            self.child = None;
        }
    }
}

impl Speech for SystemSpeech {
    fn available(&self) -> bool {
        self.engine.is_some()
    }

    fn speak(&mut self, text: &str) -> Result<(), String> {
        let Some((engine, program)) = self.engine.clone() else {
            return Ok(()); // no backend: the reply already printed
        };
        if text.trim().is_empty() {
            return Ok(());
        }
        // A new reply replaces the one still speaking.
        self.stop()?;
        let child = Command::new(&program)
            .args(engine.args(text))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("{}: {e}", program.display()))?;
        self.child = Some(child);
        Ok(())
    }

    fn stop(&mut self) -> Result<(), String> {
        self.reap();
        if let Some(mut child) = self.child.take() {
            // Our child only; never speech-dispatcher's global stop/cancel.
            let _ = child.kill();
            let _ = child.wait();
        }
        Ok(())
    }
}

impl Drop for SystemSpeech {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utterance_argv_never_lets_text_become_an_option() {
        assert_eq!(
            Engine::SpdSay.args("-rf / is not an option"),
            ["--wait", "--", "-rf / is not an option"]
        );
        assert_eq!(Engine::EspeakNg.args("--help"), ["--", "--help"]);
        assert_eq!(
            Engine::SpdSay.args("Done. Two files moved."),
            ["--wait", "--", "Done. Two files moved."]
        );
    }

    #[test]
    fn no_backend_means_unavailable_and_silent() {
        let mut speech = SystemSpeech::detect_in(OsStr::new(""));
        assert_eq!(speech.engine(), None);
        assert!(!speech.available());
        speech.speak("hello").unwrap();
        speech.stop().unwrap();
    }

    /// A stub speech command that records its argv, one line per call, then
    /// sleeps like a long utterance. No audio, no network.
    #[cfg(unix)]
    fn stub(dir: &Path, name: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let log = dir.join(format!("{name}.log"));
        let script = dir.join(name);
        std::fs::write(
            &script,
            format!(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{}'\nexec sleep 30\n",
                log.display()
            ),
        )
        .unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o755)).unwrap();
        log
    }

    #[cfg(unix)]
    fn wait_for_log(log: &Path, lines: usize) -> String {
        for _ in 0..200 {
            if let Ok(text) = std::fs::read_to_string(log)
                && text.lines().count() >= lines
            {
                return text;
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        panic!("stub log {log:?} never reached {lines} lines");
    }

    #[cfg(unix)]
    #[test]
    fn spd_say_is_preferred_and_stop_kills_only_our_utterance() {
        let dir = std::env::temp_dir().join(format!("freefall-speech-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let spd_log = stub(&dir, "spd-say");
        let espeak_log = stub(&dir, "espeak-ng");

        let mut speech = SystemSpeech::detect_in(dir.as_os_str());
        assert_eq!(speech.engine(), Some(Engine::SpdSay));
        assert!(speech.available());

        speech.speak("-leading dash reply").unwrap();
        assert_eq!(wait_for_log(&spd_log, 1), "--wait -- -leading dash reply\n");
        assert!(!espeak_log.exists(), "espeak-ng is only the fallback");

        // A new reply replaces the utterance still speaking.
        speech.speak("second reply").unwrap();
        assert_eq!(
            wait_for_log(&spd_log, 2),
            "--wait -- -leading dash reply\n--wait -- second reply\n"
        );
        let pid = speech.child.as_ref().unwrap().id();

        speech.stop().unwrap();
        assert!(speech.child.is_none());
        speech.stop().unwrap(); // idempotent
        // The killed child is reaped, not left running or zombie.
        assert!(!Path::new(&format!("/proc/{pid}")).exists());

        // Blank replies never reach the backend.
        speech.speak("   ").unwrap();
        assert_eq!(std::fs::read_to_string(&spd_log).unwrap().lines().count(), 2);

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn espeak_ng_is_the_fallback_when_spd_say_is_absent() {
        let dir = std::env::temp_dir().join(format!("freefall-speech-fallback-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let log = stub(&dir, "espeak-ng");

        let mut speech = SystemSpeech::detect_in(dir.as_os_str());
        assert_eq!(speech.engine(), Some(Engine::EspeakNg));
        speech.speak("fallback reply").unwrap();
        assert_eq!(wait_for_log(&log, 1), "-- fallback reply\n");
        speech.stop().unwrap();

        let _ = std::fs::remove_dir_all(&dir);
    }
}
