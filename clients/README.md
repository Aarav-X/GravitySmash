# Freefall clients for Windows and Linux

Rust workspace: `core` (shared, OS-neutral), `windows`, `linux`. The macOS
client is the Swift package in `app/` (moving to `clients/macos/`). Layout,
technology choice and first tasks: `MONOREPO.md`.

```
make test-clients       # every Rust test, plus end-to-end runs against the real brain with the fake model
make test-windows       # Windows crate only
make test-linux         # Linux crate only
make build-clients      # release binaries
```

Every test runs on any OS: the OS seams (`core/src/backend.rs`: capture,
accessibility, input, process identity) have fakes (`core/src/fakes.rs`) that
never capture the real screen or touch the real pointer or keyboard. The
end-to-end tests start the brain with the scripted fake model
(`scripts/fake_brain.py`, loopback only, no key) when `FREEFALL_PYTHON` points
at a Python with the brain installed; `make test-clients` sets it.

Try a client against a local brain, with the fakes:

```
cargo run --manifest-path clients/Cargo.toml -p freefall-linux -- --fake --text "show me a dry run"
```

Dependencies are pinned exactly in `Cargo.toml` and fixed with checksums in
`Cargo.lock`; build with `--locked`. Add one only pinned, with a reason.

## Windows test window

From the repository root on Windows, run
`py -3.12 clients/windows/fixture/smoke.py`. This optional check builds a
small WinForms app with the .NET Framework C# compiler and tests its controls
without displaying a window. It adds no dependencies to the Rust client.

For manual testing, open `.scratch/windows-fixture/FreefallFixture.exe`,
enter `hello` in Message and press Apply. Expect `Applied 1: hello`.
Leave Password empty.

If your Windows build includes the `elements` diagnostic (see
[#75](https://github.com/walidboulanouar/freefall/pull/75)), also try:

```powershell
py -3.12 clients/windows/fixture/smoke.py --client clients/target/debug/freefall-windows.exe
```

This opens an offscreen fixture and asks the client to inspect that PID.
The raw tree must mark the password field secure. The filtered table must
contain Message, Apply and Ready, with Message as its only editable field.
The static Password label can remain. No screen capture, network, model
or simulated keyboard or mouse input is involved.
