#!/bin/bash
# Headless AT-SPI e2e: Xvfb (free display) + private session bus + a11y bus + GTK fixture.
export PATH=$HOME/.cargo/bin:$PATH
cd ~/ff-atspi/clients
cargo test -p freefall-linux --lib --no-run -q 2>&1 | tail -3
exec 3< <(Xvfb -displayfd 1 -screen 0 1280x800x24 -nolisten tcp 2>/dev/null)
read -r DNUM <&3
export DISPLAY=:$DNUM NO_AT_BRIDGE=0 XDG_SESSION_TYPE=x11 GDK_BACKEND=x11
unset WAYLAND_DISPLAY
dbus-run-session -- bash -c '
  /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
  sleep 1
  cargo test -q -p freefall-linux --lib e2e -- --ignored --nocapture 2>&1
'
pkill -f "Xvfb -displayfd 1 -screen 0 1280x800x24" || true
