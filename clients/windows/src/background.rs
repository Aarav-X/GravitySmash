//! Background mode for raw lines (click X Y, type, press): window messages
//! posted to the bound target only, pure. The user's pointer never moves and
//! nothing goes to the foreground app: each message is posted to a window
//! the real backend has checked belongs to the target instance (the window
//! under the point for mouse messages, the target's focused window for keys).
//!
//! Element lines (press #N, type #N, focus #N) do not come here: they go
//! through UI Automation patterns ([`crate::uia`]), which is the preferred
//! path. Posted messages do not change the keyboard state, so shortcuts with
//! modifiers (ctrl+s) are refused here: they need drive mode.

use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;

use crate::keys::{self, Vk};
use crate::uia::control;

/// Longest field or document read back through UI Automation after background
/// typing (#1155). Larger documents skip readback rather than copying megabytes
/// across COM or false-failing past the truncation point.
pub const MAX_READBACK_CHARS: usize = 65_536;
/// How long background typing waits for the target control's UIA text to
/// settle after posting messages, and the poll step within that window.
pub const READBACK_WAIT_MS: u64 = 300;
pub const READBACK_STEP_MS: u64 = 25;

pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_KEYUP: u32 = 0x0101;
pub const WM_CHAR: u32 = 0x0102;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const WM_RBUTTONDOWN: u32 = 0x0204;
pub const WM_RBUTTONUP: u32 = 0x0205;
pub const WM_MBUTTONDOWN: u32 = 0x0207;
pub const WM_MBUTTONUP: u32 = 0x0208;
pub const WM_MOUSEWHEEL: u32 = 0x020A;
pub const WM_MOUSEHWHEEL: u32 = 0x020E;
pub const MK_LBUTTON: usize = 0x0001;
pub const MK_RBUTTON: usize = 0x0002;
pub const MK_MBUTTON: usize = 0x0010;

/// One message to post. Mouse messages carry the global point; the backend
/// finds the window under it, checks its owner and converts to client
/// coordinates (wheel messages keep screen coordinates, as Windows does).
#[derive(Debug, Clone, PartialEq)]
pub enum Msg {
    Mouse { msg: u32, x: f64, y: f64, wparam: usize },
    Wheel { msg: u32, x: f64, y: f64, delta: i16 },
    Key { msg: u32, vk: u16 },
    Char { unit: u16 },
    Sleep { ms: u64 },
}

fn button_msgs(b: Button) -> (u32, u32, usize) {
    match b {
        Button::Left => (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
        Button::Right => (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON),
        Button::Middle => (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON),
    }
}

const MODIFIER_NAMES: [&str; 12] = [
    "cmd",
    "win",
    "rightcmd",
    "shift",
    "rightshift",
    "control",
    "ctrl",
    "rightcontrol",
    "option",
    "alt",
    "rightoption",
    "fn",
];

/// The messages for planned events. Mouse events need a point first (every
/// planned click starts with a move); modifier keys are refused.
pub fn messages(events: &[PlannedEvent]) -> Result<Vec<Msg>, String> {
    let mut out = Vec::new();
    let mut at: Option<(f64, f64)> = None;
    let mut buttons = 0usize;
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => at = Some((*x, *y)),
            PlannedEvent::MouseDown { button } | PlannedEvent::MouseUp { button } => {
                let (x, y) = at.ok_or("bad_command: no point for the click")?;
                let (down, up, mk) = button_msgs(*button);
                let msg = if matches!(e, PlannedEvent::MouseDown { .. }) {
                    buttons |= mk;
                    down
                } else {
                    buttons &= !mk;
                    up
                };
                out.push(Msg::Mouse {
                    msg,
                    x,
                    y,
                    wparam: buttons,
                });
            }
            PlannedEvent::Scroll { dx, dy } => {
                let (x, y) = at.ok_or("bad_command: no point for the scroll")?;
                // Same signs as drive mode's SendInput records (keys::records).
                for (msg, lines) in [(WM_MOUSEWHEEL, *dy), (WM_MOUSEHWHEEL, -*dx)] {
                    if lines == 0 {
                        continue;
                    }
                    let delta = lines * keys::WHEEL_DELTA;
                    let delta = i16::try_from(delta).map_err(|_| "scroll distance exceeds the Windows wheel range")?;
                    out.push(Msg::Wheel { msg, x, y, delta });
                }
            }
            PlannedEvent::KeyDown { key } | PlannedEvent::KeyUp { key } => {
                if MODIFIER_NAMES.contains(&key.to_ascii_lowercase().as_str()) {
                    return Err("bad_command: shortcuts with modifiers need drive mode on Windows".into());
                }
                let vk = match keys::virtual_key(key)? {
                    Vk::Code(vk) => vk,
                    Vk::NeedsLayout(c) => {
                        // A punctuation key in background: its character, typed.
                        if matches!(e, PlannedEvent::KeyDown { .. }) {
                            out.extend(
                                keys::utf16_units(&c.to_string())
                                    .into_iter()
                                    .map(|unit| Msg::Char { unit }),
                            );
                        }
                        continue;
                    }
                };
                let msg = if matches!(e, PlannedEvent::KeyDown { .. }) {
                    WM_KEYDOWN
                } else {
                    WM_KEYUP
                };
                out.push(Msg::Key { msg, vk });
            }
            PlannedEvent::Unicode { text } => {
                for piece in keys::typed(text) {
                    match piece {
                        keys::Typed::Key(vk) => {
                            out.push(Msg::Key { msg: WM_KEYDOWN, vk });
                            out.push(Msg::Key { msg: WM_KEYUP, vk });
                        }
                        keys::Typed::Unit(unit) => out.push(Msg::Char { unit }),
                    }
                }
            }
            PlannedEvent::Sleep { ms } => out.push(Msg::Sleep { ms: *ms }),
        }
    }
    Ok(out)
}

