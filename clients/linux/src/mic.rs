//! Push-to-talk audio on Linux through PipeWire's own tools.
//!
//! Capture is `pw-cat --record --raw` (part of pipewire, like `pw-record`):
//! raw PCM16 24 kHz mono on stdout, the brain's AudioIn format. Playback
//! of the agent's spoken replies is the same tool in reverse. No new
//! audio dependency: a missing tool is a named error, not a silent mute.

use std::io::{Read, Write};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::sync::mpsc::{self, SyncSender};

use freefall_client_core::backend::AudioCapture;

/// 100 ms of PCM16 24 kHz mono.
const CHUNK: usize = 24_000 * 2 / 10;

/// Records for a fixed talk window, then ends the utterance. The child
/// starts on the first chunk, so session setup never eats talk time.
pub struct PwCatCapture {
    chunks_left: usize,
    target: Option<String>,
    child: Option<Child>,
    out: Option<ChildStdout>,
}

impl PwCatCapture {
    pub fn new(talk_seconds: u64, target: Option<String>) -> Self {
        PwCatCapture {
            chunks_left: (talk_seconds.max(1) * 10) as usize,
            target,
            child: None,
            out: None,
        }
    }

    fn start(&mut self) -> Result<(), String> {
        let mut cmd = Command::new("pw-cat");
        cmd.args(["--record", "--raw", "--format=s16", "--rate=24000", "--channels=1"]);
        if let Some(target) = &self.target {
            cmd.arg(format!("--target={target}"));
        }
        cmd.arg("-");
        let mut child = cmd
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("microphone needs pw-cat (pipewire): {e}"))?;
        self.out = Some(child.stdout.take().ok_or("pw-cat gave no stdout")?);
        self.child = Some(child);
        Ok(())
    }
}

impl AudioCapture for PwCatCapture {
    fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, String> {
        if self.chunks_left == 0 {
            return Ok(None);
        }
        if self.child.is_none() {
            self.start()?;
        }
        let mut buf = vec![0u8; CHUNK];
        match self.out.as_mut().unwrap().read_exact(&mut buf) {
            Ok(()) => {
                self.chunks_left -= 1;
                Ok(Some(buf))
            }
            Err(e) if e.kind() == std::io::ErrorKind::UnexpectedEof => Ok(None),
            Err(e) => Err(format!("microphone read failed: {e}")),
        }
    }
}

impl Drop for PwCatCapture {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// Playback for the brain's spoken replies: PCM chunks in, sound out.
/// Returns the channel the session forwards VoiceOut payloads to; the
/// writer thread owns the `pw-cat --playback` child and exits with it
/// when the channel closes. A missing player only loses the voice.
pub fn voice_playback() -> SyncSender<Vec<u8>> {
    let (tx, rx) = mpsc::sync_channel::<Vec<u8>>(64);
    std::thread::spawn(move || {
        let mut child = match Command::new("pw-cat")
            .args([
                "--playback",
                "--raw",
                "--format=s16",
                "--rate=24000",
                "--channels=1",
                "-",
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            Ok(c) => c,
            Err(_) => return,
        };
        if let Some(mut stdin) = child.stdin.take() {
            while let Ok(pcm) = rx.recv() {
                if stdin.write_all(&pcm).is_err() {
                    break;
                }
            }
        }
        let _ = child.kill();
        let _ = child.wait();
    });
    tx
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunk_is_100ms_of_pcm16_24k_mono() {
        assert_eq!(CHUNK, 4800);
        let cap = PwCatCapture::new(3, None);
        assert_eq!(cap.chunks_left, 30);
    }
}
