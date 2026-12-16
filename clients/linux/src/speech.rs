//! Spoken `say` replies on Linux through the system speech service.
//!
//! `speech-dispatcher` (`spd-say`) is preferred; `espeak-ng` is the fallback.
//! With neither installed the factory returns `None` and replies print only.
//! Lines queue in order and one child process this client owns speaks at a
//! time. `stop` kills that child and discards the queue; it never calls
//! `spd-say --stop`/`--cancel`, which would silence other applications too.
//! The text is passed as one argument after `--`, so a reply starting with `-`
//! cannot become an option, and no shell is involved.

use std::cell::RefCell;
use std::collections::VecDeque;
use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

use freefall_client_core::backend::Speech;

/// Which system speech command speaks, in preference order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Engine {
    SpdSay,
    EspeakNg,
}

impl Engine {
    fn program(self) -> &'static str {
        match self {
            Engine::SpdSay => "spd-say",
            Engine::EspeakNg => "espeak-ng",
        }
    }

    /// `--wait` keeps `spd-say` alive until the utterance ends, so killing
    /// the child stops exactly our speech.
    fn args(self, text: &str) -> Vec<String> {
        match self {
            Engine::SpdSay => vec!["--wait".into(), "--".into(), text.into()],
            Engine::EspeakNg => vec!["--".into(), text.into()],
        }
    }
}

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

/// The system voice for this machine. State sits in a `RefCell` because
/// `Speech::speaking(&self)` also advances a finished line to the next queued
/// one while the runner drains playback after the task ended.
pub struct SystemSpeech {
    engine: (Engine, PathBuf),
    state: RefCell<Playback>,
}

#[derive(Default)]
struct Playback {
    child: Option<Child>,
    queue: VecDeque<String>,
}

impl SystemSpeech {
    /// The factory the runner calls only when this run should speak.
    pub fn system() -> Option<Box<dyn Speech>> {
        Self::detect_in(std::env::var_os("PATH").as_deref().unwrap_or_default())
            .map(|speech| Box::new(speech) as Box<dyn Speech>)
    }

    /// Detect from a given `PATH` value (tests point it at stubs).
    pub fn detect_in(path: &OsStr) -> Option<Self> {
        let engine = [Engine::SpdSay, Engine::EspeakNg]
            .into_iter()
            .find_map(|engine| find_in_path(engine.program(), path).map(|program| (engine, program)))?;
        Some(SystemSpeech {
            engine,
            state: RefCell::new(Playback::default()),
        })
    }

    pub fn engine(&self) -> Engine {
        self.engine.0
    }

    /// Reap a finished line and start the next queued one. A line whose engine
    /// cannot start is dropped and the queue moves on; an error surfaces only
    /// when nothing ended up playing or queued.
    fn advance(&self) -> Result<(), String> {
        let mut state = self.state.borrow_mut();
        if let Some(child) = &mut state.child
            && child.try_wait().is_ok_and(|status| status.is_some())
        {
            state.child = None;
        }
        let mut first_error = None;
        while state.child.is_none() {
            let Some(text) = state.queue.pop_front() else {
                break;
            };
            let (engine, program) = &self.engine;
            match Command::new(program)
                .args(engine.args(&text))
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
            {
                Ok(child) => state.child = Some(child),
                Err(e) => {
                    first_error.get_or_insert_with(|| format!("{}: {e}", program.display()));
                }
            }
        }
        match first_error {
            Some(e) if state.child.is_none() && state.queue.is_empty() => Err(e),
            _ => Ok(()),
        }
    }
}

impl Speech for SystemSpeech {
    fn speak(&mut self, text: &str) -> Result<(), String> {
        if text.trim().is_empty() {
            return Ok(());
        }
        self.state.borrow_mut().queue.push_back(text.to_string());
        self.advance()
    }