/// lParam of a WM_KEYDOWN or WM_KEYUP: repeat count 1, the scan code, and
/// for key up the previous-state and transition bits.
pub fn key_lparam(msg: u32, scan: u32, extended: bool) -> isize {
    let mut l = 1u32 | ((scan & 0xFF) << 16);
    if extended {
        l |= 1 << 24;
    }
    if msg == WM_KEYUP {
        l |= (1 << 30) | (1 << 31);
    }
    l as i32 as isize
}

/// lParam with a point: x in the low word, y in the high word, both signed.
pub fn point_lparam(x: i32, y: i32) -> isize {
    (((y as u16 as u32) << 16) | (x as u16 as u32)) as i32 as isize
}

/// The target control's text before background typing (#1155), read only when
/// UI Automation exposes a non-password text control.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FieldSnapshot {
    pub text: String,
    /// Selected text before typing when UIA TextPattern reports one selection
    /// range (`Some("")` = caret with no selection, `None` = unknown, as on
    /// ValuePattern-only controls).
    pub selection: Option<String>,
}

/// Control types whose text can be read back to verify background typing:
/// plain edits, editable combo boxes and documents (such as Windows 11 Notepad).
pub fn reads_back_control(control_type: i32) -> bool {
    matches!(control_type, control::EDIT | control::COMBO_BOX | control::DOCUMENT)
}

/// True when the planned batch contains any non-empty `Unicode` text typing.
pub fn has_unicode_text(events: &[PlannedEvent]) -> bool {
    events
        .iter()
        .any(|e| matches!(e, PlannedEvent::Unicode { text } if !text.is_empty()))
}

/// The literal text a background typing batch is expected to insert when
/// readback applies, or `None` to skip verification. Skips mixed pointer/key
/// batches (which can move focus or edit selection), control characters
/// (`\n`, `\r`, `\t`, etc. can submit a form or move focus), and strings past
/// `MAX_READBACK_CHARS`.
pub fn readback_target(events: &[PlannedEvent]) -> Option<String> {
    let mut expected = String::new();
    for e in events {
        match e {
            PlannedEvent::Unicode { text } => expected.push_str(text),
            PlannedEvent::Sleep { .. } => {}
            _ => return None,
        }
    }
    if expected.is_empty() || expected.chars().any(char::is_control) || expected.chars().count() > MAX_READBACK_CHARS {
        return None;
    }
    Some(expected)
}

pub fn normalize_newlines(s: &str) -> String {
    s.replace("\r\n", "\n").replace('\r', "\n")
}

