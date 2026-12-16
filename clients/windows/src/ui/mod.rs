//! The Windows app's interface, OS-neutral: design tokens, the model, the
//! layouts as display lists, the session worker and the settings store.
//! Tested on any OS; `win::gui` draws and runs it on Windows.

pub mod companion;
pub mod draw;
pub mod model;
pub mod popover;
pub mod store;
pub mod theme;
pub mod worker;
