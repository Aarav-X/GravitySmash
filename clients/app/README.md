# Freefall desktop app (Windows and Linux), Phases 1 and 2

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
  capability allow-list: the popover its own commands, the overlay only the model and language, the pill additionally
  `confirm_answer`; event listening only; no fs, shell, http, opener or window control from any webview.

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
sudo apt-get install -y build-essential pkg-config libwebkit2gtk-4.1-dev libgtk-3-dev libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev patchelf
```

Windows needs the WebView2 runtime (present on Windows 11). The shell is not a default workspace member, so
`cargo test` without `-p freefall-app` does not need these libraries.

## Phase 2: overlay, draw layer, confirm pill, Private mode

Driven by the existing client core, which gained an additive UI view (`core/src/ui.rs`): labels, speech,
errors, task updates, drawings and confirmation requests as `UiEvent`s, and `ConfirmPolicy::Ask`. The
headless binaries set none of it and behave as before.

- Overlay window: transparent, always on top, over the primary monitor, click-through (input region
  emptied after the window is shown; a click on a drawing reaches the window below). Seven companion states
  (idle, listening, thinking, working, paused, error, done) from the brain's labels, task updates, errors
  and stop. It hides a few seconds after a task ends.
- Draw layer: the v1 ink lines the brain sends to clients without the `draw` capability: `circle X Y R`,
  `arrow X1 Y1 X2 Y2`, `highlight X Y W H`, `point X Y`, `clear`, with an optional quoted label. They never
  post input, work in every mode (guide included), are acknowledged as `via: overlay`, and are converted from
  frame pixels to display points. The richer `x-draw` lines (box, step, card, ink, element-following) are not
  implemented, and `draw.event` is not sent.
- Confirm pill: a separate window (the only one that may answer). Cancel denies, Now approves, Esc cancels.
  The countdown is the brain's `countdown_s`; no answer is a denial (protocol rule), so the pill never
  approves itself. Esc twice (the core's stop) denies open confirmations and clears the overlay.
- Esc twice: the real backends' monitors (XInput2 on X11, the portal shortcut on Wayland, hooks on Windows)
  are passed to the session as before; Stop in the popover injects the same event.
- Private mode: Scope picker in the popover (whole screen, or one app from the running list). The list comes
  from X11 on Linux (needs X11 or XWayland; on Wayland the portal chooses the window) and from the window list
  on Windows (unverified). Background mode requires an app.
- Not done: companion that follows the pointer, draw layer per display (primary monitor only), HiDPI scaling
  of drawings beyond the core's points, password-field masking of drawings, `draw.event`.

## Status

| Part | State |
|---|---|
| `freefall-client-core`: new draw, UI-event and confirmation tests, all existing tests | ran and passed on Linux |
| `freefall-app-core`: unit tests, integration tests against the real brain (fake model) and a scripted brain | ran and passed on Linux |
| UI: Vitest (37 tests, both languages), `vue-tsc`, `vite build` | ran and passed |
| Tauri shell on Linux under Xvfb (no window manager, no compositor): popover, IPC, CSP, capabilities, overlay with drawings, pill, Now and Esc, click-through, auto-hide | ran; screenshots in the session notes. Tray: the tray is created without error, but no tray host runs under Xvfb, so the icon was not seen |
| Transparency | not verifiable under Xvfb (no compositor, the overlay shows black); needs a real desktop |
| Windows (`OsFactory`, app list, keyring, tray, overlay) | `cargo check` for `x86_64-pc-windows-msvc` of `freefall-app-core` passes (includes the Windows factory and app list); the shell cannot be checked from Linux (its Windows resource build needs `llvm-rc`); nothing has run on Windows |
| macOS | the shell builds only the fake backends there; the Swift app remains the macOS app; nothing run |
| Real Linux backends through the UI (X11 capture, Esc-twice monitor) | compiled, not exercised from the UI |

Under Xvfb set `GDK_BACKEND=x11 GIO_USE_PORTAL=0 GTK_USE_PORTAL=0 NO_AT_BRIDGE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1`
and do not start the app inside `dbus-run-session` (the portal activation blocks window creation there).
Try the overlay by hand: `python clients/app/scripts/scripted_brain.py` (prints a port), then
`FREEFALL_BRAIN_URL=ws://127.0.0.1:PORT/v1/session freefall-app --fake` and ask for anything.

## Limits

- Add `--features custom-protocol` when building the shell by hand to embed the UI (`tauri build` does it).
- Drive mode is refused by the bridge (and locked in the UI) until the consent flow exists (roadmap phase 5).
- No push-to-talk, onboarding, settings, history, auto-update (later phases).
- GNOME needs the AppIndicator extension for a tray icon; Wayland has no free-positioned popover, so the
  popover opens where the compositor puts it.
- The popover hides on focus loss and close; only the tray Quit exits.
- `keyring` uses the pure-Rust Secret Service backend (zbus 4 beside the Linux client's zbus 5); needs a
  running Secret Service (GNOME Keyring or KWallet). Without one the key panel shows the error and the
  brain starts without keys.
- Icons are placeholders; no icns (macOS bundling), no signing.
- npm audit lists moderate findings in test-only tooling (`@vue/test-utils` -> `js-beautify` -> `glob`,
  `minimatch`); none ships in the app. `typescript` is 5.9.3 because `vue-tsc` 3.4.2 does not run on TypeScript 7.
