#!/usr/bin/env bash
# Linux end-to-end test of the Wayland capture path: headless Sway (wlroots,
# pixman renderer, no GPU and no input devices), PipeWire with WirePlumber,
# xdg-desktop-portal with the wlr backend (no output picker), the real
# freefall-linux binary built with --features pipewire, and the real brain
# with the scripted fake model. The run passes only when screen frames from
# the portal reach the brain with the size and colour of the Sway output.
# Runs on Linux only (CI: ubuntu-latest). Nothing on a real screen is
# captured: everything runs in a private runtime directory, config
# directory and D-Bus session. Each run has its own scratch directory (logs,
# Sway and portal config, brain data) from mktemp and its own brain port, so
# runs from one checkout can overlap. The scratch directory is removed when
# the run passes and kept, with its path printed, when it fails.
#
# Ubuntu packages:
#   sudo apt-get install -y sway swaybg xdg-desktop-portal xdg-desktop-portal-wlr \
#     pipewire wireplumber dbus libpipewire-0.3-dev clang
#
# FREEFALL_PYTHON must be a Python with the brain installed. Set
# FREEFALL_LINUX_BIN to test a client binary that is already built.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
# The Sway output, at a fixed size, filled with a known colour.
WIDTH=1280
HEIGHT=800
BACKGROUND='#ff8800'

fail() {
  echo "e2e-wayland: FAIL: $*" >&2
  exit 1
}

if [ "$(uname -s)" != "Linux" ]; then
  echo "e2e-wayland.sh runs on Linux only" >&2
  exit 2
fi
if [ -z "${FREEFALL_PYTHON:-}" ]; then
  echo "set FREEFALL_PYTHON to a Python with the brain installed" >&2
  exit 2
fi

# Re-run inside a private D-Bus session, with a private runtime directory
# (Wayland, PipeWire and Sway IPC sockets) and config directory.
if [ -z "${FREEFALL_E2E_INNER:-}" ]; then
  for tool in sway swaybg pipewire wireplumber dbus-run-session dbus-send; do
    command -v "$tool" >/dev/null || { echo "$tool not found: see the package list in $0" >&2; exit 2; }
  done
  if [ -z "${FREEFALL_LINUX_BIN:-}" ]; then
    cargo build --locked --manifest-path "$ROOT/clients/Cargo.toml" -p freefall-linux --features pipewire
    FREEFALL_LINUX_BIN="${CARGO_TARGET_DIR:-$ROOT/clients/target}/debug/freefall-linux"
  fi
  mkdir -p "$ROOT/.scratch"
  SCRATCH=$(mktemp -d "$ROOT/.scratch/linux-e2e-wayland.XXXXXXXX")
  mkdir -p "$SCRATCH/config"
  RUNTIME=$(mktemp -d "${TMPDIR:-/tmp}/freefall-e2e-wayland.XXXXXX")
  chmod 700 "$RUNTIME"
  status=0
  env -u WAYLAND_DISPLAY -u DISPLAY -u SWAYSOCK -u DBUS_SESSION_BUS_ADDRESS \
    FREEFALL_E2E_INNER=1 FREEFALL_E2E_SCRATCH="$SCRATCH" FREEFALL_LINUX_BIN="$FREEFALL_LINUX_BIN" \
    XDG_RUNTIME_DIR="$RUNTIME" XDG_CONFIG_HOME="$SCRATCH/config" \
    XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland \
    dbus-run-session -- "$0" "$@" || status=$?
  # Services the bus started (the document portal's FUSE mount in $RUNTIME)
  # exit a moment after the bus does.
  for _ in $(seq 50); do
    rm -rf "$RUNTIME" 2>/dev/null && break
    sleep 0.1
  done
  if [ "$status" -eq 0 ]; then
    rm -rf -- "$SCRATCH"
  else
    echo "e2e-wayland: logs kept in $SCRATCH" >&2
  fi
  exit "$status"
fi

