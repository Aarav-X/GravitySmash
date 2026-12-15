#!/bin/bash
# The e2e test under a headless GNOME Wayland session (no Xwayland).
export XDG_SESSION_TYPE=wayland NO_AT_BRIDGE=0 GDK_BACKEND=wayland
unset DISPLAY
export XDG_RUNTIME_DIR=$(mktemp -d); chmod 700 $XDG_RUNTIME_DIR
dbus-run-session -- bash -c '
  /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
  gnome-shell --headless --wayland --no-x11 --wayland-display wayland-0 --virtual-monitor 1280x800 >/dev/null 2>&1 &
  SH=$!
  sleep 10
  export WAYLAND_DISPLAY=wayland-0
  cd ~/ff-atspi/clients && timeout 120 ~/.cargo/bin/cargo test -q -p freefall-linux --lib e2e -- --ignored --nocapture 2>&1
  kill $SH
'
