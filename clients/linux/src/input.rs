//! Planned events to Linux input operations, and the background-mode rule.
//!
//! Background mode never touches the pointer or the keyboard: on Linux it
//! acts only through AT-SPI on the bound target's elements (`press #N`,
//! `type #N`, `focus #N`), so coordinate input is refused there. Drive mode
//! posts system input through XTest (X11) or the RemoteDesktop portal
//! (Wayland); both use the operations below.

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

use crate::keysyms;

#[derive(Debug, Clone, PartialEq)]
pub enum Op {
    /// Absolute pointer position in global points (X11 root pixels).
    Motion {
        x: f64,
        y: f64,
    },
    Button {
        button: Button,
        press: bool,
    },
    /// X button 4 to 7, `count` clicks.
    Scroll {
        x_button: u8,
        count: u32,
    },
    Key {
        keysym: u32,
        press: bool,
    },
    Sleep {
        ms: u64,
    },
}

pub fn ops(events: &[PlannedEvent]) -> Result<Vec<Op>, String> {
    let mut out = Vec::new();
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => out.push(Op::Motion { x: *x, y: *y }),
            PlannedEvent::MouseDown { button } => out.push(Op::Button {
                button: *button,
                press: true,
            }),
            PlannedEvent::MouseUp { button } => out.push(Op::Button {
                button: *button,
                press: false,
            }),
            PlannedEvent::Scroll { dx, dy } => {
                for (b, n) in keysyms::scroll_buttons(*dx, *dy) {
                    out.push(Op::Scroll { x_button: b, count: n });
                }
            }
            PlannedEvent::KeyDown { key } => out.push(Op::Key {
                keysym: keysyms::keysym(key)?,
                press: true,
            }),
            PlannedEvent::KeyUp { key } => out.push(Op::Key {
                keysym: keysyms::keysym(key)?,
                press: false,
            }),
            PlannedEvent::Unicode { text } => {
                for c in text.chars() {
                    let keysym = keysyms::char_keysym(c).ok_or("bad_command: control character in text")?;
                    out.push(Op::Key { keysym, press: true });
                    out.push(Op::Key { keysym, press: false });
                }
            }
            PlannedEvent::Sleep { ms } => out.push(Op::Sleep { ms: *ms }),
        }
    }
    Ok(out)
}

/// Dispatch drive-mode events while tracking held keys and buttons. If any
/// event fails mid-batch, releases everything already held before returning
/// the error.
pub fn drive_post(
    held: &mut Held,
    events: &[PlannedEvent],
    mut send: impl FnMut(&PlannedEvent) -> Result<(), String>,
) -> Result<&'static str, String> {
    for event in events {
        if let Err(err) = send(event) {
            let _ = release_with(held, Held::let_go_events, &mut send);
            return Err(err);
        }
        held.apply(event);
    }
    Ok("hid-events")
}

/// Release everything in `held` using `events_for` (`release_events` or
/// `let_go_events`). Always clears `held` so a failing backend does not retry
/// the same release repeatedly.
pub fn release_with(
    held: &mut Held,
    events_for: fn(&Held) -> Vec<PlannedEvent>,
    mut send: impl FnMut(&PlannedEvent) -> Result<(), String>,
) -> Result<Vec<String>, String> {
    if held.is_empty() {
        return Ok(Vec::new());
    }
    let names = held.names();
    let events = events_for(held);
    held.clear();
    let mut first_err = None;
    for event in &events {
        if let Err(err) = send(event)
            && first_err.is_none()
        {
            first_err = Some(err);
        }
    }
    match first_err {
        Some(err) => Err(err),
        None => Ok(names),
    }
}

pub const BACKGROUND_REFUSAL: &str = "bad_command: background mode on Linux acts on elements only (press #N, type #N, focus #N); pointer and keys need drive mode";

/// Background and dry-run input: posts nothing. Drive mode gets a real backend.
pub struct ElementsOnly;