    fn stop(&mut self) {
        let mut state = self.state.borrow_mut();
        state.queue.clear();
        if let Some(mut child) = state.child.take() {
            // Our child only; never speech-dispatcher's global stop/cancel.
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    fn speaking(&self) -> bool {
        let _ = self.advance();
        let state = self.state.borrow();
        state.child.is_some() || !state.queue.is_empty()
    }
}

impl Drop for SystemSpeech {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    use std::time::Duration;

    #[test]
    fn utterance_argv_never_lets_text_become_an_option() {
        assert_eq!(
            Engine::SpdSay.args("-rf / is not an option"),
            ["--wait", "--", "-rf / is not an option"]
        );
        assert_eq!(Engine::EspeakNg.args("--help"), ["--", "--help"]);
    }

    #[test]
    fn no_backend_means_no_voice_to_attach() {
        assert!(SystemSpeech::detect_in(OsStr::new("")).is_none());
        assert!(SystemSpeech::detect_in(OsStr::new("/definitely/not/a/path")).is_none());
    }

    #[cfg(unix)]
    fn stub(dir: &Path, name: &str, sleep: bool) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let log = dir.join(format!("{name}.log"));
        let script = dir.join(name);
        std::fs::write(
            &script,
            format!(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{}'\n{}\n",
                log.display(),
                if sleep { "exec sleep 30" } else { "exit 0" }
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
            std::thread::sleep(Duration::from_millis(10));
        }
        panic!("stub log {log:?} never reached {lines} lines");
    }

    #[cfg(unix)]
    #[test]
    fn lines_queue_in_order_and_stop_discards_the_queue() {
        let dir = std::env::temp_dir().join(format!("freefall-speech-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let spd_log = stub(&dir, "spd-say", true);
        let espeak_log = stub(&dir, "espeak-ng", true);

        let mut speech = SystemSpeech::detect_in(dir.as_os_str()).unwrap();
        assert_eq!(speech.engine(), Engine::SpdSay);
        assert!(!speech.speaking());

        speech.speak("-leading dash reply").unwrap();
        assert_eq!(wait_for_log(&spd_log, 1), "--wait -- -leading dash reply\n");
        assert!(!espeak_log.exists(), "espeak-ng is only the fallback");
        assert!(speech.speaking());

        speech.speak("second reply").unwrap();
        std::thread::sleep(Duration::from_millis(100));
        assert_eq!(std::fs::read_to_string(&spd_log).unwrap().lines().count(), 1);
        assert!(speech.speaking(), "queued line counts as speaking");

        speech.stop();
        assert!(!speech.speaking());
        speech.stop();
        std::thread::sleep(Duration::from_millis(100));
        assert_eq!(
            std::fs::read_to_string(&spd_log).unwrap().lines().count(),
            1,
            "the queued line never started"
        );

        speech.speak("   ").unwrap();
        assert!(!speech.speaking());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn queued_lines_drain_in_order_and_espeak_is_the_fallback() {
        let dir = std::env::temp_dir().join(format!("freefall-speech-drain-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let log = stub(&dir, "spd-say", false);

        let mut speech = SystemSpeech::detect_in(dir.as_os_str()).unwrap();
        speech.speak("first line").unwrap();
        speech.speak("second line").unwrap();
        for _ in 0..200 {
            if !speech.speaking() {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        assert!(!speech.speaking());
        assert_eq!(wait_for_log(&log, 2), "--wait -- first line\n--wait -- second line\n");

        let fallback_dir = std::env::temp_dir().join(format!("freefall-speech-fallback-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&fallback_dir);
        std::fs::create_dir_all(&fallback_dir).unwrap();
        let espeak_log = stub(&fallback_dir, "espeak-ng", true);
        let mut fallback = SystemSpeech::detect_in(fallback_dir.as_os_str()).unwrap();
        assert_eq!(fallback.engine(), Engine::EspeakNg);
        fallback.speak("fallback reply").unwrap();
        assert_eq!(wait_for_log(&espeak_log, 1), "-- fallback reply\n");
        fallback.stop();

        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&fallback_dir);
    }
}