/// True when `before` and `after` represent the same text (after normalizing
/// Windows CR/CRLF line endings), used to decide whether `WM_CHAR` left a
/// field untouched before attempting a safe `ValuePattern::SetValue` fallback.
pub fn is_unchanged(before: &str, after: &str) -> bool {
    normalize_newlines(before) == normalize_newlines(after)
}

fn common_prefix_bytes(a: &str, b: &str) -> usize {
    let mut n = 0;
    for (ca, cb) in a.chars().zip(b.chars()) {
        if ca != cb {
            break;
        }
        n += ca.len_utf8();
    }
    n
}

fn common_suffix_bytes(a: &str, b: &str) -> usize {
    let mut n = 0;
    for (ca, cb) in a.chars().rev().zip(b.chars().rev()) {
        if ca != cb {
            break;
        }
        n += ca.len_utf8();
    }
    n
}

/// Whether `after` equals `before` with `expected` inserted at the caret (or
/// replacing the pre-existing selection). Catches silent `PostMessageW` drops
/// when a control ignores background `WM_CHAR` (#1155).
pub fn typed_text_arrived(before: &FieldSnapshot, after: &str, expected: &str) -> bool {
    if expected.is_empty() {
        return true;
    }
    let before_text = normalize_newlines(&before.text);
    let after_text = normalize_newlines(after);
    let p = common_prefix_bytes(&before_text, &after_text);
    let s = common_suffix_bytes(&before_text, &after_text);

    let (deleted, required_sel) = match before.selection.as_deref() {
        Some(raw_sel) => {
            let sel = normalize_newlines(raw_sel);
            if after_text.len() + sel.len() != before_text.len() + expected.len() {
                return false;
            }
            (sel.len(), Some(sel))
        }
        None => {
            if after_text == before_text
                || after_text.len() < expected.len()
                || after_text.len() > before_text.len() + expected.len()
            {
                return false;
            }
            (before_text.len() + expected.len() - after_text.len(), None)
        }
    };

    let lo = before_text.len().saturating_sub(s + deleted);
    let hi = p
        .min(before_text.len().saturating_sub(deleted))
        .min(after_text.len().saturating_sub(expected.len()));
    let mut pos = lo;
    while pos <= hi {
        let Some(rel) = after_text[pos..hi + expected.len()].find(expected) else {
            return false;
        };
        let i = pos + rel;
        let ok = after_text.is_char_boundary(i)
            && after_text.is_char_boundary(i + expected.len())
            && match required_sel.as_deref() {
                Some("") => before_text.is_char_boundary(i),
                Some(sel) => before_text.get(i..i + sel.len()) == Some(sel),
                None => before_text.is_char_boundary(i) && before_text.is_char_boundary(i + deleted),
            };
        if ok {
            return true;
        }
        let step = after_text[i..].chars().next().map_or(1, char::len_utf8);
        pos = i + step;
    }
    false
}

/// Poll the target control's text after background typing until `expected` has
/// arrived or `READBACK_WAIT_MS` passes (#1155). Returns `Ok(())` immediately
/// when `read_after` yields `None` (the control is a password field, disappeared,
/// or UIA cannot inspect it). Error messages never include field or typed text.
pub fn verify_typed(
    before: &FieldSnapshot,
    expected: &str,
    read_after: &mut dyn FnMut() -> Option<String>,
    sleep: &mut dyn FnMut(u64),
) -> Result<(), String> {
    let mut waited = 0u64;
    loop {
        let Some(after) = read_after() else {
            return Ok(());
        };
        if typed_text_arrived(before, &after, expected) {
            return Ok(());
        }
        if waited >= READBACK_WAIT_MS {
            return Err("type_not_delivered: typed text did not arrive in the target control".into());
        }
        let step = READBACK_STEP_MS.min(READBACK_WAIT_MS - waited);
        sleep(step);
        waited += step;
    }
}

