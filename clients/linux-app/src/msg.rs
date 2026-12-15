//! Messages to the GTK main thread from the tray, push to talk, the session
//! thread and helper threads. The main loop drains them every few ms.

use freefall_client_core::protocol::Mode;

use crate::checks::Check;
use crate::tap::UiEvent;

#[derive(Debug)]
pub enum AppMsg {
    // Tray menu and second instances (`--talk-start` and friends).
    TogglePopover,
    ShowPopover,
    ShowSettings,
    SetMode(Mode),
    Stop,
    Quit,
    /// Talk key down (true) or up (false).
    Ptt(bool),
    PttStatus { works: bool, text: String },
    // Session thread.
    Connecting,
    Connected { brain: String },
    Disconnected(String),
    Brain(UiEvent),
    /// Something to show under the ask field (not an error of the brain).
    Note(String),
    /// Esc twice or Stop ended the task.
    Stopped(String),
    // Helper threads.
    BrainReady(Result<Option<String>, String>),
    Checks(Vec<Check>),
    KeySaved(Result<String, String>),
    KeyPresent(String, bool),
}
