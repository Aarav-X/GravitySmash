#!/bin/sh
# Capture Freefall UI screenshots into ../.scratch/ui/, each cropped to a
# Freefall-owned window (the demo stage or an app window), never the desktop.
#
#   scripts/ui-shots.sh [overlay|windows|all] [en|zh-Hans|zh-Hant]
#
# Uses `freefall-client overlay-demo` (own backdrop, no input injected) and
# `FreefallApp --shot NAME` (renders one window offscreen-safe and exits).
set -eu
cd "$(dirname "$0")/.."
WHAT="${1:-all}"
LANGUAGE_TAG="${2:-en}"
case "$LANGUAGE_TAG" in
  en|zh-Hans|zh-Hant) ;;
  *) echo "Unknown app language: $LANGUAGE_TAG" >&2; exit 1 ;;
esac
OUT="../.scratch/ui"
if [ -n "${2:-}" ]; then OUT="$OUT/$LANGUAGE_TAG"; fi
mkdir -p "$OUT"

# A private bundle keeps shot preferences and languages out of the installed
# app and the Swift test runner. Run the same resource build as bundle.sh.
TMP="$(mktemp -d -t freefall-shots)"
trap 'rm -rf "$TMP"' EXIT
FRAME="$TMP/frame"
PREFERRED_LANGUAGES="(\"$LANGUAGE_TAG\")"

shot_bundle() {
  set -e
  contents="$TMP/$1.app/Contents"
  mkdir -p "$contents/MacOS"
  cp ".build/debug/$1" "$contents/MacOS/$1"
  cp Resources/Freefall-Info.plist "$contents/Info.plist"
  plutil -replace CFBundleIdentifier -string "ai.freefall.shots.$1" "$contents/Info.plist"
  plutil -replace CFBundleExecutable -string "$1" "$contents/Info.plist"
  "${PYTHON:-python3}" scripts/localize.py "$contents/Resources"
  echo "$contents/MacOS/$1"
}

require_frame() {  # shot theme preview_pid
  if [ ! -s "$FRAME" ]; then
    printf 'Cannot capture %s (%s, %s): the preview did not report a window or frame in time.\n' \
      "$1" "$2" "$LANGUAGE_TAG" >&2
    # With set -e the caller won't reach its normal wait on timeout.
    kill "$3" 2>/dev/null || true
    wait "$3" 2>/dev/null || true
    return 1
  fi
}

shot_overlay() {  # state theme delay
  : > "$FRAME"
  "$FREEFALL_CLIENT" overlay-demo --state "$1" --theme "$2" --seconds "$(echo "$3 + 1.5" | bc)" --frame-file "$FRAME" -AppleLanguages "$PREFERRED_LANGUAGES" >/dev/null 2>&1 &
  pid=$!
  sleep "$3"
  require_frame "overlay-$1" "$2" "$pid"
  screencapture -x -R "$(cat "$FRAME")" "$OUT/overlay-$1-$2.png"
  wait "$pid" 2>/dev/null || true
  echo "$OUT/overlay-$1-$2.png"
}

shot_sheet() {  # theme
  : > "$FRAME"
  "$FREEFALL_CLIENT" overlay-demo --sheet --theme "$1" --seconds 3.5 --frame-file "$FRAME" -AppleLanguages "$PREFERRED_LANGUAGES" >/dev/null 2>&1 &
  pid=$!
  sleep 2
  require_frame buddy-states "$1" "$pid"
  screencapture -x -o -l "$(cat "$FRAME")" "$OUT/buddy-states-$1.png"
  wait "$pid" 2>/dev/null || true
  echo "$OUT/buddy-states-$1.png"
}

shot_window() {  # name theme
  : > "$FRAME"
  "$APP" --shot "$1" --theme "$2" --frame-file "$FRAME" -AppleLanguages "$PREFERRED_LANGUAGES" >/dev/null 2>&1 &
  pid=$!
  sleep 2.5
  # Allow a slow first launch without delaying a window that's already ready.
  for attempt in 1 2 3 4 5; do
    if [ -s "$FRAME" ]; then break; fi
    sleep 0.2
  done
  require_frame "$1" "$2" "$pid"
  screencapture -x -o -l "$(cat "$FRAME")" "$OUT/$1-$2.png"
  wait "$pid" 2>/dev/null || true
  echo "$OUT/$1-$2.png"
}

if [ "$WHAT" = overlay ] || [ "$WHAT" = all ]; then
  FREEFALL_CLIENT="$(shot_bundle freefall-client)"
  for theme in light dark; do shot_sheet "$theme"; done
  shot_overlay listening light 1.6
  shot_overlay thinking light 1.6
  shot_overlay working light 1.05
  shot_overlay waiting light 2.4
  shot_overlay waiting dark 2.4
  shot_overlay paused light 1.6
  shot_overlay error light 1.0
  shot_overlay done light 2.0
fi
if [ "$WHAT" = windows ] || [ "$WHAT" = all ]; then
  APP="$(shot_bundle FreefallApp)"
  for theme in light dark; do
    for w in popover popover-demo onboarding onboarding-model onboarding-share onboarding-permissions onboarding-voice onboarding-modes onboarding-try disclosure settings history; do shot_window "$w" "$theme"; done
  done
fi
