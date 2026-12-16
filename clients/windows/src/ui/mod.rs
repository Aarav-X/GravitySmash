//! The Windows app's interface, OS-neutral: design tokens, the model, the
//! layouts as display lists, the session worker and the settings store.
//! Tested on any OS; `win::gui` draws and runs it on Windows.

pub mod brain;
pub mod choice;
pub mod companion;
pub mod disclosure;
pub mod draw;
pub mod history;
pub mod i18n;
pub mod keycheck;
pub mod model;
pub mod onboarding;
pub mod popover;
pub mod settings;
pub mod store;
pub mod theme;
pub mod worker;
