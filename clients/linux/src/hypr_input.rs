use std::env;
use std::process::{Command, Stdio};
use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

use crate::input::ElementsOnly;
use crate::keysyms;

pub fn available() -> bool {
    if env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_none() {
        return false;
    }
    Command::new("hyprctl")
        .arg("version")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .is_ok_and(|s| s.success())
}

#[derive(Debug, Clone, PartialEq)]
pub struct Monitor {
    pub name: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
    pub scale: f64,
}

impl Monitor {
    pub fn logical_bounds(&self) -> [f64; 4] {
        let scale = if self.scale > 0.0 { self.scale } else { 1.0 };
        [
            self.x,
            self.y,
            (self.width / scale).round().max(1.0),
            (self.height / scale).round().max(1.0),
        ]
    }
}

pub fn parse_monitors(text: &str) -> Option<Vec<Monitor>> {
    let value: serde_json::Value = serde_json::from_str(text).ok()?;
    let items = value.as_array()?;
    let mut out = Vec::new();
    for item in items {
        if item.get("disabled").and_then(serde_json::Value::as_bool) == Some(true) {
            continue;
        }
        let name = item.get("name").and_then(serde_json::Value::as_str)?.to_string();
        let num = |key: &str| item.get(key).and_then(serde_json::Value::as_f64);
        let (Some(x), Some(y), Some(width), Some(height), Some(scale)) =
            (num("x"), num("y"), num("width"), num("height"), num("scale"))
        else {
            continue;
        };
        out.push(Monitor {
            name,
            x,
            y,
            width,
            height,
            scale,
        });
    }
    (!out.is_empty()).then_some(out)
}

pub fn monitors() -> Option<Vec<Monitor>> {
    if env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_none() {
        return None;
    }
    let output = Command::new("hyprctl")
        .args(["monitors", "-j"])
        .stdin(Stdio::null())
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    parse_monitors(&String::from_utf8_lossy(&output.stdout))
}

pub fn keycode(sym: u32) -> Option<u32> {
    let code = match sym {
        0x61 => 30,
        0x62 => 48,
        0x63 => 46,
        0x64 => 32,
        0x65 => 18,
        0x66 => 33,
        0x67 => 34,
        0x68 => 35,
        0x69 => 23,
        0x6a => 36,
        0x6b => 37,
        0x6c => 38,
        0x6d => 50,
        0x6e => 49,
        0x6f => 24,
        0x70 => 25,
        0x71 => 16,
        0x72 => 19,
        0x73 => 31,
        0x74 => 20,
        0x75 => 22,
        0x76 => 47,
        0x77 => 17,
        0x78 => 45,
        0x79 => 21,
        0x7a => 44,
        0x31 => 2,
        0x32 => 3,
        0x33 => 4,
        0x34 => 5,
        0x35 => 6,
        0x36 => 7,
        0x37 => 8,
        0x38 => 9,
        0x39 => 10,
        0x30 => 11,
        0x2d => 12,
        0x3d => 13,
        0x5b => 26,
        0x5d => 27,
        0x5c => 43,
        0x3b => 39,
        0x27 => 40,
        0x60 => 41,
        0x2c => 51,
        0x2e => 52,
        0x2f => 53,
        0x20 => 57,
        0xff08 => 14,
        0xff09 => 15,
        0xff0d => 28,
        0xff1b => 1,
        0xff50 => 102,
        0xff51 => 105,
        0xff52 => 103,
        0xff53 => 106,
        0xff54 => 108,
        0xff55 => 104,
        0xff56 => 109,
        0xff57 => 107,
        0xff63 => 110,
        0xffe1 => 42,
        0xffe2 => 54,
        0xffe3 => 29,
        0xffe4 => 97,
        0xffe5 => 58,
        0xffe9 => 56,
        0xffea => 100,
        0xffeb => 125,
        0xffec => 126,
        0xffff => 111,
        0x1008ff11 => 114,
        0x1008ff12 => 113,
        0x1008ff13 => 115,
        0xffbe..=0xffc9 => {
            let n = sym - 0xffbe;
            if n < 10 { 59 + n } else { 87 + (n - 10) }
        }
        _ => return None,
    };
    Some(code)
}
fn ydotool_cmd(args: &[&str]) -> Command {
    let mut cmd = Command::new("ydotool");
    cmd.args(args);
    if env::var_os("YDOTOOL_SOCKET").is_none()
        && let Some(runtime) = env::var_os("XDG_RUNTIME_DIR")
    {
        let socket = std::path::PathBuf::from(runtime).join(".ydotool_socket");
        if socket.exists() {
            cmd.env("YDOTOOL_SOCKET", socket);
        }
    }
    cmd
}

fn run_cmd(mut cmd: Command, label: &str) -> Result<(), String> {
    let output = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| format!("drive input: cannot run {label}: {e}"))?;
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let text = if stderr.is_empty() { stdout } else { stderr };
    if !output.status.success() || text.to_ascii_lowercase().starts_with("error:") || text.contains("error: ") {
        let detail = if text.is_empty() {
            format!("exit {}", output.status.code().unwrap_or(-1))
        } else {
            text
        };
        return Err(format!("drive input: {label}: {detail}"));
    }
    Ok(())
}

