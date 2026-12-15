//! Push to talk: hold Ctrl+Space from any app.
//!
//! - Wayland: the GlobalShortcuts portal (GNOME 48+, KDE Plasma). The desktop
//!   asks the user once to allow the shortcut and may let them pick other keys.
//! - X11: a passive grab of Ctrl+Space on the root window (XGrabKey).
//! - Neither (Sway has no GlobalShortcuts portal): the popover's mic button,
//!   or a compositor key binding that runs `freefall-tray --talk-start` on
//!   press and `freefall-tray --talk-stop` on release.

use std::collections::HashMap;
use std::sync::mpsc::Sender;
use std::thread;
use std::time::Duration;

use zbus::blocking::{Connection, MessageIterator};
use zbus::message::Type as MessageType;
use zbus::zvariant::{ObjectPath, OwnedObjectPath, OwnedValue, Value};
use zbus::MatchRule;

use crate::msg::AppMsg;

pub const SHORTCUT_WORDS: &str = "Ctrl+Space";
pub const APP_ID: &str = "dev.freefall.Tray";

const DEST: &str = "org.freedesktop.portal.Desktop";
const PATH: &str = "/org/freedesktop/portal/desktop";
const SHORTCUTS: &str = "org.freedesktop.portal.GlobalShortcuts";
const REQUEST: &str = "org.freedesktop.portal.Request";

/// Start the push-to-talk listener for this session. Reports how it works
/// (or why it does not) as `AppMsg::PttStatus`.
pub fn start(tx: Sender<AppMsg>) {
    thread::Builder::new()
        .name("freefall-ptt".into())
        .spawn(move || {
            let wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
            let result = if wayland { portal(&tx) } else if std::env::var_os("DISPLAY").is_some() { x11(&tx) } else { Err("no display".into()) };
            if let Err(why) = result {
                let _ = tx.send(AppMsg::PttStatus { works: false, text: fallback_text(wayland, &why) });
            }
        })
        .ok();
}

pub fn fallback_text(wayland: bool, why: &str) -> String {
    if wayland {
        format!(
            "Hold-to-talk from any app is not available here ({why}). Use the mic button, or bind keys in your compositor \
             to run freefall-tray --talk-start (press) and freefall-tray --talk-stop (release)."
        )
    } else {
        format!("Hold-to-talk is not available ({why}). Use the mic button.")
    }
}

// ---------------------------------------------------------------- Wayland portal

fn request_path(sender: &str, token: &str) -> String {
    format!("{PATH}/request/{}/{token}", sender.trim_start_matches(':').replace('.', "_"))
}

fn subscribe(conn: &Connection, iface: &str, member: &str, path: Option<&str>) -> zbus::Result<MessageIterator> {
    let mut b = MatchRule::builder().msg_type(MessageType::Signal).interface(iface.to_string())?.member(member.to_string())?;
    if let Some(p) = path {
        b = b.path(p.to_string())?;
    }
    MessageIterator::for_match_rule(b.build(), conn, Some(32))
}

/// One portal request: subscribe to its Response, call, wait for the answer.
fn request(
    conn: &Connection,
    sender: &str,
    token: &str,
    what: &str,
    wait: Duration,
    call: impl FnOnce() -> zbus::Result<zbus::Message>,
) -> Result<HashMap<String, OwnedValue>, String> {
    let path = request_path(sender, token);
    let responses = subscribe(conn, REQUEST, "Response", Some(&path)).map_err(|e| format!("{what}: {e}"))?;
    call().map_err(|e| {
        let e = e.to_string();
        if e.contains("UnknownInterface") || e.contains("UnknownMethod") || e.contains("No such interface") {
            "the desktop has no GlobalShortcuts portal".to_string()
        } else {
            format!("{what}: {e}")
        }
    })?;
    let (tx, rx) = std::sync::mpsc::channel();
    thread::spawn(move || {
        let mut responses = responses;
        let _ = tx.send(responses.next());
    });
    let msg = match rx.recv_timeout(wait) {
        Ok(Some(Ok(m))) => m,
        Ok(Some(Err(e))) => return Err(format!("{what}: {e}")),
        _ => return Err(format!("{what}: no answer from the portal")),
    };
    let (code, results): (u32, HashMap<String, OwnedValue>) = msg.body().deserialize().map_err(|e| format!("{what}: {e}"))?;
    match code {
        0 => Ok(results),
        1 => Err("the shortcut was not allowed".into()),
        c => Err(format!("{what}: the portal ended the request (code {c})")),
    }
}

