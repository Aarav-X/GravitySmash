# Freefall desktop app (Windows and Linux), Phase 1 shell

Tauri 2 shell around the existing Rust client core. Phase 1 of `XPLAT-ROADMAP.md`.
The Swift app in `app/` (repo root) stays the macOS app; the brain is unchanged.

```
clients/app/
  core/     freefall-app-core: brain launcher, session bridge, keyring, i18n (no Tauri, tested everywhere)
  shell/    freefall-app: Tauri 2 shell (tray, popover window, commands), needs the system webview
  ui/       Vue 3 + Vite + TypeScript popover, Vitest tests
  locales/  en.json and nl.json, used by the UI and compiled into the Rust side
```

## What it does

- Tray / menu-bar item (Open, Quit; left click toggles the popover).
- Popover: ask field, mode switch (dry-run, background, guide; drive is shown but locked), task list with
  Stop, brain status line with "check again", a keys panel, a privacy note.
- Brain launcher: when nothing answers on the brain URL (default `ws://127.0.0.1:8765/v1/session`,
  override with `FREEFALL_BRAIN_URL`, loopback only), it starts the brain Python and stops it on quit.
  Python is found in the Windows MSI layout (`brain\python\python.exe`), the AppImage layout
  (`python/bin/python3`), or from `FREEFALL_BRAIN_PYTHON` (a venv, for development). A brain the user
  started is never stopped.
- Bridge: runs `freefall-client-core`'s session against the brain with the OS backend (`freefall-linux`
  or `freefall-windows`, cfg-gated) or the fakes (`--fake`). One task at a time. Stop injects Esc twice into
  the session's user-input monitor, so held input is released as the client already does.
- Keys: `keyring` crate (Keychain, Credential Manager, Secret Service), service `ai.freefall.app`,
  account = the env var name, as the macOS app. A key is written from the UI and never sent back; the
  only reader builds the brain's environment (plus `FREEFALL_APP_KEYS` with names only). Values print as
  `<redacted>` and are never logged.
- i18n: every user-facing string has Dutch and English keys; the default follows the OS language
  (webview language in the UI, locale variables for the tray). Tests fail if a key is missing in either.
- Security: CSP `default-src 'none'` with only `'self'` scripts and styles, no remote content, IPC only;
  capability allow-list grants the popover its eight own commands and event listening, nothing else
  (no fs, shell, http, opener or window control).

## Build and test

```
# Rust (everything except the shell; this is what `cargo test` in clients/ runs)
FREEFALL_PYTHON=$PWD/.venv/bin/python cargo test --locked --manifest-path clients/Cargo.toml -p freefall-app-core
# UI
cd clients/app/ui && npm ci && npm test && npm run build
# Shell (needs the system libraries below)
cd clients/app/ui && npm ci && npm run build
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-app
cargo run --locked --manifest-path clients/Cargo.toml -p freefall-app -- --fake    # fake backends, in-memory keys
```

`FREEFALL_PYTHON` must be a Python with the brain installed; without it the integration tests print a skip
message (`core/tests/brain_e2e.rs`, against `clients/scripts/fake_brain.py`).

Linux system libraries for the shell (Ubuntu 24.04; needs sudo, not run by the build):

```
sudo apt-get install -y build-essential pkg-config libwebkit2gtk-4.1-dev libgtk-3-dev libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev
```

Windows needs the WebView2 runtime (present on Windows 11). The shell is not a default workspace member, so
`cargo test` without `-p freefall-app` does not need these libraries.

## Status

| Part | State |
|---|---|
| `freefall-app-core` unit tests (25), integration tests against the real brain with the fake model (4) | ran and passed on Linux |
| UI: Vitest (18), `vue-tsc`, `vite build` | ran and passed |
| Tauri shell (`app/shell`) | written, NOT compiled: the system libraries above are missing on the dev machine (no sudo), so the tray, popover window, IPC and CSP have never run |
| Windows (`OsFactory` on Windows, keyring `windows-native`, tray) | written, not type-checked or run |
| macOS | the shell does not build real backends there (fake only); the Swift app remains the macOS app |
| Linux real backends through the app | compiled; not exercised end to end from the UI (needs X11/Wayland session and the shell) |

## Limits

- Drive mode is refused by the bridge (and locked in the UI) until the consent flow exists (roadmap phase 5).
- Full-screen capture only; Private mode (single app) is not in the UI yet.
- No overlay, push-to-talk, onboarding, settings, history, auto-update (later phases).
- GNOME needs the AppIndicator extension for a tray icon; Wayland has no free-positioned popover, so the
  popover opens where the compositor puts it.
- The popover hides on focus loss and close; only the tray Quit exits.
- `keyring` uses the pure-Rust Secret Service backend (zbus 4 beside the Linux client's zbus 5); needs a
  running Secret Service (GNOME Keyring or KWallet). Without one the key panel shows the error and the
  brain starts without keys.
- Icons are placeholders; no icns (macOS bundling), no signing.
- npm audit lists moderate findings in test-only tooling (`@vue/test-utils` -> `js-beautify` -> `glob`,
  `minimatch`); none ships in the app. `typescript` is 5.9.3 because `vue-tsc` 3.4.2 does not run on TypeScript 7.
