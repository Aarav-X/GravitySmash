#!/usr/bin/env bash
set -euo pipefail

ROOT="${FREEFALL_ROOT:-$(cd "$(dirname "$(readlink -f "$0")")/../../.." && pwd)}"
PY="$ROOT/.venv/bin/python"
CLIENT="$ROOT/clients/target/release/freefall-linux"
VOICE="$ROOT/clients/linux/packaging/freefall_voice.py"
OVERLAY="$ROOT/clients/linux/overlay/freefall_overlay.py"
if [ -z "${FREEFALL_OVERLAY:-}" ] && [ -f "$OVERLAY" ]; then
  export FREEFALL_OVERLAY="$OVERLAY"
fi
PORT="${FREEFALL_PORT:-8765}"
BRAIN_URL="ws://127.0.0.1:${PORT}/v1/session"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/freefall"
BRAIN_LOG="$LOG_DIR/brain.log"

usage() {
  cat <<EOF
freefall - run the Freefall Linux client on this machine

  freefall                    interactive menu (talk or type)
  freefall --voice [flags]    record one spoken request, then run the client
  freefall [client flags]     start the brain if needed, then run the Linux client
  freefall demo               scripted offline dry run (no key, no network)
  freefall brain [flags]      run the brain only (freefall serve flags)
  freefall client [flags]     run the Linux client only (brain must be running)
  freefall doctor [flags]     check the setup on this machine
  freefall gui                open the desktop app (model, API keys, voice)
  freefall talk               toggle continuous voice in the desktop app

Client flags:
  --text TEXT                 the request to run
  --mode dry-run|background|guide|drive
  --private NAME|pid:N        capture and act on one app only
  --seconds N                 time limit for the task
  --drive-consent             allow drive mode to move the pointer and type (GUI asks once)
  --brain URL                 brain address (default $BRAIN_URL)

Modes: dry-run plans and posts nothing; guide explains and points and shows
drawings; background acts through accessibility on a Private target; drive
moves the pointer, clicks and types when started with --drive-consent. Esc
twice stops the agent on X11. On Wayland/Hyprland use the bind
ai.freefall.Freefall:freefall-stop (SUPER + SHIFT + Escape with the included
bind), or on other compositors the GlobalShortcuts portal shortcut.
EOF
}

port_open() {
  "$PY" -I -c 'import socket, sys; s = socket.socket(); s.settimeout(0.3); sys.exit(s.connect_ex(("127.0.0.1", int(sys.argv[1]))))' "$1"
}

need_build() {
  if [ ! -x "$PY" ] || [ ! -x "$CLIENT" ]; then
    echo "Freefall is not built yet. Run: $ROOT/clients/linux/packaging/install-arch.sh" >&2
    exit 1
  fi
}

load_keys() {
  if [ ! -x "$PY" ]; then
    return 0
  fi
  local exports
  exports=$("$PY" -I -m freefall.linux_desktop export 2>/dev/null || true)
  if [ -n "$exports" ]; then
    eval "$exports"
  fi
  if [ -z "${OPENROUTER_API_KEY:-}" ]; then
    local key
    key=$("$PY" -I -m freefall.linux_desktop opencode 2>/dev/null || true)
    if [ -n "$key" ]; then
      export OPENROUTER_API_KEY="$key"
    fi
  fi
}

wait_brain() {
  local pid="$1" port="$2" log="$3" i=0
  until port_open "$port"; do
    i=$((i + 1))
    if [ "$i" -gt 100 ] || ! kill -0 "$pid" 2>/dev/null; then
      echo "the brain did not start; see $log" >&2
      tail -n 20 "$log" >&2 || true
      return 1
    fi
    sleep 0.1
  done
}

run_client_with_brain() {
  need_build
  load_keys
  if port_open "$PORT"; then
    local rc=0
    "$CLIENT" --brain "$BRAIN_URL" "$@" || rc=$?
    return "$rc"
  fi
  mkdir -p "$LOG_DIR"
  "$PY" -m freefall.cli serve --host 127.0.0.1 --port "$PORT" >"$BRAIN_LOG" 2>&1 &
  local pid=$! rc=0
  trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT INT TERM
  wait_brain "$pid" "$PORT" "$BRAIN_LOG" || rc=1
  if [ "$rc" -eq 0 ]; then
    "$CLIENT" --brain "$BRAIN_URL" "$@" || rc=$?
  fi
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  trap - EXIT INT TERM
  return "$rc"
}

run_demo() {
  need_build
  local port=8766 log="$LOG_DIR/demo-brain.log"
  mkdir -p "$LOG_DIR"
  "$PY" -m freefall.cli serve --host 127.0.0.1 --port "$port" --provider fake:demo --decider local >"$log" 2>&1 &
  local pid=$! rc=0
  trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT INT TERM
  wait_brain "$pid" "$port" "$log" || rc=1
  if [ "$rc" -eq 0 ]; then
    echo "Offline demo: scripted model, dry-run."
    "$CLIENT" --brain "ws://127.0.0.1:$port/v1/session" --mode dry-run --text "show me a dry run" --seconds "${FREEFALL_DEMO_SECONDS:-30}" "$@" || rc=$?
  fi
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  trap - EXIT INT TERM
  return "$rc"
}