fn portal(tx: &Sender<AppMsg>) -> Result<(), String> {
    let conn = Connection::session().map_err(|e| format!("no session bus: {e}"))?;
    // Name this host app to the portal (xdg-desktop-portal 1.19+), so the
    // desktop shows "Freefall" in its dialog. Older portals do not have it.
    if let Err(e) = conn.call_method(Some(DEST), PATH, Some("org.freedesktop.host.portal.Registry"), "Register", &(APP_ID, HashMap::<&str, Value>::new())) {
        eprintln!("note: portal registry: {e}");
    }
    let sender = conn.unique_name().map(|n| n.to_string()).ok_or("no bus name")?;
    let pid = std::process::id();

    let token = format!("freefall_ptt_{pid}_1");
    let session_token = format!("freefall_ptt_{pid}");
    let created = request(&conn, &sender, &token, "GlobalShortcuts.CreateSession", Duration::from_secs(10), || {
        let opts: HashMap<&str, Value> =
            HashMap::from([("handle_token", Value::from(token.as_str())), ("session_handle_token", Value::from(session_token.as_str()))]);
        conn.call_method(Some(DEST), PATH, Some(SHORTCUTS), "CreateSession", &(opts,))
    })?;
    let session: OwnedObjectPath = created
        .get("session_handle")
        .and_then(|v| match &**v {
            Value::ObjectPath(p) => Some(p.clone().into()),
            Value::Str(s) => ObjectPath::try_from(s.as_str()).ok().map(|p| p.into()),
            _ => None,
        })
        .ok_or("GlobalShortcuts.CreateSession: no session handle")?;

    let token = format!("freefall_ptt_{pid}_2");
    // The user may take a while in the desktop's "allow shortcut" dialog.
    let bound = request(&conn, &sender, &token, "GlobalShortcuts.BindShortcuts", Duration::from_secs(300), || {
        let props: HashMap<&str, Value> =
            HashMap::from([("description", Value::from("Push to talk (hold)")), ("preferred_trigger", Value::from("CTRL+space"))]);
        let shortcuts = vec![("talk", props)];
        let opts: HashMap<&str, Value> = HashMap::from([("handle_token", Value::from(token.as_str()))]);
        conn.call_method(Some(DEST), PATH, Some(SHORTCUTS), "BindShortcuts", &(&session, shortcuts, "", opts))
    })?;
    let trigger = trigger_of(&bound).unwrap_or_else(|| SHORTCUT_WORDS.to_string());
    let _ = tx.send(AppMsg::PttStatus { works: true, text: format!("Hold {trigger} to talk from any app") });

    let activated = subscribe(&conn, SHORTCUTS, "Activated", None).map_err(|e| e.to_string())?;
    let deactivated = subscribe(&conn, SHORTCUTS, "Deactivated", None).map_err(|e| e.to_string())?;
    let session_str = session.as_str().to_string();
    let tx_up = tx.clone();
    let s_up = session_str.clone();
    thread::spawn(move || {
        for m in deactivated.flatten() {
            if let Ok((s, id, _t, _o)) = m.body().deserialize::<(OwnedObjectPath, String, u64, HashMap<String, OwnedValue>)>()
                && s.as_str() == s_up
                && id == "talk"
                && tx_up.send(AppMsg::Ptt(false)).is_err()
            {
                break;
            }
        }
    });
    for m in activated.flatten() {
        if let Ok((s, id, _t, _o)) = m.body().deserialize::<(OwnedObjectPath, String, u64, HashMap<String, OwnedValue>)>()
            && s.as_str() == session_str
            && id == "talk"
            && tx.send(AppMsg::Ptt(true)).is_err()
        {
            break;
        }
    }
    Ok(())
}

