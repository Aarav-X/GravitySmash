#!/bin/bash
# Headless KDE Plasma 6: kwin_wayland --virtual + xdg-desktop-portal-kde + PipeWire.
# The portal dialogs are approved by approve_portal.py (AT-SPI, plus Space
# through Xwayland's XTest where AT-SPI cannot select a screen card).
#
# Needs: the vgem module (sudo modprobe vgem: KWin's virtual backend renders
# with OpenGL on it; without it KWin falls back to QPainter and its screencast
# refuses to stream) and passwordless sudo for setpriv, which starts KWin as
# this user with the extra `video` group. Nothing else on the machine changes.
#
#   e2e_kde.sh            OUT=/tmp/ffkde-out (JPEGs and logs)
set -u
CL=$HOME/ff-check/clients
E2E=$CL/scripts/linux-e2e
BIN=$CL/target/debug/freefall-linux
OUT=${OUT:-/tmp/ffkde-out}

if [ -z "${FF_INNER:-}" ]; then
  export PATH=$HOME/.cargo/bin:$PATH
  (cd $CL && cargo build -q -p freefall-linux && cargo test -q -p freefall-linux --lib --no-run 2>&1 | tail -n 3)
  lsmod | grep -q '^vgem' || sudo -n modprobe vgem || { echo "vgem missing: KWin would not composite with OpenGL"; exit 1; }
  ROOT=$(mktemp -d /tmp/ffkde.XXXX); mkdir -p $ROOT/{run,config,state,data,cache} $OUT; chmod 700 $ROOT/run
  # Private XDG dirs: the portal token, KWin config and permission store stay in $ROOT.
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
approver() {  # (re)start approve_portal.py with the given extra arguments
  [ -n "${AP:-}" ] && kill $AP 2>/dev/null
  python3 $E2E/approve_portal.py --key "xdotool key" --log $ROOT/approved.log "$@" >>$ROOT/approve.log 2>&1 &
  AP=$!; PIDS+=($AP)
}
probe() { tail -n 1 $ROOT/probe.out; }
ctest() { (cd $CL && timeout 90 cargo test -q -p freefall-linux --lib "portal::tests::$1" -- --ignored --nocapture 2>&1) | grep -E "displays|streams|frame|panicked|Err|Pick the window|test result"; }

# A real Plasma session sets the menu prefix; without it KService finds no
# desktop files and KWin refuses xdg-desktop-portal-kde the screencast protocol.
export XDG_MENU_PREFIX=plasma- XDG_CURRENT_DESKTOP=KDE XDG_SESSION_DESKTOP=KDE XDG_SESSION_TYPE=wayland \
       KDE_FULL_SESSION=true KDE_SESSION_VERSION=6 QT_QPA_PLATFORM=wayland \
       QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1 QT_ACCESSIBILITY=1 NO_AT_BRIDGE=0 GDK_BACKEND=wayland PATH=$HOME/.cargo/bin:$PATH
unset DISPLAY WAYLAND_DISPLAY
bg pipewire >$ROOT/pw.log 2>&1; sleep 1
bg wireplumber >$ROOT/wp.log 2>&1; sleep 1
bg /usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1
sudo -n setpriv --reuid=$(id -u) --regid=$(id -g) --groups=$(id -G | tr " " ","),$(getent group video | cut -d: -f3) -- \
  env $(env | grep -E "^(XDG_|DBUS_SESSION|QT_|KDE_|HOME=|PATH=|USER=|LOGNAME=|LANG=|NO_AT_BRIDGE)") \
  kwin_wayland --virtual --width 1280 --height 800 --no-lockscreen --xwayland --socket wayland-ff >$ROOT/kwin.log 2>&1 &
SUDO=$!; sleep 1; KWIN=$(pgrep -P $SUDO -x kwin_wayland); PIDS+=($KWIN)
for i in $(seq 1 30); do [ -S $XDG_RUNTIME_DIR/wayland-ff ] && break; sleep 0.5; done
export WAYLAND_DISPLAY=wayland-ff
# KWin's Xwayland display (started on demand): xdotool's XTest reaches
# Wayland windows through KWin's EIS once its "Remote Control" prompt is approved.
sleep 1; export DISPLAY=:$(sudo -n ss -xlpn | grep "pid=$KWIN," | grep -oE "X11-unix/X[0-9]+" | head -n 1 | grep -oE "[0-9]+$")
dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY XDG_CURRENT_DESKTOP XDG_MENU_PREFIX XDG_RUNTIME_DIR XDG_CONFIG_HOME \
  XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME QT_QPA_PLATFORM QT_LINUX_ACCESSIBILITY_ALWAYS_ON XDG_SESSION_TYPE KDE_FULL_SESSION KDE_SESSION_VERSION
