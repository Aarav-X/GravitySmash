# Windows desktop integration

This branch integrates the native Windows application from upstream PR #930
with current main. It preserves that proposal's authorship and the existing
Windows capture, UI Automation, private-target, frame-mapping and input
backends. It is a development build, not an official released installer.

The desktop app has an ask window, mode selector, model/key setup, private
app selection, task history, action confirmation cards, a tray icon,
companion and Guide drawings. Windows SAPI speaks replies locally when
Speak replies is enabled. Ctrl+Space push-to-talk records only while held.

Integration changes:

- A brain the app starts receives a fresh owner token in its environment.
  Each session uses a new nonce and the current protocol's two HMAC-SHA256
  proofs. The token itself is not put on the socket, in arguments, in files
  or in logs. No frame or task is sent until the brain's proof is verified.
  Commands arriving before identification are rejected.
- The native app's own brain uses `windows-speech:en-US` for offline
  dictation through the installed Windows English recognizer. No OpenAI
  transcription key is needed. Audio is passed as a bounded WAV over stdin
  to a small .NET helper and is not saved or uploaded by the recognizer.
  The text of a request and the selected capture scope still go to the
  planner provider after the disclosure is accepted.
- Existing MSI launcher PATH fixes and current input safety fixes are kept.

`windows-speech` needs Windows .NET Framework System.Speech and its installed
en-US recognizer. It does not install language packs or alter microphone
permissions. Unsupported languages fail with a setup message. The helper is
compiled from the packaged C# source using Windows' .NET Framework compiler
into the current user's local application data. No additional Python or
Rust package is needed for speech recognition.

Build `freefall-app` from `clients/windows` with the repository's pinned Rust
toolchain and Windows MSVC/SDK tools. A source build uses `FREEFALL_PYTHON`
to choose a Python environment with this branch installed. An MSI build
stages the app with its own brain. The repository's Windows build workflow
produces the native executable and fixture for local validation.

Remaining compatibility limits must stay visible: this does not implement
the Windows ChatGPT-plan ownership check, the Mac update system or all of
the Mac's Live/realtime UI. Real microphone, UIA targeting, DPI, task stop,
speech and installation checks must be completed on the destination PC
before this development build is treated as ready for everyday use.
