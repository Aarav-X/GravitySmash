#!/bin/bash
# Headless GNOME 50: gnome-shell --headless + xdg-desktop-portal-gnome + PipeWire.
# The portal dialogs are approved by approve_portal.py through AT-SPI; the
# window picker's GTK4 rows refuse AT-SPI selection, so the row is clicked
# with Mutter's own input API (mutter_input.py), as a user would click it.
#
# gnome-shell runs with --no-x11: with Xwayland on demand, the shell's volume
# mixer (libpulse) connects to the shell's own X display from the main thread
# and deadlocks it, and every portal call to Mutter then hangs.
#
#   e2e_gnome.sh          OUT=/tmp/ffgnome-out (JPEGs and logs)
set -u
CL=$HOME/ff-check/clients
E2E=$CL/scripts/linux-e2e
BIN=$CL/target/debug/freefall-linux
OUT=${OUT:-/tmp/ffgnome-out}
W=1280 H=800 TOP=32   # virtual monitor, and GNOME's top bar above the work area

if [ -z "${FF_INNER:-}" ]; then
  export PATH=$HOME/.cargo/bin:$PATH
  (cd $CL && cargo build -q -p freefall-linux && cargo test -q -p freefall-linux --lib --no-run 2>&1 | tail -n 3)
  ROOT=$(mktemp -d /tmp/ffgnome.XXXX); mkdir -p $ROOT/{run,config,state,data,cache} $OUT; chmod 700 $ROOT/run
  # Private XDG dirs: the portal tokens, dconf and permission store stay in $ROOT.
  export XDG_RUNTIME_DIR=$ROOT/run XDG_CONFIG_HOME=$ROOT/config XDG_STATE_HOME=$ROOT/state \
         XDG_DATA_HOME=$ROOT/data XDG_CACHE_HOME=$ROOT/cache ROOT OUT FF_INNER=1
  timeout 900 dbus-run-session -- bash "$0"
  rc=$?
  cp $ROOT/*.log $ROOT/*.out $OUT/ 2>/dev/null
  # D-Bus activated FUSE mounts (document portal, gvfs) outlive the bus.
  for m in $ROOT/run/doc $ROOT/run/gvfs; do mountpoint -q $m && fusermount3 -u $m 2>/dev/null; done
  rm -rf $ROOT
  exit $rc
fi

# ---- inside the private session bus
exec 2>>$OUT/stderr.log   # dbus-daemon activation chatter and compositor logs
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill $p 2>/dev/null; done; }
trap cleanup EXIT
bg() { "$@" & PIDS+=($!); }
approvals() { cat $ROOT/approved.log 2>/dev/null | wc -l; }
MI="python3 $E2E/mutter_input.py"
approver() {  # (re)start approve_portal.py with the given extra arguments
  [ -n "${AP:-}" ] && kill $AP 2>/dev/null
  python3 $E2E/approve_portal.py --key "$MI key" --click "$MI click" --screen ${W}x$H+$TOP \
    --log $ROOT/approved.log "$@" >>$ROOT/approve.log 2>&1 &
  AP=$!; PIDS+=($AP)
}
probe() { tail -n 1 $ROOT/probe.out; }
ctest() { (cd $CL && timeout 90 cargo test -q -p freefall-linux --lib "portal::tests::$1" -- --ignored --nocapture 2>&1) | grep -E "displays|streams|frame|panicked|Err|Pick the window|test result"; }

export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_DESKTOP=gnome XDG_SESSION_TYPE=wayland NO_AT_BRIDGE=0 GDK_BACKEND=wayland PATH=$HOME/.cargo/bin:$PATH
unset DISPLAY WAYLAND_DISPLAY
bg pipewire >$ROOT/pw.log 2>&1; sleep 1
bg wireplumber >$ROOT/wp.log 2>&1; sleep 1
bg /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1
gsettings set org.gnome.desktop.interface toolkit-accessibility true
bg gnome-shell --headless --wayland --no-x11 --wayland-display wayland-ff --virtual-monitor ${W}x$H >$ROOT/shell.log 2>&1
for i in $(seq 1 40); do [ -S $XDG_RUNTIME_DIR/wayland-ff ] && break; sleep 0.5; done
sleep 3
export WAYLAND_DISPLAY=wayland-ff
dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_CONFIG_HOME XDG_STATE_HOME \
  XDG_DATA_HOME XDG_CACHE_HOME XDG_SESSION_TYPE GDK_BACKEND
bg /usr/libexec/xdg-desktop-portal-gnome >$ROOT/xdpg.log 2>&1; sleep 2
bg /usr/libexec/xdg-desktop-portal -r >$ROOT/xdp.log 2>&1; sleep 2
echo "gnome-shell $(busctl --user get-property org.gnome.Shell /org/gnome/Shell org.gnome.Shell ShellVersion) on $WAYLAND_DISPLAY"

# Fixture first: the fullscreen probe then covers it, so pointer motion lands
# on the probe. Window streams still show the covered fixture.
bg python3 $CL/linux/fixtures/gtk_fixture.py 900 >$ROOT/fx.out 2>&1; sleep 2
bg python3 $E2E/probe_window.py 900 >$ROOT/probe.out 2>&1; sleep 2
busctl --user set-property org.gnome.Shell /org/gnome/Shell org.gnome.Shell OverviewActive b false  # startup overview
approver

echo "== 1 portal capture (monitor picker approved), then again with the restore token"
FREEFALL_PORTAL_JPEG=$OUT/gnome.jpg ctest live_portal_capture
echo "approvals: $(approvals); token: $(ls $XDG_STATE_HOME/freefall/)"
A=$(approvals); ctest live_portal_capture; echo "second run new approvals: $(( $(approvals) - A ))"

echo "== 2 brain + client dry-run"
(cd $HOME/ff-check && exec $HOME/ff-venv/bin/freefall serve --provider fake:demo --decider local --port 8861 >$ROOT/brain.log 2>&1) & PIDS+=($!)
sleep 4
A=$(approvals); timeout 60 $BIN --brain ws://127.0.0.1:8861/v1/session --text "show me a dry run" --seconds 20 2>&1 | tail -n 7
echo "new approvals: $(( $(approvals) - A ))"

echo "== 3 RemoteDesktop input (pointer to the middle of the screen)"
# Mutter moves the pointer for absolute motion without a motion event to the
# surface below, so the probe reads the position after a +3,+3 nudge.
for run in 1 2; do
  $MI move -300 -200 >/dev/null; sleep 0.5
  B=$(probe); A=$(approvals); ctest live_portal_input; sleep 0.5
  $MI move 3 3 >/dev/null; sleep 0.5
  echo "run $run: probe $B -> after portal move and +3,+3: $(probe) (expect 643 403); new approvals $(( $(approvals) - A ))"
done

echo "== 4 Private mode: window picker, Freefall Fixture"
approver --pick "Freefall Fixture"
A=$(approvals); FREEFALL_PORTAL_PRIVATE=gtk_fixture.py FREEFALL_PORTAL_JPEG=$OUT/gnome-private.jpg ctest live_portal_capture
echo "new approvals: $(( $(approvals) - A ))"

# Fail closed: the user approves another app's window (the probe) for the
# fixture. The AT-SPI size check must refuse it before any frame is used.
echo "== 4b Private mode, wrong pick: Freefall Probe approved for the fixture"
approver --pick "Freefall Probe"
A=$(approvals); FREEFALL_PORTAL_PRIVATE=gtk_fixture.py FREEFALL_PORTAL_WRONG_PICK=1 ctest live_portal_capture
echo "new approvals: $(( $(approvals) - A ))"
approver --pick "Freefall Fixture"

# Element #2 is "Say hello": GTK's client-side title bar puts its close button first.
echo "== 5 Background + Private vs the brain: press element #2 (Say hello)"
printf 'say "pressing Say hello"\nclick #2\ndone "pressed"\n' >$ROOT/script.txt
(cd $HOME/ff-check && FREEFALL_FAKE_SCRIPT_FILE=$ROOT/script.txt exec $HOME/ff-venv/bin/freefall serve --provider fake:script --decider local --port 8862 >$ROOT/brain2.log 2>&1) & PIDS+=($!)
sleep 4
N=$(wc -l < $ROOT/fx.out)
timeout 90 $BIN --brain ws://127.0.0.1:8862/v1/session --mode background --private gtk_fixture.py --text "press Say hello" --seconds 20 2>&1 | tail -n 5
echo "fixture events: $(tail -n +$((N+1)) $ROOT/fx.out | tr '\n' ' ')"
echo "== 5b Private vs the brain, wrong pick: no frame may reach the brain"
approver --pick "Freefall Probe"
(cd $HOME/ff-check && FREEFALL_FAKE_SCRIPT_FILE=$ROOT/script.txt exec $HOME/ff-venv/bin/freefall serve --provider fake:script --decider local --port 8863 >$ROOT/brain3.log 2>&1) & PIDS+=($!)
sleep 4
N=$(wc -l < $ROOT/fx.out)
timeout 90 $BIN --brain ws://127.0.0.1:8863/v1/session --mode background --private gtk_fixture.py --text "press Say hello" --seconds 20 2>&1 | tail -n 3
echo "exit: ${PIPESTATUS[0]}; fixture events: $(tail -n +$((N+1)) $ROOT/fx.out | tr '\n' ' ')(none expected); brain log lines besides "listening": $(grep -vc listening $ROOT/brain3.log) (0 expected)"
echo "== approver"; grep -E "pressed|picked|clicked|key|turned" $ROOT/approve.log | sort | uniq -c