SCRATCH=${FREEFALL_E2E_SCRATCH:?set by the outer run}

PIDS=()
cleanup() {
  local i
  for ((i = ${#PIDS[@]} - 1; i >= 0; i--)); do kill "${PIDS[i]}" 2>/dev/null || true; done
  for ((i = ${#PIDS[@]} - 1; i >= 0; i--)); do wait "${PIDS[i]}" 2>/dev/null || true; done
}
trap cleanup EXIT

show_logs() {
  local f
  for f in "$SCRATCH"/*.log; do
    echo "--- $(basename "$f") (last 20 lines)" >&2
    tail -n 20 "$f" >&2
  done
}

# wait_for SECONDS WHAT COMMAND...: polls COMMAND every 0.1 s.
wait_for() {
  local seconds=$1 what=$2
  shift 2
  for _ in $(seq $((seconds * 10))); do
    "$@" >/dev/null 2>&1 && return 0
    sleep 0.1
  done
  show_logs
  fail "timed out after ${seconds} s waiting for $what"
}

has_name() {
  dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus.NameHasOwner "string:$1" | grep -q 'boolean true'
}

# PipeWire and its session manager.
pipewire >"$SCRATCH/pipewire.log" 2>&1 &
PIDS+=($!)
wait_for 10 "the PipeWire socket" test -S "$XDG_RUNTIME_DIR/pipewire-0"
wireplumber >"$SCRATCH/wireplumber.log" 2>&1 &
PIDS+=($!)

# Headless Sway: one virtual output, software rendering, no seat devices.
cat >"$SCRATCH/sway.conf" <<EOF
output HEADLESS-1 resolution ${WIDTH}x${HEIGHT} position 0 0 bg $BACKGROUND solid_color
default_border none
EOF
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 \
  sway -c "$SCRATCH/sway.conf" >"$SCRATCH/sway.log" 2>&1 &
SWAY_PID=$!
PIDS+=("$SWAY_PID")
sway_ready() {
  local s
  for s in "$XDG_RUNTIME_DIR"/sway-ipc.*.sock; do
    [ -S "$s" ] || continue
    SWAYSOCK=$s swaymsg -t get_outputs -r 2>/dev/null | grep -q '"HEADLESS-1"' || continue
    echo "$s"
    return 0
  done
  return 1
}
wait_for 15 "Sway and its HEADLESS-1 output" sway_ready
SWAYSOCK=$(sway_ready)
WAYLAND_DISPLAY=$(cd "$XDG_RUNTIME_DIR" && ls wayland-* | grep -m1 -E '^wayland-[0-9]+$')
export SWAYSOCK WAYLAND_DISPLAY
# swaybg draws the background on its own; give it the first commit. Only
# this run's Sway counts: another run may have a swaybg of its own.
wait_for 10 "swaybg" pgrep -P "$SWAY_PID" -x swaybg
sleep 0.5
if command -v dbus-update-activation-environment >/dev/null; then
  dbus-update-activation-environment WAYLAND_DISPLAY SWAYSOCK XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_CONFIG_HOME
fi

# The portals: wlr serves ScreenCast and shares HEADLESS-1 without asking.
XDPW=""
XDP=""
for d in /usr/libexec /usr/lib/xdg-desktop-portal /usr/lib; do
  [ -z "$XDPW" ] && [ -x "$d/xdg-desktop-portal-wlr" ] && XDPW="$d/xdg-desktop-portal-wlr"
  [ -z "$XDP" ] && [ -x "$d/xdg-desktop-portal" ] && XDP="$d/xdg-desktop-portal"
done
[ -n "$XDPW" ] || fail "xdg-desktop-portal-wlr not found"
[ -n "$XDP" ] || fail "xdg-desktop-portal not found"
mkdir -p "$XDG_CONFIG_HOME/xdg-desktop-portal"
# ScreenCast from the wlr backend, whatever the system's sway-portals.conf says.
printf '[preferred]\ndefault=wlr\n' >"$XDG_CONFIG_HOME/xdg-desktop-portal/sway-portals.conf"
printf '[screencast]\nchooser_type=none\noutput_name=HEADLESS-1\n' >"$SCRATCH/xdpw.conf"
"$XDPW" -c "$SCRATCH/xdpw.conf" >"$SCRATCH/xdpw.log" 2>&1 &
PIDS+=($!)
wait_for 10 "xdg-desktop-portal-wlr on the bus" has_name org.freedesktop.impl.portal.desktop.wlr
"$XDP" -r >"$SCRATCH/xdg-desktop-portal.log" 2>&1 &
PIDS+=($!)
wait_for 15 "xdg-desktop-portal on the bus" has_name org.freedesktop.portal.Desktop

# The real brain with the scripted fake model. Every screen frame it accepts
# into its ring prints one line: FRAME width height mean-r mean-g mean-b.
"$FREEFALL_PYTHON" - "$SCRATCH/brain-data" >"$SCRATCH/brain.out" 2>"$SCRATCH/brain.log" <<'PY' &
import asyncio
import sys
from io import BytesIO

from PIL import Image, ImageStat
from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.server import Hub
from freefall.server import session as brain_session

accept = brain_session.Session.media


def media(self, msg):
    before = self.ring.seq
    accept(self, msg)
    frame = self.ring.newest()
    if msg[0] == 1 and frame is not None and self.ring.seq != before:
        with Image.open(BytesIO(frame.jpeg)) as im:
            r, g, b = (round(v) for v in ImageStat.Stat(im.convert("RGB")).mean)
        print(f"FRAME {frame.width} {frame.height} {r} {g} {b}", flush=True)


brain_session.Session.media = media


async def main():
    cfg = Config(provider="fake:demo", decider="fake", stt="fake:search", data_dir=sys.argv[1])
    async with serve(Hub(cfg).websocket, "127.0.0.1", 0, max_size=8 << 20, origins=[None]) as server:
        print(f"PORT {server.sockets[0].getsockname()[1]}", flush=True)
        await asyncio.Future()


asyncio.run(main())
PY
PIDS+=($!)
wait_for 30 "the brain to listen" grep -q '^PORT ' "$SCRATCH/brain.out"
PORT=$(sed -n 's/^PORT //p' "$SCRATCH/brain.out")

# The client, full screen, dry run: the portal stream, PipeWire frames, the brain.
echo "e2e-wayland: Sway output HEADLESS-1 on $WAYLAND_DISPLAY, brain on port $PORT"
client=0
timeout 60 "$FREEFALL_LINUX_BIN" --brain "ws://127.0.0.1:$PORT/v1/session" --text "show me a dry run" --seconds 10 \
  >"$SCRATCH/client.log" 2>&1 || client=$?
sleep 0.5
cat "$SCRATCH/client.log"

frames=$(grep -c '^FRAME ' "$SCRATCH/brain.out" || true)
if [ "$frames" -eq 0 ]; then
  show_logs
  fail "no screen frame reached the brain (client exit $client)"
fi
read -r _ w h r g b < <(grep -m1 '^FRAME ' "$SCRATCH/brain.out")
echo "e2e-wayland: $frames frames reached the brain; first: ${w}x$h, mean colour rgb($r, $g, $b)"
if [ "$client" -ne 0 ]; then
  show_logs
  fail "the client exited with $client"
fi
[ "$w" -eq "$WIDTH" ] && [ "$h" -eq "$HEIGHT" ] ||
  fail "frame is ${w}x$h, expected the ${WIDTH}x$HEIGHT output"
# #ff8800 after JPEG: strong red, medium green, no blue.
[ "$r" -ge 220 ] && [ "$g" -ge 110 ] && [ "$g" -le 165 ] && [ "$b" -le 40 ] ||
  fail "frame colour rgb($r, $g, $b) is not the $BACKGROUND background"
echo "e2e-wayland: OK"