impl Input for ElementsOnly {
    fn name(&self) -> &'static str {
        "at-spi"
    }
    fn post(
        &mut self,
        _events: &[PlannedEvent],
        mode: Mode,
        _target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => Err(BACKGROUND_REFUSAL.into()),
            Mode::Drive => Err("bad_command: drive mode was not set up for this session".into()),
            Mode::DryRun | Mode::Guide => Err("bad_command: this mode posts nothing".into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn events_to_ops() {
        let ev = vec![
            PlannedEvent::MouseMove { x: 10.5, y: 20.5 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Left },
            PlannedEvent::Scroll { dx: 0, dy: 2 },
            PlannedEvent::KeyDown { key: "ctrl".into() },
            PlannedEvent::KeyUp { key: "ctrl".into() },
            PlannedEvent::Unicode { text: "é\n".into() },
            PlannedEvent::Sleep { ms: 5 },
        ];
        let o = ops(&ev).unwrap();
        assert_eq!(o[0], Op::Motion { x: 10.5, y: 20.5 });
        assert_eq!(o[3], Op::Scroll { x_button: 5, count: 2 });
        assert_eq!(
            o[4],
            Op::Key {
                keysym: 0xffe3,
                press: true
            }
        );
        assert_eq!(
            &o[6..10],
            &[
                Op::Key {
                    keysym: 0xe9,
                    press: true
                },
                Op::Key {
                    keysym: 0xe9,
                    press: false
                },
                Op::Key {
                    keysym: 0xff0d,
                    press: true
                },
                Op::Key {
                    keysym: 0xff0d,
                    press: false
                },
            ]
        );
        assert!(ops(&[PlannedEvent::KeyDown { key: "hyper".into() }]).is_err());
        assert!(ops(&[PlannedEvent::Unicode { text: "\u{7}".into() }]).is_err());
    }

    #[test]
    fn background_never_posts_coordinates() {
        let mut i = ElementsOnly;
        let r = i.post(&[PlannedEvent::MouseMove { x: 1.0, y: 1.0 }], Mode::Background, None);
        assert_eq!(r, Err(BACKGROUND_REFUSAL.into()));
        assert!(i.post(&[], Mode::Guide, None).is_err());
    }

    #[test]
    fn drive_post_tracks_held_and_lets_go_on_failure_or_stop() {
        let mut held = Held::default();
        let events = vec![
            PlannedEvent::MouseMove { x: 10.0, y: 20.0 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseMove { x: 50.0, y: 60.0 },
            PlannedEvent::KeyDown { key: "shift".into() },
        ];
        let mut sent = Vec::new();
        let via = drive_post(&mut held, &events, |e| {
            sent.push(e.clone());
            Ok(())
        })
        .unwrap();
        assert_eq!(via, "hid-events");
        assert_eq!(held.names(), vec!["shift", "mouse_left"]);

        // let_go moves the held mouse button back to where it went down first.
        let mut released_seq = Vec::new();
        let names = release_with(&mut held, Held::let_go_events, |e| {
            released_seq.push(e.clone());
            Ok(())
        })
        .unwrap();
        assert_eq!(names, vec!["shift", "mouse_left"]);
        assert!(held.is_empty());
        assert_eq!(
            released_seq,
            vec![
                PlannedEvent::MouseMove { x: 10.0, y: 20.0 },
                PlannedEvent::MouseUp { button: Button::Left },
                PlannedEvent::KeyUp { key: "shift".into() },
            ]
        );

        // Mid-batch failure releases what already went out and clears held.
        let mut fail_sent = Vec::new();
        let err = drive_post(&mut held, &events, |e| {
            if matches!(e, PlannedEvent::KeyDown { .. }) {
                return Err("boom".into());
            }
            fail_sent.push(e.clone());
            Ok(())
        })
        .unwrap_err();
        assert_eq!(err, "boom");
        assert!(held.is_empty());
        assert_eq!(fail_sent.last(), Some(&PlannedEvent::MouseUp { button: Button::Left }));
    }
}
