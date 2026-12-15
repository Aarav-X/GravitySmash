#!/bin/bash
# Headless Sway (wlroots) + xdg-desktop-portal-wlr (no picker) + PipeWire.
export PATH=$HOME/.cargo/bin:$PATH
BIN=$HOME/ff-check/clients/target/debug/freefall-linux
export XDG_RUNTIME_DIR=$(mktemp -d /tmp/ffrt.XXXX); chmod 700 $XDG_RUNTIME_DIR
mkdir -p $HOME/.config/xdg-desktop-portal-wlr
printf '[screencast]\nchooser_type=none\noutput_name=HEADLESS-1\n' > $HOME/.config/xdg-desktop-portal-wlr/config
timeout 150 dbus-run-session -- bash -c '
  export XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1
  pipewire >/tmp/pw.log 2>&1 & sleep 1; wireplumber >/tmp/wp.log 2>&1 & sleep 1
  sway -c /dev/null >/tmp/sway.log 2>&1 & sleep 3
  export WAYLAND_DISPLAY=$(ls $XDG_RUNTIME_DIR | grep -m1 "^wayland-[0-9]*$")
  export SWAYSOCK=$(ls $XDG_RUNTIME_DIR/sway-ipc.*.sock 2>/dev/null | head -1)
  echo "sway on $WAYLAND_DISPLAY, outputs: $(swaymsg -t get_outputs -r 2>/dev/null | grep -o "\"name\": \"[^\"]*\"" | head -2 | tr "\n" " ")"
  swaymsg output "*" bg "#ff8800" solid_color >/dev/null 2>&1; sleep 1  # known pixels for the frame check
  dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR
  /usr/libexec/xdg-desktop-portal-wlr >/tmp/xdpw.log 2>&1 & sleep 1
  /usr/libexec/xdg-desktop-portal -r >/tmp/xdp.log 2>&1 & sleep 2
  /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
  cd $HOME/ff-check/clients
  echo "== portal capture (real frame from PipeWire)"
  FREEFALL_PORTAL_JPEG=/tmp/sway.jpg timeout 40 cargo test -q -p freefall-linux --lib portal::tests::live_portal_capture -- --ignored --nocapture 2>&1 | grep -vE "^\s*$|running|Finished|Running" | tail -6
  ls -la /tmp/sway.jpg 2>&1 | awk "{print \$5, \$NF}"
  echo "== brain + client dry-run on Sway"
  (cd $HOME/ff-check && exec $HOME/ff-venv/bin/freefall serve --provider fake:demo --decider local --port 8796 > /tmp/b4.log 2>&1) & BR=$!
  sleep 3
  timeout 40 '"$BIN"' --brain ws://127.0.0.1:8796/v1/session --text "show me a dry run" --seconds 15 2>&1 | tail -8
  echo "== drive input on Sway: RemoteDesktop portal absent -> uinput"
  timeout 20 cargo test -q -p freefall-linux --lib portal::tests::live_portal_input -- --ignored --nocapture 2>&1 | grep -iE "uinput|remote|error|ok|FAIL" | head -4
  kill $BR
'
rm -rf $XDG_RUNTIME_DIR