/// Build the full value for a `ValuePattern::SetValue` fallback when background
/// `WM_CHAR` left the control completely unchanged (#1155). Allowed only when
/// the field is empty or `TextPattern` verified an empty selection at the end
/// of the document, so existing text is never overwritten or shifted.
pub fn value_fallback_text(
    current_value: &str,
    expected: &str,
    caret_at_end: bool,
    strip_trailing_cr: bool,
) -> Option<String> {
    let base = if strip_trailing_cr {
        current_value.strip_suffix('\r').unwrap_or(current_value)
    } else {
        current_value
    };
    if base.is_empty() {
        return Some(expected.to_string());
    }
    if caret_at_end {
        return Some(format!("{base}{expected}"));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_click_is_down_and_up_at_the_planned_point() {
        let ev = [
            PlannedEvent::MouseMove { x: 120.5, y: 40.5 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Left },
        ];
        assert_eq!(
            messages(&ev).unwrap(),
            vec![
                Msg::Mouse {
                    msg: WM_LBUTTONDOWN,
                    x: 120.5,
                    y: 40.5,
                    wparam: MK_LBUTTON
                },
                Msg::Mouse {
                    msg: WM_LBUTTONUP,
                    x: 120.5,
                    y: 40.5,
                    wparam: 0
                },
            ]
        );
        assert!(
            messages(&[PlannedEvent::MouseDown { button: Button::Left }]).is_err(),
            "no point"
        );
    }

    #[test]
    fn text_is_chars_and_named_keys_are_key_messages() {
        let ev = [
            PlannedEvent::Unicode { text: "é😀".into() },
            PlannedEvent::KeyDown { key: "return".into() },
            PlannedEvent::KeyUp { key: "return".into() },
            PlannedEvent::KeyDown { key: ";".into() },
            PlannedEvent::KeyUp { key: ";".into() },
        ];
        let m = messages(&ev).unwrap();
        assert_eq!(m.len(), 3 + 2 + 1);
        assert_eq!(
            m[3],
            Msg::Key {
                msg: WM_KEYDOWN,
                vk: 0x0D
            }
        );
        assert_eq!(m[5], Msg::Char { unit: ';' as u16 });
    }

    #[test]
    fn modifier_shortcuts_are_refused_in_background() {
        let ev = [
            PlannedEvent::KeyDown { key: "control".into() },
            PlannedEvent::KeyDown { key: "s".into() },
        ];
        assert!(messages(&ev).unwrap_err().contains("drive mode"));
    }

    #[test]
    fn wheel_deltas_match_drive_mode() {
        let ev = [
            PlannedEvent::MouseMove { x: 1.0, y: 2.0 },
            PlannedEvent::Scroll { dx: 1, dy: -2 },
        ];
        assert_eq!(
            messages(&ev).unwrap(),
            vec![
                Msg::Wheel {
                    msg: WM_MOUSEWHEEL,
                    x: 1.0,
                    y: 2.0,
                    delta: -240
                },
                Msg::Wheel {
                    msg: WM_MOUSEHWHEEL,
                    x: 1.0,
                    y: 2.0,
                    delta: -120
                },
            ]
        );
        // The same numbers drive mode sends through SendInput.
        let drive = keys::records(&ev, [0, 0, 100, 100]).unwrap();
        assert_eq!(
            drive[1],
            keys::Record::Mouse {
                dx: 0,
                dy: 0,
                data: -240,
                flags: keys::MOUSEEVENTF_WHEEL
            }
        );
        assert_eq!(
            drive[2],
            keys::Record::Mouse {
                dx: 0,
                dy: 0,
                data: -120,
                flags: keys::MOUSEEVENTF_HWHEEL
            }
        );
    }

    #[test]
    fn lparams_pack_like_win32() {
        assert_eq!(point_lparam(10, 20), 0x0014_000A);
        assert_eq!(point_lparam(-1, 0), 0x0000_FFFF);
        assert_eq!(key_lparam(WM_KEYDOWN, 0x1C, false), 0x001C_0001);
        assert_eq!(key_lparam(WM_KEYUP, 0x1C, false) as u32, 0xC01C_0001);
    }

    #[test]
    fn unicode_newlines_and_tabs_emit_key_messages() {
        let got = messages(&[PlannedEvent::Unicode {
            text: "a\r\nb\tc".into(),
        }])
        .unwrap();
        let key = |msg, vk| Msg::Key { msg, vk };
        assert_eq!(
            got,
            vec![
                Msg::Char { unit: b'a' as u16 },
                key(WM_KEYDOWN, keys::VK_RETURN),
                key(WM_KEYUP, keys::VK_RETURN),
                Msg::Char { unit: b'b' as u16 },
                key(WM_KEYDOWN, keys::VK_TAB),
                key(WM_KEYUP, keys::VK_TAB),
                Msg::Char { unit: b'c' as u16 },
            ]
        );
    }

    #[test]
    fn readback_target_filters_pure_text_batches() {
        assert_eq!(
            readback_target(&[PlannedEvent::Unicode { text: "Hello".into() }]).as_deref(),
            Some("Hello")
        );
        assert_eq!(
            readback_target(&[
                PlannedEvent::Unicode { text: "ab".into() },
                PlannedEvent::Sleep { ms: 5 },
                PlannedEvent::Unicode { text: "cd".into() },
            ])
            .as_deref(),
            Some("abcd")
        );
        assert!(has_unicode_text(&[PlannedEvent::Unicode { text: "hi\n".into() }]));
        assert!(!has_unicode_text(&[PlannedEvent::KeyDown { key: "a".into() }]));
        assert_eq!(readback_target(&[PlannedEvent::Unicode { text: "hi\n".into() }]), None);
        assert_eq!(
            readback_target(&[
                PlannedEvent::MouseMove { x: 1.0, y: 2.0 },
                PlannedEvent::Unicode { text: "hi".into() },
            ]),
            None
        );
        assert_eq!(
            readback_target(&[PlannedEvent::Unicode {
                text: "x".repeat(MAX_READBACK_CHARS + 1),
            }]),
            None
        );
        assert!(reads_back_control(control::EDIT));
        assert!(reads_back_control(control::COMBO_BOX));
        assert!(reads_back_control(control::DOCUMENT));
        assert!(!reads_back_control(control::WINDOW));
    }

    #[test]
    fn typed_text_arrived_and_verify_typed_catch_silent_drops() {
        let snap = |text: &str, sel: Option<&str>| FieldSnapshot {
            text: text.into(),
            selection: sel.map(str::to_string),
        };
        assert!(typed_text_arrived(&snap("", Some("")), "Hello", "Hello"));
        assert!(typed_text_arrived(&snap("\r", Some("")), "Hello\r", "Hello"));
        assert!(typed_text_arrived(&snap("ab", Some("")), "a😀b", "😀"));
        assert!(typed_text_arrived(&snap("abcdef", Some("cd")), "abXYef", "XY"));
        assert!(!typed_text_arrived(&snap("\r", Some("")), "\r", "Hello"));
        assert!(!typed_text_arrived(&snap("", None), "", "Hello"));
        assert!(!typed_text_arrived(&snap("Hello", None), "Hello", "Hello"));

        let mut sleeps = Vec::new();
        let err = verify_typed(&snap("", None), "secret-text", &mut || Some("".into()), &mut |ms| {
            sleeps.push(ms)
        })
        .unwrap_err();
        assert_eq!(sleeps.iter().sum::<u64>(), READBACK_WAIT_MS);
        assert!(err.starts_with("type_not_delivered: "), "{err}");
        assert!(!err.contains("secret-text"), "never leak typed text: {err}");

        let mut polls = vec![Some("".into()), Some("Hello".into())].into_iter();
        let mut sleeps = Vec::new();
        assert!(
            verify_typed(&snap("", None), "Hello", &mut || polls.next().flatten(), &mut |ms| {
                sleeps.push(ms)
            })
            .is_ok()
        );
        assert_eq!(sleeps, vec![READBACK_STEP_MS]);

        // Unreadable control (e.g. password field skipped): does not false-fail.
        assert!(verify_typed(&snap("", None), "Hello", &mut || None, &mut |_| {}).is_ok());
    }

    #[test]
    fn value_fallback_text_never_clobbers_middle_edits() {
        assert_eq!(value_fallback_text("", "Hello", false, false).as_deref(), Some("Hello"));
        assert_eq!(value_fallback_text("\r", "Hello", true, true).as_deref(), Some("Hello"));
        assert_eq!(
            value_fallback_text("abc\r", "Hello", true, true).as_deref(),
            Some("abcHello")
        );
        assert_eq!(
            value_fallback_text("abc\r\n", "Hello", true, false).as_deref(),
            Some("abc\r\nHello")
        );
        assert_eq!(value_fallback_text("abc", "Hello", false, false), None);
    }
}
