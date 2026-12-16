# Freefall for Windows

[简体中文](README.zh-CN.md)

## Desktop quick start

On Windows 10 or 11 x64, choose one installation method.

- **From source** — Install 64-bit Python 3.11–3.14 with pip and Tcl/Tk. Double-click [Start-Freefall.cmd](../../Start-Freefall.cmd). The first run installs the pinned packages into `.venv` and adds shortcuts for the current user. Keep the checkout in place. Run the launcher again after a move or dependency change.
- **Self-contained MSI** — Build the installer below or use an installer built from this revision. Install it and open **Freefall** on the desktop or Start menu. It includes Python and needs administrator rights for a machine-wide installation. The earlier upstream 0.2.0 MSI only installed the headless client and brain.

The desktop app runs the Python engine in the same process. No separate server is needed. English and 简体中文 are available in the upper right. The initial language follows Windows, and changing it keeps the current connection and task draft. The selection also sets the requested language for model replies.

1. Select **Offline demo** and **Run demo**. It captures locally and simulates input without calling a model.
2. Choose a protocol, enter the URL and paste the key in **API key**. Use a trusted destination. Local servers that do not require authentication can leave the key blank in the compatible Chat, Ollama and LM Studio presets.
3. Click **Fetch models**. Type part of a name and open the list to filter it. Select a model with image input and streaming text output. If the server has no list endpoint, type the exact ID.
4. Click **Test connection**. With a model selected this sends one short text prompt and may incur a charge. With no model selected it only fetches the list. Neither action captures your screen. A successful text test does not establish vision support.
5. Enter a task and select **Preview task**. Confirm the host and model before sharing screenshots. The window minimizes while planning. For real actions, enable **Allow mouse and keyboard control** and confirm **Run live**. Live mode resets after each task. Press Esc twice within one second to stop. A non-elevated app may miss keystrokes in an elevated window.

### Compatible APIs

| Protocol | Example base URL | Streaming request |
|---|---|---|
| OpenAI compatible · Chat | `https://api.openai.com/v1` | `/chat/completions` |
| OpenAI · Responses | `https://api.openai.com/v1` | `/responses` |
| Claude · Messages | `https://api.anthropic.com/v1` | `/messages` |
| Gemini · GenerateContent | `https://generativelanguage.googleapis.com/v1beta` | `/models/{id}:streamGenerateContent?alt=sse` |
| DeepSeek, OpenRouter, Ollama, LM Studio | Use the preset or a compatible gateway | `/chat/completions` |

Enter the full base path, including any gateway prefix and API version. The app recognizes common full inference URLs and removes their suffix before adding the request path. Model discovery calls `GET /models` relative to the base. Use HTTPS except on loopback. Keep credentials out of URLs. Changing the address clears the entered key and the retrieved list. Environment keys apply only to their configured destination.

### Local data and troubleshooting

- **Save profile** is optional. It encrypts the entered URL, model and key for the current user with Windows DPAPI. Each protocol has one saved profile in `%LOCALAPPDATA%\Freefall\connections.dpapi`. **Forget** removes that protocol. Unsaved keys stay in memory. The app never saves the live-control checkbox.
- The language preference is in `%LOCALAPPDATA%\Freefall\language.txt`. **Open logs** shows the local JSONL files in `%LOCALAPPDATA%\Freefall\runs`. Logs can include task and command text. The engine also keeps task history in `~\.freefall\tasks.sqlite` by default. Treat those files as private. Screenshots are sent to the selected provider during a confirmed task, including a preview.
- For a failed source install, open PowerShell in the checkout and run `.\Start-Freefall.cmd -Repair -SetupOnly` to see the error. `-NoShortcuts` leaves the desktop and Start menu alone. The launcher keeps existing shortcuts to other installations.
- A 401 or 403 usually indicates a key or permissions problem. Check the protocol, version prefix and model ID for a 404. If a compatible service has no `/models`, enter a model ID manually and run the text test.

