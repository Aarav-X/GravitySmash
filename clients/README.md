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

On Linux in an X11 session, list window IDs, reported PIDs and process start
times (clock ticks since boot). This local diagnostic requires `xprop` and a
window manager that publishes `_NET_CLIENT_LIST`.

```
cargo run --locked --manifest-path clients/Cargo.toml -p freefall-linux -- windows
```

The command skips windows without a readable PID or local `/proc` entry.
Applications supply `_NET_WM_PID`, so the reported association alone cannot
establish ownership for Private mode. No titles, frames or input are collected.
Wayland sessions are refused because XWayland only sees X11 clients.
Capture and control still require `--fake` on Linux.

On Windows, see what the built backends (process identity, window list, UI
Automation) read on your machine. They print here only and act on nothing:

```
cargo run --manifest-path clients/Cargo.toml -p freefall-windows -- windows
cargo run --manifest-path clients/Cargo.toml -p freefall-windows -- elements notepad   # add --raw for the unfiltered tree
```

Dependencies are pinned exactly in `Cargo.toml` and fixed with checksums in
`Cargo.lock`; build with `--locked`. Add one only pinned, with a reason.
