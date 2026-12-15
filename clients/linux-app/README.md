# freefall-tray: Freefall for the Linux desktop

The Linux counterpart of the macOS menu-bar app. A tray icon opens a small
window (the "popover") where you ask Freefall to do something, pick the mode,
watch the steps, approve or deny a risky step, and stop. Hold **Ctrl+Space**
to talk. Replies are spoken. A marker shows where Freefall is about to act.

It works on GNOME (with the AppIndicator extension, which Ubuntu ships), KDE
Plasma, and Sway with waybar, on Wayland and X11.

## Build

```bash
sudo apt install libgtk-4-dev libgtk4-layer-shell-dev libdbus-1-dev libpipewire-0.3-dev clang pkg-config
cargo build --locked --release --manifest-path clients/Cargo.toml -p freefall-tray
cargo test  --locked --manifest-path clients/Cargo.toml -p freefall-tray
```

Without gtk4-layer-shell, build with `--no-default-features`: the companion
marker then uses a transparent full-screen window everywhere.

Install the desktop entry and icon so the app list and the shortcut dialog
show "Freefall":

```bash
install -Dm755 clients/target/release/freefall-tray ~/.local/bin/freefall-tray
install -Dm644 clients/linux-app/freefall.desktop ~/.local/share/applications/freefall.desktop
install -Dm644 clients/linux-app/freefall.svg ~/.local/share/icons/hicolor/scalable/apps/freefall.svg
```

Runtime: `freefall` (the brain) on `PATH` or at `$FREEFALL_BRAIN`, a Secret
Service (GNOME Keyring or KWallet), PipeWire, and `speech-dispatcher` or
`espeak-ng` for spoken replies.

## What it does

| Part | How |
|---|---|
| Tray icon | StatusNotifierItem (`ksni`). States: offline (grey ring), ready (green ring), listening (blue), working (violet), waiting for you (amber). Menu: Ask, Dry-run / Background / Drive, Stop, Settings, Quit. |
| Popover | GTK 4 window: ask field and mic button, mode switch (Background asks for the app to work in), the task with its steps, Stop, the reply bubble, and Approve / Deny with a countdown for confirmations. A timeout is a denial. Esc stops speech; Esc twice stops the task. |
| Brain | When nothing answers at the brain URL (`ws://127.0.0.1:8765/v1/session`), it runs `freefall serve --provider <vendor:model>` and stops it on quit. The key goes to that process's environment only. Log: `~/.local/state/freefall/brain.log`. |
| Keys | Secret Service, one item per variable (`OPENAI_API_KEY`, ...), attributes `application=freefall`. Never in the settings file, a log or an argument. |
| Settings | `~/.config/freefall/tray.conf`: model, mode, target app, Drive allowed, brain URL, speak, start at login. |
| Push to talk | Wayland: GlobalShortcuts portal (the desktop asks once to allow Ctrl+Space). X11: a grab of Ctrl+Space. The mic is open only while the key is held: PipeWire, converted to PCM16 24 kHz mono, sent as `audio_in` frames, then `input.audio.end`. |
| Spoken replies | `spd-say` (speech-dispatcher) or `espeak-ng`, text on stdin. Esc or Ctrl+Space stops it. |
| Companion | A ring where a dry run plans to act (from `observed.planned` in command results). Layer-shell overlay where the compositor has it (KDE, Sway); a transparent full-screen click-through window on GNOME and X11. **Best effort**: see the gaps below. |
| Onboarding | Checks AT-SPI, the portals, /dev/input access (Esc twice on Wayland), a tray host and a speech engine, each with the fix; then the model and key; then what leaves the computer; then a dry run. |
| Start at login | Writes `~/.config/autostart/freefall.desktop` (`freefall-tray --background`). |

The session runs in its own thread with the `freefall-linux` backends
(`wiring::backends`) and the shared core `Client`. Confirmations are asked in
the popover; the core's deny-by-default policy still applies to the headless
clients.

## Where the desktop has no shortcut portal

Sway (xdg-desktop-portal-wlr) has no GlobalShortcuts portal. Bind the keys in
the compositor instead:

```
bindsym --no-repeat Ctrl+space exec freefall-tray --talk-start
bindsym --release Ctrl+space exec freefall-tray --talk-stop
```

`freefall-tray --show` opens the popover and `--quit` quits.

## Esc twice and the `input` group

Background and Drive modes stop on Esc twice, so they refuse to start when the
Esc-twice monitor cannot run. On X11 the monitor uses XInput2 and needs nothing
extra. On Wayland it reads `/dev/input`, which needs the `input` group. Know
what that grants: every program you run can then read the keyboard, not only
Freefall. Prefer an X11 session if that is not acceptable, or stay in Dry-run.

## Known gaps

| Desktop | Gap |
|---|---|
| GNOME | Tray icon needs the AppIndicator extension. The companion is a full-screen transparent window: GNOME may hide the top bar while it shows, and it can take focus. GlobalShortcuts needs GNOME 48 or later. |
| KDE Plasma | Companion uses layer-shell; the GlobalShortcuts dialog lets the user pick another key. |
| Sway | No GlobalShortcuts portal: use the bindings above. Tray needs waybar's `tray` module. |
| X11 | Ctrl+Space may already be taken (input method switchers); the onboarding note says so. The companion is a full-screen window and needs a compositor for transparency. |
| All | The marker shows only for dry runs (Background and Drive results carry no planned point). The popover cannot be placed next to the tray icon on Wayland. |

Development: `FREEFALL_TRAY_FAKE_BACKENDS=1` runs the session with the core
fakes (a fixture frame, nothing on this computer is captured or touched).
