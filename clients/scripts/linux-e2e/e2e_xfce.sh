#!/bin/bash
# Real X11 window manager (xfwm4 via Xfce) on Xvfb; Private mode + Background against the brain.
export PATH=$HOME/.cargo/bin:$PATH
BIN=$HOME/ff-check/clients/target/debug/freefall-linux
exec 3< <(Xvfb -displayfd 1 -screen 0 1280x800x24 -nolisten tcp 2>/dev/null)
read -r DNUM <&3
export DISPLAY=:$DNUM NO_AT_BRIDGE=0 XDG_SESSION_TYPE=x11 GDK_BACKEND=x11
unset WAYLAND_DISPLAY
timeout 90 dbus-run-session -- bash -c '
  /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
  startxfce4 >/dev/null 2>&1 &
  sleep 6
  echo "WM: $(xprop -root _NET_SUPPORTING_WM_CHECK | awk "{print \$NF}" | xargs -I{} xprop -id {} _NET_WM_NAME 2>/dev/null)"
  python3 $HOME/ff-check/clients/linux/fixtures/gtk_fixture.py > /tmp/fx.out 2>&1 &
  sleep 2
  (cd $HOME/ff-check && exec $HOME/ff-venv/bin/freefall serve --provider fake:demo --decider local --port 8797 > /tmp/b3.log 2>&1) &
  BR=$!
  sleep 3
  echo "== full screen dry-run"
  '"$BIN"' --brain ws://127.0.0.1:8797/v1/session --text "show me a dry run" --seconds 15 2>&1 | tail -3
  echo "== private + background"
  '"$BIN"' --brain ws://127.0.0.1:8797/v1/session --mode background --private gtk_fixture.py --text "press Say hello" --seconds 15 2>&1 | tail -4
  echo "== X11 capture tests under xfwm4"
  cd $HOME/ff-check/clients && FF_TEST_WM=xfwm4 cargo test -q -p freefall-linux --lib x11 -- --ignored 2>&1 | grep -E "test result|FAILED|panicked"
  kill $BR
'
kill %1 2>/dev/null; pkill -x Xvfb
