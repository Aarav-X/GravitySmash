//! The app's bridge and launcher against the real Python brain with the
//! scripted fake model (`clients/scripts/fake_brain.py`), over loopback.
//! Fake OS backends: nothing on this machine is captured or touched.
//!
//! Runs when FREEFALL_PYTHON points at a Python with the brain installed
//! (`make test-clients` sets it); skipped otherwise, with a message.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};

use freefall_app_core::brain::{BrainManager, BrainStatus, START_WAIT};
use freefall_app_core::bridge::{Bridge, BridgeConfig, NullSink, TaskInfo, TaskState};
use freefall_app_core::keys::KeyStore;
use freefall_app_core::os::FakeFactory;

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("..")
}

fn python() -> Option<String> {
    let p = std::env::var("FREEFALL_PYTHON").ok();
    if p.is_none() {
        eprintln!("skipped: set FREEFALL_PYTHON to a Python with the brain installed");
    }
    p
}

struct Server {
    child: Child,
    url: String,
}

impl Drop for Server {
    fn drop(&mut self) {
        drop(self.child.stdin.take());
        let end = Instant::now() + Duration::from_secs(3);
        while Instant::now() < end {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn fake_brain(python: &str) -> Server {
    let data = root().join(".scratch/app-fake-brain");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root().join("clients/scripts/fake_brain.py"))
        .arg("--data-dir")
        .arg(&data)
        .current_dir(root())
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"))
        .to_string();
    Server {
        child,
        url: format!("ws://127.0.0.1:{port}/v1/session"),
    }
}

/// A brain stand-in that answers session.create and then never finishes
/// anything, so a task stays running until it is stopped.
fn silent_brain(python: &str) -> Server {
    let script = r#"
import asyncio, json, sys
from websockets.asyncio.server import serve
async def h(ws):
    try:
        async for m in ws:
            if isinstance(m, str) and '"session.create"' in m:
                await ws.send(json.dumps({"type": "session.created", "id": "e1", "session": "s1", "ts": 0,
                                          "data": {"session": "s1", "brain": "stub"}}))
    except Exception:
        pass
async def main():
    async with serve(h, "127.0.0.1", 0, origins=[None]) as s:
        print("PORT", s.sockets[0].getsockname()[1], flush=True)
        await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)
asyncio.run(main())
"#;
    let mut child = Command::new(python)
        .args(["-I", "-c", script])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the stand-in brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line.trim().strip_prefix("PORT ").unwrap().to_string();
    Server {
        child,
        url: format!("ws://127.0.0.1:{port}/v1/session"),
    }
}

fn bridge(url: &str, seconds: u64) -> Bridge {
    Bridge::new(
        BridgeConfig {
            brain_url: url.into(),
            seconds,
        },
        Arc::new(FakeFactory),
        Arc::new(NullSink),
    )
}

fn finished(b: &Bridge, id: u64) -> TaskInfo {
    let end = Instant::now() + Duration::from_secs(40);
    loop {
        let t = b.tasks().into_iter().find(|t| t.id == id).unwrap();
        if t.state != TaskState::Running || Instant::now() > end {
            return t;
        }
        std::thread::sleep(Duration::from_millis(30));
    }
}

#[test]
fn a_dry_run_task_finishes_against_the_real_brain() {
    let Some(py) = python() else { return };
    let brain = fake_brain(&py);
    let b = bridge(&brain.url, 20);
    let id = b.ask("show me a dry run", "dry-run").unwrap();
    let t = finished(&b, id);
    assert_eq!(t.state, TaskState::Done, "{t:?}");
    assert!(t.lines.iter().any(|l| l.starts_with("session ")), "{:?}", t.lines);
    assert!(
        t.lines.iter().any(|l| l.starts_with("say:") && l.contains("dry run")),
        "{:?}",
        t.lines
    );
    assert!(t.lines.iter().any(|l| l.contains("ok=true")), "{:?}", t.lines);
}

#[test]
fn guide_mode_also_runs() {
    let Some(py) = python() else { return };
    let brain = fake_brain(&py);
    let b = bridge(&brain.url, 20);
    let id = b.ask("show me a dry run", "guide").unwrap();
    assert_eq!(finished(&b, id).state, TaskState::Done);
}

#[test]
fn stop_ends_a_running_task_as_esc_twice() {
    let Some(py) = python() else { return };
    let brain = silent_brain(&py);
    let b = bridge(&brain.url, 60);
    let id = b.ask("never finishes", "dry-run").unwrap();
    // Wait until the session is up (its first line), then stop.
    let end = Instant::now() + Duration::from_secs(20);
    while !b.tasks()[0].lines.iter().any(|l| l.starts_with("session ")) {
        assert!(Instant::now() < end, "session never started: {:?}", b.tasks());
        std::thread::sleep(Duration::from_millis(30));
    }
    assert_eq!(b.ask("second", "dry-run").unwrap_err().code, "busy");
    assert!(b.stop(id));
    let t = finished(&b, id);
    assert_eq!(t.state, TaskState::Stopped, "{t:?}");
    assert!(t.lines.iter().any(|l| l.contains("Esc pressed twice")), "{:?}", t.lines);
}

#[test]
fn the_launcher_starts_the_brain_on_loopback_and_stops_it_on_shutdown() {
    let Some(py) = python() else { return };
    let port = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let url = format!("ws://127.0.0.1:{port}/v1/session");
    let mut m = BrainManager::new(&url).unwrap();
    // The key store is read only because a brain is started, and only as environment.
    let keys = KeyStore::memory();
    keys.set("OPENAI_API_KEY", "<TEST_KEY_NOT_REAL>").unwrap();
    // The real `serve` needs the brain's package; cwd-independent via the venv python.
    let status = m.ensure(Some(std::path::Path::new(&py)), || keys.brain_env(), START_WAIT);
    assert_eq!(status, BrainStatus::Started, "{status:?}");
    assert_eq!(m.status(), BrainStatus::Started);
    m.shutdown();
    std::thread::sleep(Duration::from_millis(300));
    assert!(
        matches!(m.status(), BrainStatus::Disconnected { .. }),
        "brain stopped on quit"
    );
    let _ = std::io::stdout().flush();
}