# Software Qt Quick: the portal's Qt segfaults probing GPU nodes it cannot open.
QT_QUICK_BACKEND=software LIBGL_ALWAYS_SOFTWARE=1 bg /usr/lib/x86_64-linux-gnu/libexec/xdg-desktop-portal-kde >$ROOT/xdpk.log 2>&1; sleep 2
bg /usr/libexec/xdg-desktop-portal -r >$ROOT/xdp.log 2>&1; sleep 2
echo "KWin $(qdbus6 org.kde.KWin /KWin org.kde.KWin.supportInformation 2>/dev/null | grep -E '^Compositing Type|OpenGL renderer string' | tr '\n' ' ')on $WAYLAND_DISPLAY, Xwayland $DISPLAY"

# Fixture first: the fullscreen probe then covers it, so pointer motion lands
# on the probe. Window streams still show the covered fixture.
bg python3 $CL/linux/fixtures/gtk_fixture.py 900 >$ROOT/fx.out 2>&1; sleep 2
bg python3 $E2E/probe_window.py 900 >$ROOT/probe.out 2>&1; sleep 2
approver

echo "== 1 portal capture (monitor picker approved), then again with the restore token"
FREEFALL_PORTAL_JPEG=$OUT/kde.jpg ctest live_portal_capture
echo "approvals: $(approvals); token: $(ls $XDG_STATE_HOME/freefall/)"
A=$(approvals); ctest live_portal_capture; echo "second run new approvals: $(( $(approvals) - A ))"

echo "== 2 brain + client dry-run"
(cd $HOME/ff-check && exec $HOME/ff-venv/bin/freefall serve --provider fake:demo --decider local --port 8851 >$ROOT/brain.log 2>&1) & PIDS+=($!)
sleep 4
A=$(approvals); timeout 60 $BIN --brain ws://127.0.0.1:8851/v1/session --text "show me a dry run" --seconds 20 2>&1 | tail -n 7
echo "new approvals: $(( $(approvals) - A ))"

echo "== 3 RemoteDesktop input (pointer to the middle of the screen)"
for run in 1 2; do
  xdotool mousemove_relative -- -300 -200; sleep 1
  B=$(probe); A=$(approvals); ctest live_portal_input; sleep 1
  echo "run $run: probe $B -> $(probe); new approvals $(( $(approvals) - A ))"
done

echo "== 4 Private mode: window picker, Freefall Fixture"
approver --pick "Freefall Fixture"
A=$(approvals); FREEFALL_PORTAL_PRIVATE=gtk_fixture.py FREEFALL_PORTAL_JPEG=$OUT/kde-private.jpg ctest live_portal_capture
echo "new approvals: $(( $(approvals) - A ))"

# Fail closed: the user approves another app's window (the probe) for the
# fixture. The AT-SPI size check must refuse it before any frame is used.
echo "== 4b Private mode, wrong pick: Freefall Probe approved for the fixture"
approver --pick "Freefall Probe"
A=$(approvals); FREEFALL_PORTAL_PRIVATE=gtk_fixture.py FREEFALL_PORTAL_WRONG_PICK=1 ctest live_portal_capture
echo "new approvals: $(( $(approvals) - A ))"
approver --pick "Freefall Fixture"

# Element #1 is "Say hello" here: KWin draws the title bar (on GNOME the GTK
# client-side title bar puts a close button first, so it is #2 there).
echo "== 5 Background + Private vs the brain: press element #1 (Say hello)"
printf 'say "pressing Say hello"\nclick #1\ndone "pressed"\n' >$ROOT/script.txt
(cd $HOME/ff-check && FREEFALL_FAKE_SCRIPT_FILE=$ROOT/script.txt exec $HOME/ff-venv/bin/freefall serve --provider fake:script --decider local --port 8852 >$ROOT/brain2.log 2>&1) & PIDS+=($!)
sleep 4
N=$(wc -l < $ROOT/fx.out)
timeout 90 $BIN --brain ws://127.0.0.1:8852/v1/session --mode background --private gtk_fixture.py --text "press Say hello" --seconds 20 2>&1 | tail -n 5
echo "fixture events: $(tail -n +$((N+1)) $ROOT/fx.out | tr '\n' ' ')"
echo "== 5b Private vs the brain, wrong pick: no frame may reach the brain"
approver --pick "Freefall Probe"
(cd $HOME/ff-check && FREEFALL_FAKE_SCRIPT_FILE=$ROOT/script.txt exec $HOME/ff-venv/bin/freefall serve --provider fake:script --decider local --port 8853 >$ROOT/brain3.log 2>&1) & PIDS+=($!)
sleep 4
N=$(wc -l < $ROOT/fx.out)
timeout 90 $BIN --brain ws://127.0.0.1:8853/v1/session --mode background --private gtk_fixture.py --text "press Say hello" --seconds 20 2>&1 | tail -n 3
echo "exit: ${PIPESTATUS[0]}; fixture events: $(tail -n +$((N+1)) $ROOT/fx.out | tr '\n' ' ')(none expected); brain log lines besides "listening": $(grep -vc listening $ROOT/brain3.log) (0 expected)"
echo "== approver"; grep -E "pressed|picked|key|turned" $ROOT/approve.log | sort | uniq -c