record_transcript() {
  need_build
  local wav text rc=0
  wav=$(mktemp "${TMPDIR:-/tmp}/freefall-voice.XXXXXX.wav")
  "$PY" "$VOICE" record "$wav" || rc=$?
  if [ "$rc" -ne 0 ]; then
    rm -f "$wav"
    return "$rc"
  fi
  echo "Transcribing..." >&2
  text=$("$PY" "$VOICE" transcribe "$wav" 2>/dev/null) || rc=$?
  rm -f "$wav"
  if [ "$rc" -ne 0 ] || [ -z "${text:-}" ]; then
    return 1
  fi
  printf '%s' "$text"
}

run_session() {
  local mode="$1" private="$2" text="$3"
  shift 3 || true
  local args=(--mode "$mode" --text "$text" --seconds "${FREEFALL_SECONDS:-60}")
  if [ -n "$private" ]; then
    args+=(--private "$private")
  fi
  if [ "$mode" = "drive" ]; then
    args+=(--drive-consent)
  fi
  args+=("$@")
  run_client_with_brain "${args[@]}"
}

run_voice() {
  local mode="$1" private="$2" text
  echo "Speak your request; silence stops, or press Enter."
  text=$(record_transcript) || return 1
  printf '\nHeard: %s\n' "$text"
  run_session "$mode" "$private" "$text"
}

doctor_cmd() {
  need_build
  load_keys
  "$PY" -m freefall.cli doctor "$@"
}

interactive_menu() {
  need_build
  while true; do
    printf '\nFreefall\n'
    printf '  1) Talk (dry-run)\n'
    printf '  2) Talk (guide)\n'
    printf '  3) Talk on one app (background)\n'
    printf '  4) Type a request\n'
    printf '  5) Offline demo (no key)\n'
    printf '  6) Doctor\n'
    printf '  0) Quit\n'
    read -r -p "Choose: " choice || return 0
    case "$choice" in
      1) run_voice dry-run "" || true ;;
      2) run_voice guide "" || true ;;
      3)
        read -r -p "App name or pid:N: " app
        if [ -n "$app" ]; then run_voice background "$app" || true; else echo "No app given."; fi
        ;;
      4)
        read -r -p "Request: " request
        if [ -z "$request" ]; then echo "No request given."; continue; fi
        read -r -p "Mode [dry-run/guide/background/drive] (dry-run): " mode
        mode=${mode:-dry-run}
        private=""
        if [ "$mode" = "background" ]; then
          read -r -p "App name or pid:N: " private
          if [ -z "$private" ]; then echo "Background needs an app name."; continue; fi
        fi
        if [ "$mode" = "drive" ]; then
          read -r -p "Allow Freefall to move the pointer, click and type? [y/N]: " ok
          case "$ok" in y|Y|yes|YES) ;; *) echo "Drive cancelled."; continue ;; esac
        fi
        run_session "$mode" "$private" "$request" || true
        ;;
      5) run_demo || true ;;
      6) doctor_cmd || true ;;
      0|q|Q) return 0 ;;
      *) echo "Enter a number." ;;
    esac
    printf 'Press Enter to return to the menu.'
    read -r _ || return 0
  done
}

case "${1:-}" in
  ""|-h|--help|help)
    if [ -t 0 ]; then
      interactive_menu
    else
      usage
    fi
    ;;
  --voice)
    shift
    need_build
    load_keys
    text=$(record_transcript) || exit 1
    printf '\nHeard: %s\n' "$text"
    args=(--text "$text" --seconds "${FREEFALL_SECONDS:-60}")
    rc=0
    run_client_with_brain "${args[@]}" "$@" || rc=$?
    exit "$rc"
    ;;
  demo)
    shift
    run_demo "$@"
    ;;
  brain)
    shift
    need_build
    load_keys
    exec "$PY" -m freefall.cli serve --host 127.0.0.1 --port "$PORT" "$@"
    ;;
  client)
    shift
    need_build
    exec "$CLIENT" --brain "$BRAIN_URL" "$@"
    ;;
  doctor)
    shift
    doctor_cmd "$@"
    ;;
  gui)
    shift
    need_build
    exec "${FREEFALL_GUI_PYTHON:-/usr/bin/python3}" "$ROOT/clients/linux/gui/freefall_gui.py" "$@"
    ;;
  talk)
    shift
    need_build
    exec "${FREEFALL_GUI_PYTHON:-/usr/bin/python3}" "$ROOT/clients/linux/gui/freefall_gui.py" --talk "$@"
    ;;
  *)
    need_build
    load_keys
    rc=0
    run_client_with_brain "$@" || rc=$?
    exit "$rc"
    ;;
esac
