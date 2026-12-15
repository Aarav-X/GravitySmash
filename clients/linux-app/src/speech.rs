//! Spoken replies: the brain's `say` text through speech-dispatcher
//! (`spd-say`) or `espeak-ng`, whichever is installed. Text goes on stdin,
//! never as an argument. Esc or Ctrl+Space stops it at once.

use std::io::Write;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Engine {
    SpeechDispatcher(PathBuf),
    EspeakNg(PathBuf),
}

impl Engine {
    pub fn name(&self) -> &'static str {
        match self {
            Engine::SpeechDispatcher(_) => "speech-dispatcher",
            Engine::EspeakNg(_) => "espeak-ng",
        }
    }

    /// Program and arguments to speak stdin and wait until done.
    pub fn command(&self) -> (PathBuf, Vec<&'static str>) {
        match self {
            Engine::SpeechDispatcher(p) => (p.clone(), vec!["--wait", "--pipe-mode"]),
            Engine::EspeakNg(p) => (p.clone(), vec!["--stdin"]),
        }
    }
}

/// The first engine found in `dirs`: speech-dispatcher, then espeak-ng.
pub fn choose(dirs: &[PathBuf]) -> Option<Engine> {
    let find = |name: &str| dirs.iter().map(|d| d.join(name)).find(|p| p.is_file());
    find("spd-say").map(Engine::SpeechDispatcher).or_else(|| find("espeak-ng").map(Engine::EspeakNg))
}

pub fn path_dirs() -> Vec<PathBuf> {
    std::env::var_os("PATH").map(|p| std::env::split_paths(&p).collect()).unwrap_or_default()
}

pub struct Speaker {
    engine: Option<Engine>,
    child: Option<Child>,
}

impl Speaker {
    pub fn new() -> Speaker {
        Speaker { engine: choose(&path_dirs()), child: None }
    }

    pub fn engine(&self) -> Option<&Engine> {
        self.engine.as_ref()
    }

    /// Speak `text`, cutting off whatever is still speaking.
    pub fn speak(&mut self, text: &str) -> Result<(), String> {
        self.stop();
        let Some(engine) = &self.engine else {
            return Err("No speech engine: install speech-dispatcher or espeak-ng to hear replies.".into());
        };
        let (prog, args) = engine.command();
        let mut child = Command::new(&prog)
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("cannot run {}: {e}", prog.display()))?;
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(text.replace('\n', " ").as_bytes());
            let _ = stdin.write_all(b"\n");
        }
        self.child = Some(child);
        Ok(())
    }

    /// Stop speaking now.
    pub fn stop(&mut self) {
        let Some(mut c) = self.child.take() else { return };
        let running = matches!(c.try_wait(), Ok(None));
        let _ = c.kill();
        let _ = c.wait();
        // speech-dispatcher keeps speaking a message its client sent; cancel it.
        if running && let Some(Engine::SpeechDispatcher(p)) = &self.engine {
            let _ = Command::new(p).arg("--cancel").stdout(Stdio::null()).stderr(Stdio::null()).status();
        }
    }
}

impl Default for Speaker {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for Speaker {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefers_speech_dispatcher_then_espeak() {
        let dir = std::env::temp_dir().join(format!("freefall-speech-{}", std::process::id()));
        let (a, b) = (dir.join("a"), dir.join("b"));
        std::fs::create_dir_all(&a).unwrap();
        std::fs::create_dir_all(&b).unwrap();
        assert_eq!(choose(&[a.clone(), b.clone()]), None);
        std::fs::write(b.join("espeak-ng"), "").unwrap();
        assert_eq!(choose(&[a.clone(), b.clone()]), Some(Engine::EspeakNg(b.join("espeak-ng"))));
        std::fs::write(b.join("spd-say"), "").unwrap();
        let e = choose(&[a, b.clone()]).unwrap();
        assert_eq!(e, Engine::SpeechDispatcher(b.join("spd-say")));
        assert_eq!(e.command().1, vec!["--wait", "--pipe-mode"]);
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
