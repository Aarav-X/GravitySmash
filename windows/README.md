# Windows client preview

This client sends one window's frames and optional accessibility elements to Freefall. It advertises only `dry-run`, refuses confirmation requests and has no OS input backend.

## Try it without a screen or network

Run these commands from the repository root in PowerShell. The demo works on other platforms with the base package installed.

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev,windows]"
.\.venv\Scripts\python.exe -m freefall.windows --demo
.\.venv\Scripts\python.exe -m pytest tests/test_windows_client.py
```

The demo sends a synthetic image through an in-process `Session` with the fake planner and decider. It exercises command acknowledgements without API keys.

## Capture a window

Use Windows 11 x64 with an ordinary, non-sensitive test window. List candidate windows locally and copy the exact handle and process ID pair from that list.

```powershell
.\.venv\Scripts\python.exe -m freefall.windows --list
$target = Read-Host "Paste HWND:PID"
.\.venv\Scripts\python.exe -m freefall.windows --window $target --frames 3
```

Windows Graphics Capture is bound to that HWND. It may show a recording border. The client samples new frames at up to four per second, keeps only the latest and stops on target loss or a five-second frame timeout. Move something inside a static test window to produce updates. Ctrl+C ends capture. There is no monitor capture fallback.

By default, frames go only to the in-process fake brain. To send them over protocol v1, explicitly pass `--port` with the port of a trusted Freefall brain on loopback. That brain may forward images, text and controls to its configured providers. **Dry run prevents input, not disclosure.** Neither the demo nor the default window preview requires a standalone server. The [Rust client](../clients/MONOREPO.md) is the focus of native Windows development.

## Include UI Automation elements

The optional helper is a read-only .NET Framework application. Build it locally with the Windows Framework compiler, then pass its path explicitly.

```powershell
.\windows\build-uia.ps1
.\.venv\Scripts\python.exe -m freefall.windows --window $target --uia .\windows\build\Freefall.UIA.exe --task "Preview the controls"
```

The helper walks the selected window's UIA subtree, skips foreign processes and password subtrees, and never requests input values. Names can still contain sensitive text. A password visibly revealed on screen is part of the pixels. Avoid private windows. The client drops the element table on a size mismatch and never scales guessed coordinates. Controls hosted by a separate process may be missing.

## Contribute

The next useful checks are mixed-DPI window moves, protected surfaces and differences between Win32, WPF and browser accessibility providers. Please use generated fixtures when sharing reproductions. Live input, global hotkeys and drive-mode consent are outside this preview.
