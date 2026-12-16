//! The OS-neutral part of the Freefall desktop app (Tauri shell in `../shell`).
//!
//! - [`brain`]: starts the bundled or venv brain on loopback when nothing
//!   answers, stops it on quit.
//! - [`bridge`]: runs the existing `freefall-client-core` session against the
//!   brain with the OS backend for this platform (or the fakes).
//! - [`keys`]: provider keys in the OS credential store, handed to the brain
//!   only as environment.
//! - [`overlay`]: the companion overlay and confirm pill model.
//! - [`i18n`]: Dutch and English strings.

pub mod brain;
pub mod bridge;
pub mod i18n;
pub mod keys;
pub mod os;
pub mod overlay;

pub use freefall_client_core as client_core;
