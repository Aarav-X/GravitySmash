#!/bin/sh
# macOS integration check. Run after make app-stable on a local signing machine.
set -eu
cd "$(dirname "$0")/.."
unset FREEFALL_SIGN_ID FREEFALL_LOCAL_SIGN
app=build/Freefall.app
requirement() {
  codesign --verify --strict "$app"
  codesign -d -r- "$app" 2>&1 | grep '^designated => .*certificate leaf'
}
before="$(requirement)"
scripts/bundle.sh
after="$(requirement)"
[ "$before" = "$after" ] || { echo "Freefall signing identity changed" >&2; exit 1; }