## Optional headless client

The Windows client: the shared Rust core (`../core`) plus real Windows
backends. One binary, `freefall-windows`, talks to the brain over the loopback
WebSocket like the macOS app does.

```
freefall-windows [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
                 [--mode dry-run|background|guide] [--private APP] [--seconds N]
freefall-windows --fake ...      # fake backends, any OS: nothing captured or touched
```

Dry-run is the default. Full screen is the default capture scope; `--private
APP` (the executable name, e.g. `notepad`) binds the session to the topmost
running instance of that app (pid plus process creation time). The client
prints what it shares before the first frame, and Windows draws its yellow
capture border around it while the run lasts. Esc twice stops everything.

Command results and replies go to stdout. The exit status is 0 when the task
is done, when you stopped it with Esc twice, or when there was no `--text`
(a connection check); 1 when the brain stopped the task, `--seconds` ran out
first or the run failed (no brain, for one), with the reason on stderr; 2 for bad arguments, including a blank
`--text`. The Linux client (`freefall-linux`) shares this runner.

If every build script fails on Windows with `LNK1104: cannot open file
...build_script_build-*.exe`, the checkout path is too long: files under
`clients\target` add about 130 characters, and the linker cannot open paths
over 260. Clone to a shorter path, or point Cargo at a short folder for the
session:

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
```

## What each part does

| Part | Windows API | Decisions (tested on any OS) |
|---|---|---|
| Process identity, window list | `OpenProcess` + `GetProcessTimes` (exited processes refused), `EnumWindows`, `IsWindowVisible`, `IsIconic`, `DWMWA_CLOAKED`, `DWMWA_EXTENDED_FRAME_BOUNDS` | `winlist.rs` |
| Capture, full screen | Windows.Graphics.Capture monitor item, D3D11 staging readback, WIC JPEG | `frame.rs` (crop, downscale to 1920 wide) |
| Capture, Private mode | one capture item per top-level window of the target, composited on black; no window or a failed window capture means no frame; `Frame.owner` is the target | `frame.rs` (composite), `winlist.rs` (paint order) |
| Accessibility | `IUIAutomation`, `ElementFromHandleBuildCache` on the target's windows, one cache request (control view, subtree) | `uia.rs` (`to_ax`, rect mapping, re-locating an element) |
| Secure fields | `IsPassword` cached; the value is never in the cache request and is read afterwards for plain fields only, never for a password field or under one; a password field is never acted on by element | `uia.rs` (`reads_value`, `plan_act`) |
| Act, background | `InvokePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ValuePattern.SetValue`, `SetFocus`; raw lines as messages posted to the target's own windows (`WindowFromPoint` checked against the target; keys go to the target thread's focus window, or, when Windows reports none because the app is in the background, its caret window, active window, then topmost window). The pointer never moves. Shortcuts with modifiers need drive mode. | `uia.rs` (`plan_act`), `background.rs`, `winlist.rs` (`first_window`) |
| Act, drive | `SendInput`, every record tagged `EVENT_TAG` in `dwExtraInfo`; refused while the user holds left or right Shift, Ctrl, Alt or Win (keys the agent holds itself are left out); in Private mode every point and press must be on the target's window and keys go out only while it is in front; punctuation through `VkKeyScanExW` on the foreground layout | `keys.rs` (`drive`, `modifier_guard`, `require_on_target`) |
| Held keys and buttons | what the agent holds (`hold control`, `hold mouse`) is tracked and let go of on Esc twice, takeover, `release all`, a `SendInput` that Windows cuts short (including a character left half typed) and exit; `computer.input.nack` lists what was released | core `plan::Held`, `Input::release_all`; `keys.rs` |
| Esc twice, takeover | `WH_KEYBOARD_LL` and `WH_MOUSE_LL` on their own thread, never swallowing input; the session polls them between brain messages and before every command; if the hook loop fails (`GetMessageW` returns -1) the session stops as if Esc was pressed twice | `hooks.rs`, core `safety.rs`, `session.rs` (`poll_user`) |

Esc twice stops the session in every mode. Takeover (user input interrupting
the agent) applies while commands run or the agent holds a key or button,
and not in background or guide mode, as in the macOS app: the rest of the
batch never runs and held keys are let go.

Esc twice may not reach Freefall while a window running as administrator
has focus: Windows does not pass input meant for an elevated window to a
non-elevated process's hooks. Click a normal window first, or close the
terminal running `freefall-windows`. The client says so before the first frame.

Drive mode needs a consent UI the headless binary does not have, so
`freefall-windows` refuses `--mode drive` today (TODO in
`clients/core/src/runner.rs`). The drive fixes above are tested with fakes on
any OS and, on the Windows runner, by `tests/e2e_windows.rs`; none has run on
a real desktop yet.

The session sends `platform: "windows"` in `session.create`, so the brain plans
ctrl shortcuts (`cmd` is the Windows key there), the safety gate confirms
Shift+Delete and checks other combos for risk, and typed text goes through
the Windows shell deny rules.

Coordinates: the client is per-monitor DPI aware (v2), so global points are
physical pixels and every display reports scale 1. Full-screen capture uses
the primary monitor (display 1). At startup, `--private APP` picks the monitor
showing the largest part of the app's topmost visible window. It stays on
that monitor for the session. If you move the app to another monitor, start
a new session there.

## Tests

```
make test-windows      # every decision above, on any OS
make check-windows     # the real backends type-check for x86_64-pc-windows-msvc, warnings denied
make test-clients      # plus the real brain: tests/brain_platform.rs checks ctrl is planned for this client
```

`tests/e2e_windows.rs` runs on a real Windows desktop only (the
`windows-latest` CI job sets `FREEFALL_WINDOWS_E2E=1`): it starts the brain
with a scripted fake model and the fixture app (`src/bin/fixture.rs`: a Name
field, a Password field holding a known secret, a button), binds to the
fixture in Private mode, types into the field and presses the button through
UI Automation, and checks that the fixture saw the press, the secret never
appeared in any tree, every read and frame was the fixture's, a full-screen
frame is a JPEG of the primary display, and the hooks turn the user's Esc
twice into a stop while ignoring the agent's own tagged Esc.

The desktop and network tests use synthetic frames and loopback servers. Run
them after installing the `dev` extra. They never need a production API key.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_windows_desktop.py tests/test_desktop_providers.py
```