/// The trigger the desktop bound (`trigger_description`), if it says.
fn trigger_of(results: &HashMap<String, OwnedValue>) -> Option<String> {
    let Value::Array(list) = &**results.get("shortcuts")? else { return None };
    list.iter().find_map(|item| {
        let Value::Structure(s) = item else { return None };
        let fields = s.fields();
        let Some(Value::Dict(d)) = fields.get(1) else { return None };
        let key = Value::from("trigger_description");
        let v: Option<Value> = d.get(&key).ok().flatten();
        match v {
            Some(Value::Str(t)) if !t.is_empty() => Some(t.to_string()),
            Some(Value::Value(b)) => match &*b {
                Value::Str(t) if !t.is_empty() => Some(t.to_string()),
                _ => None,
            },
            _ => None,
        }
    })
}

// ---------------------------------------------------------------- X11 grab

fn x11(tx: &Sender<AppMsg>) -> Result<(), String> {
    use x11rb::connection::Connection as _;
    use x11rb::protocol::Event;
    use x11rb::protocol::xproto::{ConnectionExt as _, GrabMode, ModMask};

    let (conn, screen) = x11rb::connect(None).map_err(|e| format!("cannot open the X display: {e}"))?;
    let root = conn.setup().roots[screen].root;
    let (min, max) = (conn.setup().min_keycode, conn.setup().max_keycode);
    let map = conn
        .get_keyboard_mapping(min, max - min + 1)
        .map_err(|e| e.to_string())?
        .reply()
        .map_err(|e| e.to_string())?;
    const XK_SPACE: u32 = 0x20;
    let per = map.keysyms_per_keycode.max(1) as usize;
    let code = map
        .keysyms
        .chunks(per)
        .position(|syms| syms.first() == Some(&XK_SPACE))
        .map(|i| min + i as u8)
        .ok_or("no Space key in the keymap")?;
    // Ctrl+Space with and without Caps Lock and Num Lock (Mod2).
    for extra in [0u16, u16::from(ModMask::LOCK), u16::from(ModMask::M2), u16::from(ModMask::LOCK) | u16::from(ModMask::M2)] {
        let mods = ModMask::from(u16::from(ModMask::CONTROL) | extra);
        conn.grab_key(false, root, mods, code, GrabMode::ASYNC, GrabMode::ASYNC)
            .map_err(|e| e.to_string())?
            .check()
            .map_err(|_| "Ctrl+Space is already taken by another program".to_string())?;
    }
    conn.flush().map_err(|e| e.to_string())?;
    let _ = tx.send(AppMsg::PttStatus { works: true, text: format!("Hold {SHORTCUT_WORDS} to talk from any app") });

    let mut down = false;
    loop {
        let ev = conn.wait_for_event().map_err(|e| e.to_string())?;
        match ev {
            Event::KeyPress(k) if k.detail == code => {
                if !down {
                    down = true;
                    if tx.send(AppMsg::Ptt(true)).is_err() {
                        return Ok(());
                    }
                }
            }
            Event::KeyRelease(k) if k.detail == code => {
                // Auto-repeat sends release+press with the same time: skip those.
                thread::sleep(Duration::from_millis(30));
                if let Ok(Some(Event::KeyPress(p))) = conn.poll_for_event()
                    && p.detail == code
                    && p.time == k.time
                {
                    continue;
                }
                down = false;
                if tx.send(AppMsg::Ptt(false)).is_err() {
                    return Ok(());
                }
            }
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn request_paths_follow_the_portal_rule() {
        assert_eq!(request_path(":1.42", "t1"), "/org/freedesktop/portal/desktop/request/1_42/t1");
        assert!(fallback_text(true, "no portal").contains("--talk-start"));
    }
}
