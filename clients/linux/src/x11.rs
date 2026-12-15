//! Local X11 diagnostics. EWMH properties are client claims, not proof of
//! ownership. Never use this list alone to authorize capture or input.

use crate::display::{self, DisplayServer};
use crate::proc::ProcProbe;
use freefall_client_core::privacy::{ProcessProbe, TargetBinding};
use std::process::Command;

fn property(window: Option<u32>, atom: &str) -> Result<String, String> {
    let mut cmd = Command::new("xprop");
    match window {
        Some(id) => cmd.args(["-id", &format!("0x{id:x}")]),
        None => cmd.arg("-root"),
    };
    // Keep the property type, but request unsigned decimal values for both
    // WINDOW and CARDINAL. Never request titles or other window contents.
    let output = cmd
        .env("LC_ALL", "C")
        .args(["-f", atom, "32c", " = $0+\\n", atom])
        .output()
        .map_err(|e| format!("cannot run xprop: {e}"))?;
    if !output.status.success() {
        return Err(format!("cannot read {atom} with xprop; check DISPLAY and X11 access"));
    }
    String::from_utf8(output.stdout).map_err(|_| format!("invalid {atom} response"))
}

fn window_ids(reply: &str) -> Result<Vec<u32>, String> {
    let values = reply.trim().strip_prefix("_NET_CLIENT_LIST(WINDOW) =")
        .ok_or("X11 window manager did not provide _NET_CLIENT_LIST")?.trim();
    if values.is_empty() {
        return Ok(Vec::new());
    }
    let mut ids = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for value in values.split(',') {
        let id = value.trim().parse::<u32>().ok().filter(|&n| n != 0)
            .ok_or("invalid X11 window ID")?;
        if seen.insert(id) {
            ids.push(id);
        }
    }
    Ok(ids)
}

fn binding(reply: &str, probe: &dyn ProcessProbe) -> Option<TargetBinding> {
    let pid = reply.trim().strip_prefix("_NET_WM_PID(CARDINAL) =")?.trim().parse().ok()?;
    if pid == 0 {
        return None;
    }
    Some(TargetBinding { pid, start_time: probe.start_time(pid)? })
}

/// An explicit diagnostic only. Wayland's DISPLAY may expose just XWayland.
pub fn windows() -> Result<(), String> {
    if !cfg!(target_os = "linux") {
        return Err("window discovery requires Linux".into());
    }
    match display::detect(&|key| std::env::var(key).ok()) {
        DisplayServer::Wayland => return Err("Wayland session: XWayland cannot list native Wayland windows".into()),
        DisplayServer::None => return Err("no graphical session".into()),
        DisplayServer::X11 => {}
    }
    let ids = window_ids(&property(None, "_NET_CLIENT_LIST")?)?;
    println!("WINDOW\tPID\tSTART_TICKS");
    let mut skipped = 0;
    for id in ids {
        // A window or process can disappear between the two queries.
        let owner = property(Some(id), "_NET_WM_PID").ok().and_then(|s| binding(&s, &ProcProbe));
        if let Some(owner) = owner {
            println!("0x{id:x}\t{}\t{}", owner.pid, owner.start_time);
        } else {
            skipped += 1;
        }
    }
    if skipped > 0 {
        eprintln!("Skipped {skipped} windows without a readable process identity");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Processes;

    impl ProcessProbe for Processes {
        fn start_time(&self, pid: u32) -> Option<u64> {
            (pid == 42).then_some(123456)
        }
    }

    #[test]
    fn preserves_order_and_deduplicates_windows() {
        assert_eq!(window_ids("_NET_CLIENT_LIST(WINDOW) = 9, 3, 9\n").unwrap(), [9, 3]);
        assert!(window_ids("_NET_CLIENT_LIST(WINDOW) = \n").unwrap().is_empty());
    }

    #[test]
    fn missing_or_malformed_list_is_not_an_empty_desktop() {
        for reply in ["not found", "_NET_CLIENT_LIST(CARDINAL) = 1",
                      "_NET_CLIENT_LIST(WINDOW) = 1, bad", "_NET_CLIENT_LIST(WINDOW) = 0"] {
            assert!(window_ids(reply).is_err());
        }
    }

    #[test]
    fn requires_one_pid_and_a_live_process() {
        assert_eq!(binding("_NET_WM_PID(CARDINAL) = 42\n", &Processes),
                   Some(TargetBinding { pid: 42, start_time: 123456 }));
        for value in ["0", "-1", "42, 43", "43", "4294967296"] {
            assert!(binding(&format!("_NET_WM_PID(CARDINAL) = {value}"), &Processes).is_none());
        }
        assert!(binding("_NET_WM_PID(STRING) = 42", &Processes).is_none());
    }
}