## Packaging

`packaging/build-msi.ps1` builds `Freefall-<version>-x64.msi` (WiX 5, pinned):
the release client and `freefall.cmd` in `bin\` (added to PATH), a standalone CPython with Tk in
`brain\python\` checked against a pinned SHA-256, the brain installed into
it from this checkout with its exactly pinned dependencies (wheels only), and
`freefall-brain.cmd` to start it on loopback. Desktop and Start menu shortcuts
run the bundled `pythonw.exe` directly. No path of the build machine
ships: the client is built with `--remap-path-prefix` for the checkout and
the cargo home, pip installs with `--no-compile`, `direct_url.json` and the
`Scripts\` launchers are removed, byte-code is compiled once with
`python -B -m compileall -f -s <stage> -p brain\python --invalidation-mode unchecked-hash`,
the brain runs with `-B`, and the build fails if any staged file still names
the checkout, the stage folder or the cargo home. It builds a file; it does
not sign, upload or publish. The `msi` CI job runs it when the
`FREEFALL_PY_URL` and `FREEFALL_PY_SHA256` repository variables are set.

Run from the repository root with Rust MSVC, Visual Studio C++ build tools,
PowerShell 7 and a .NET SDK available. To change the runtime, pass both
`-PythonUrl` and `-PythonSha256` for a Windows x64 standalone build with Tcl/Tk.

```powershell
pwsh -File clients/windows/packaging/build-msi.ps1
```
