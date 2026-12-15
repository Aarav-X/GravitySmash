#!/bin/sh
# End-to-end for `menu "Menu > Item"` (issue #130): real brain with the
# scripted fake model + freefall-client in background mode + FixtureApp.
#
#   1. menu "File > Export > As Text"  -> opened-label reads "Exported as Text"
#   2. menu "Edit > Clear Results"     -> opened-label back to "Nothing opened"
#   3. menu "File > Send…"             -> the brain asks first; the client
#                                         answers no, so nothing is sent
#
# Menu items are pressed through accessibility: no input event is posted, the
# real pointer never moves and FixtureApp never comes to the front.
#
#   PYTHON=/path/to/venv/python app/scripts/e2e_menu.sh
#
# Needs: Python with the brain's deps, a debug build
# (swift build --product freefall-client) and build/FixtureApp.app (scripts/bundle.sh).
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/app"
PY="${PYTHON:-python3}"
FREEFALL_CLIENT="$APP/.build/debug/freefall-client"
LOG="${E2E_LOG:-$ROOT/.scratch/e2e-menu}"
PORT="${FREEFALL_PORT:-8797}"
export FREEFALL_PORT="$PORT"
mkdir -p "$LOG"
cleanup() {
  [ -n "${CLIENTPID:-}" ] && kill "$CLIENTPID" 2>/dev/null || true
  [ -n "${BRAINPID:-}" ] && kill "$BRAINPID" 2>/dev/null || true
  pkill -x FixtureApp 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "== brain: freefall serve with the scripted fake model (one script per task)"
PYTHONPATH="$ROOT/src" "$PY" -c '
import sys
from freefall.providers.fake import FakeProvider
import freefall.server.session as session
script = FakeProvider(script=[
    "menu \"File > Export > As Text\"\ndone \"exported\"\n",
    "menu \"Edit > Clear Results\"\ndone \"cleared\"\n",
    "menu \"File > Send…\"\ndone \"sent\"\n",
])
session.get_provider = lambda *_: script
from freefall.cli import main
sys.exit(main())
' serve --port "$PORT" --provider fake:scripted --decider local >"$LOG/brain.log" 2>&1 &
BRAINPID=$!
sleep 2

echo "== FixtureApp (opened in the background, never activated)"
pkill -x FixtureApp 2>/dev/null || true
open -g -n "$APP/build/FixtureApp.app"
sleep 2
FRONT_BEFORE="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"

echo "== freefall-client connect --mode background --target-app FixtureApp --capture app --confirm no"
"$FREEFALL_CLIENT" connect --brain "ws://127.0.0.1:$PORT" --mode background --target-app FixtureApp --capture app \
  --confirm no --once 60 >"$LOG/freefall-client.log" 2>&1 &
CLIENTPID=$!
sleep 4

read_label() { "$FREEFALL_CLIENT" read --app FixtureApp --id "$1"; }
task() {
  "$PY" "$APP/scripts/brain_ctl.py" run_task "$1" >>"$LOG/tasks.json"
  sleep 1
}
FAIL=0
# Reads an element until it shows the expected text (AX updates can lag the press), up to 3 s.
check() {
  got=""
  for _ in 1 2 3 4 5 6; do
    got="$(read_label "$1" || true)"
    [ "$got" = "$2" ] && break
    sleep 0.5
  done
  if [ "$got" = "$2" ]; then echo "   ok   $1: [$got]"; else echo "   FAIL $1: [$got], expected [$2]"; FAIL=1; fi
}

echo "== 1. a submenu item"
task "export the results as text"
check opened-label "Exported as Text"

echo "== 2. clear the results"
task "clear the results"
check opened-label "Nothing opened"
check result-label "No search yet"

echo "== 3. File > Send… asks first (answered no)"
task "send the message"
check send-state "Not sent"
if grep -q "confirm" "$LOG/freefall-client.log"; then echo "   ok   the brain asked before File > Send…"; else echo "   FAIL no confirmation for File > Send…"; FAIL=1; fi

FRONT_AFTER="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"
echo "== client log"
grep -E "cmd |confirm|safety" "$LOG/freefall-client.log" || true
echo "== frontmost before=[$FRONT_BEFORE] after=[$FRONT_AFTER]"
[ "$FRONT_AFTER" != "FixtureApp" ] || { echo "   FAIL FixtureApp came to the front"; FAIL=1; }
if [ "$FAIL" = 0 ]; then
  echo "PASS"
else
  echo "FAIL"
  exit 1
fi