fn move_pointer(x: f64, y: f64) -> Result<(), String> {
    let (x, y) = (x.round(), y.round());
    let code = format!("hl.dispatch(hl.dsp.cursor.move({{x={x:.0}, y={y:.0}}}))");
    let mut cmd = Command::new("hyprctl");
    cmd.args(["eval", &code]);
    run_cmd(cmd, "hyprctl")
}

fn ydotool(args: &[&str]) -> Result<(), String> {
    run_cmd(ydotool_cmd(args), "ydotool")
}

fn type_text(text: &str) -> Result<(), String> {
    for (i, part) in text.split('\n').enumerate() {
        if i > 0 {
            let mut cmd = Command::new("wtype");
            cmd.args(["-k", "Return"]);
            run_cmd(cmd, "wtype")?;
        }
        if !part.is_empty() {
            let mut cmd = Command::new("wtype");
            cmd.args(["--", part]);
            run_cmd(cmd, "wtype")?;
        }
    }
    Ok(())
}

fn button_code(button: Button, press: bool) -> &'static str {
    match (button, press) {
        (Button::Left, true) => "0x40",
        (Button::Left, false) => "0x80",
        (Button::Right, true) => "0x41",
        (Button::Right, false) => "0x81",
        (Button::Middle, true) => "0x42",
        (Button::Middle, false) => "0x82",
    }
}

#[derive(Default)]
pub struct HyprInput {
    held: Held,
}

impl HyprInput {
    pub fn new() -> Result<Self, String> {
        if !available() {
            return Err("drive mode needs Hyprland and hyprctl".into());
        }
        Ok(HyprInput::default())
    }

    fn send(&mut self, event: &PlannedEvent) -> Result<(), String> {
        match event {
            PlannedEvent::MouseMove { x, y } => move_pointer(*x, *y)?,
            PlannedEvent::MouseDown { button } => ydotool(&["click", button_code(*button, true)])?,
            PlannedEvent::MouseUp { button } => ydotool(&["click", button_code(*button, false)])?,
            PlannedEvent::Scroll { dx, dy } => {
                if *dx != 0 || *dy != 0 {
                    let x = (*dx).clamp(-100, 100).to_string();
                    let y = (*dy).clamp(-100, 100).to_string();
                    ydotool(&["mousemove", "--wheel", "--", &x, &y])?;
                }
            }
            PlannedEvent::KeyDown { key } => {
                let sym = keysyms::keysym(key)?;
                let code = keycode(sym).ok_or_else(|| format!("drive input: unsupported key {key}"))?;
                ydotool(&["key", &format!("{code}:1")])?;
            }
            PlannedEvent::KeyUp { key } => {
                let sym = keysyms::keysym(key)?;
                let code = keycode(sym).ok_or_else(|| format!("drive input: unsupported key {key}"))?;
                ydotool(&["key", &format!("{code}:0")])?;
            }
            PlannedEvent::Unicode { text } => type_text(text)?,
            PlannedEvent::Sleep { ms } => std::thread::sleep(Duration::from_millis(*ms)),
        }
        Ok(())
    }

    fn release_events(&mut self, events: Vec<PlannedEvent>) -> Result<Vec<String>, String> {
        let names = self.held.names();
        let mut first_error = None;
        for event in events {
            if let Err(e) = self.send(&event)
                && first_error.is_none()
            {
                first_error = Some(e);
            }
        }
        self.held.clear();
        match first_error {
            Some(e) => Err(e),
            None => Ok(names),
        }
    }
}

impl Input for HyprInput {
    fn name(&self) -> &'static str {
        "hyprland-input"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return ElementsOnly.post(events, mode, target);
        }
        for event in events {
            if let Err(e) = self.send(event) {
                let _ = self.release_events(self.held.let_go_events());
                return Err(e);
            }
            self.held.apply(event);
        }
        Ok("hyprland-input")
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let events = self.held.release_events();
        self.release_events(events)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        let events = self.held.let_go_events();
        self.release_events(events)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_hyprland_monitors_and_logical_bounds() {
        let monitors = parse_monitors(
            r#"[{"name":"eDP-1","x":0,"y":0,"width":1920,"height":1080,"scale":1.5,"disabled":false},
                {"name":"HDMI-A-1","x":1280,"y":0,"width":2560,"height":1440,"scale":2.0,"disabled":false},
                {"name":"DP-1","x":0,"y":0,"width":3840,"height":2160,"scale":1.0,"disabled":true}]"#,
        )
        .unwrap();
        assert_eq!(monitors.len(), 2);
        assert_eq!(monitors[0].logical_bounds(), [0.0, 0.0, 1280.0, 720.0]);
        assert_eq!(monitors[1].logical_bounds(), [1280.0, 0.0, 1280.0, 720.0]);
        assert!(parse_monitors("not json").is_none());
    }

    #[test]
    fn maps_keysyms_to_evdev_codes() {
        assert_eq!(keycode(keysyms::keysym("a").unwrap()), Some(30));
        assert_eq!(keycode(keysyms::keysym("return").unwrap()), Some(28));
        assert_eq!(keycode(keysyms::keysym("ctrl").unwrap()), Some(29));
        assert_eq!(keycode(keysyms::keysym("f12").unwrap()), Some(88));
        assert_eq!(keycode(keysyms::keysym("/").unwrap()), Some(53));
        assert_eq!(button_code(Button::Left, true), "0x40");
        assert_eq!(button_code(Button::Right, false), "0x81");
    }
}
