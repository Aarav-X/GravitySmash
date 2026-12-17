//! `freefall-app`: the Windows app (see `freefall_windows::app`). A window
//! app, no console.
#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() {
    std::process::exit(freefall_windows::app_main());
}
