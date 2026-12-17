//! The Windows app (`freefall-app`): a window with Live, a conversation and
//! an ask field, a tray icon, and a floating pill while Live runs with the
//! window hidden. Everything here is OS-neutral and tested on any OS; the
//! Win32, Direct2D and WASAPI side is `win::ui`.

pub mod field;
pub mod model;
pub mod scene;
pub mod settings;
pub mod sound;
pub mod theme;
pub mod ui;
pub mod worker;
