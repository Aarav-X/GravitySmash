use std::env;
use std::io::Write;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};

use freefall_client_core::backend::Overlay;
use freefall_client_core::draw::PlacedDraw;
use serde_json::{Value, json};

pub struct LinuxOverlay {
    script: PathBuf,
    child: Option<Child>,
    stdin: Option<ChildStdin>,
}

impl LinuxOverlay {
    pub fn locate() -> Option<PathBuf> {
        if let Some(path) = env::var_os("FREEFALL_OVERLAY").map(PathBuf::from)
            && path.is_file()
        {
            return Some(path);
        }
        let exe = env::current_exe().ok()?;
        for dir in exe.ancestors() {
            let candidate = dir.join("clients/linux/overlay/freefall_overlay.py");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        for dir in exe.ancestors() {
            let candidate = dir.join("share/freefall/freefall_overlay.py");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        None
    }

    pub fn new(script: PathBuf) -> Self {
        LinuxOverlay {
            script,
            child: None,
            stdin: None,
        }
    }

    fn spawn(&mut self) -> Result<(), String> {
        let mut cmd = Command::new("/usr/bin/python3");
        cmd.arg(&self.script);
        let preload = env::var("LD_PRELOAD").unwrap_or_default();
        let layer = "/usr/lib/libgtk4-layer-shell.so";
        if std::path::Path::new(layer).is_file() && !preload.contains("libgtk4-layer-shell") {
            let combined = if preload.is_empty() {
                layer.to_string()
            } else {
                format!("{layer}:{preload}")
            };
            cmd.env("LD_PRELOAD", combined);
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("overlay: cannot start {}: {e}", self.script.display()))?;
        let stdin = child.stdin.take().ok_or("overlay: no input pipe")?;
        self.child = Some(child);
        self.stdin = Some(stdin);
        Ok(())
    }

    fn send(&mut self, value: &Value) -> Result<(), String> {
        if self.child.is_none() {
            self.spawn()?;
        }
        let text = serde_json::to_string(value).map_err(|e| format!("overlay: {e}"))?;
        let stdin = self.stdin.as_mut().ok_or("overlay: no input pipe")?;
        stdin
            .write_all(text.as_bytes())
            .and_then(|_| stdin.write_all(b"\n"))
            .and_then(|_| stdin.flush())
            .map_err(|e| format!("overlay: {e}"))
    }
}

impl Overlay for LinuxOverlay {
    fn show_draw(&mut self, item: &PlacedDraw) -> Result<(), String> {
        self.send(&json!({
            "cmd": "draw",
            "id": item.id,
            "spec": item.spec,
            "placement": item.placement,
            "free_card": item.free_card.unwrap_or(false),
        }))
    }

    fn show_point(&mut self, x: f64, y: f64, label: Option<&str>, rect: Option<[f64; 4]>) -> Result<(), String> {
        self.send(&json!({
            "cmd": "point",
            "x": x,
            "y": y,
            "label": label.unwrap_or(""),
            "rect": rect,
        }))
    }

    fn erase(&mut self, ids: &[String]) -> Result<(), String> {
        if ids.is_empty() {
            return Ok(());
        }
        self.send(&json!({"cmd": "erase", "ids": ids}))
    }

    fn clear(&mut self) -> Result<(), String> {
        self.send(&json!({"cmd": "clear"}))
    }
}

impl Drop for LinuxOverlay {
    fn drop(&mut self) {
        self.stdin.take();
    }
}
