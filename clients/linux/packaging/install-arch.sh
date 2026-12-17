#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
HOME_DIR=${HOME:?HOME is not set}
BIN="$HOME_DIR/.local/bin"
APPLICATIONS="$HOME_DIR/.local/share/applications"
ICONS="$HOME_DIR/.local/share/icons/hicolor/scalable/apps"
DESKTOP_NAME="ai.freefall.Freefall.desktop"
DESKTOP_FILE="$APPLICATIONS/$DESKTOP_NAME"

if ! grep -qiE '^ID(_LIKE)?="?[^"]*arch' /etc/os-release 2>/dev/null; then
  echo "install-arch.sh is for Arch Linux and Arch-based systems" >&2
  exit 2
fi

missing=()
for cmd in cargo rustc clang pkg-config; do
  command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
pkg-config --exists libpipewire-0.3 2>/dev/null || missing+=("libpipewire-0.3 (libpipewire)")
for pkg in at-spi2-core xdg-desktop-portal pipewire gtk4 libadwaita python-gobject librsvg gtk4-layer-shell wtype ydotool; do
  pacman -Q "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "Missing dependencies: ${missing[*]}" >&2
  echo "Install with: sudo pacman -S --needed rust clang pkgconf libpipewire at-spi2-core xdg-desktop-portal pipewire gtk4 libadwaita python-gobject librsvg gtk4-layer-shell wtype ydotool" >&2
  exit 1
fi

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv --quiet --python ">=3.12,<3.14" "$ROOT/.venv"
  else
    python3 -m venv "$ROOT/.venv"
  fi
fi
if command -v uv >/dev/null 2>&1; then
  uv pip install --quiet --python "$ROOT/.venv/bin/python" -e "$ROOT[voice,local-stt]"
else
  "$ROOT/.venv/bin/python" -m pip install --quiet --disable-pip-version-check -e "$ROOT[voice,local-stt]"
fi
if ! "$ROOT/.venv/bin/python" -c "from freefall.audio.local_speech import installed; raise SystemExit(0 if installed('whisper:small') else 1)" 2>/dev/null; then
  "$ROOT/.venv/bin/python" -m freefall.cli speech-model install whisper:small
fi

cargo build --locked --release --manifest-path "$ROOT/clients/Cargo.toml" -p freefall-linux --features pipewire

install -d "$BIN" "$APPLICATIONS" "$ICONS" "$HOME_DIR/.config/freefall"
chmod +x "$ROOT/clients/linux/packaging/freefall-launcher.sh" "$ROOT/clients/linux/packaging/freefall_voice.py" "$ROOT/clients/linux/gui/freefall_gui.py" "$ROOT/clients/linux/overlay/freefall_overlay.py"
ln -sfn "$ROOT/clients/linux/packaging/freefall-launcher.sh" "$BIN/freefall"
ln -sfn "$ROOT/clients/linux/gui/freefall_gui.py" "$BIN/freefall-gui"
ln -sfn "$ROOT/clients/linux/overlay/freefall_overlay.py" "$BIN/freefall-overlay"
mkdir -p "$HOME_DIR/.cache/freefall"
if pkg-config --exists gtk4 wayland-client 2>/dev/null; then
  cc -shared -fPIC -O2 -o "$HOME_DIR/.cache/freefall/ff-overlay-shim.so" "$ROOT/clients/linux/overlay/ff_overlay_shim.c" $(pkg-config --cflags --libs gtk4 wayland-client) || true
fi
install -m 0644 "$ROOT/clients/linux/packaging/freefall.svg" "$ICONS/freefall.svg"
gtk-update-icon-cache -f -t "$HOME_DIR/.local/share/icons/hicolor" >/dev/null 2>&1 || true

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Freefall
Comment=Open-source computer-use agent: full screen by default, Private mode for one app
Exec=$BIN/freefall-gui
Icon=freefall
Terminal=false
Categories=Utility;
StartupNotify=false
StartupWMClass=ai.freefall.Freefall
EOF
update-desktop-database "$APPLICATIONS" >/dev/null 2>&1 || true

if [ -d "$HOME_DIR/.config/hypr" ]; then
  BIND_FILE="$HOME_DIR/.config/hypr/freefall-binds.lua"
  cat > "$BIND_FILE" <<EOF
hl.bind("SUPER + SHIFT + Escape", hl.dsp.global("ai.freefall.Freefall:freefall-stop"))
hl.bind("SUPER + SHIFT + Space", hl.dsp.exec_cmd("$BIN/freefall-gui --talk"))
EOF
  HYPR_CONF="$HOME_DIR/.config/hypr/hyprland.lua"
  if [ -f "$HYPR_CONF" ] && ! grep -q "freefall-binds.lua" "$HYPR_CONF"; then
    printf '\npcall(dofile, "%s/freefall-binds.lua")\n' "$HOME_DIR/.config/hypr" >> "$HYPR_CONF"
  fi
  if command -v hyprctl >/dev/null 2>&1 && [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]; then
    hyprctl reload >/dev/null 2>&1 || true
  fi
fi

CONFIG="$HOME_DIR/.config/freefall/config.toml"
if [ ! -f "$CONFIG" ]; then
  cat > "$CONFIG" <<'EOF'
provider = "openrouter:google/gemini-3.1-flash-lite"
decider = "local"
stt = "whisper:small"
EOF
fi

echo "Installed $BIN/freefall and $BIN/freefall-gui"
echo "Desktop entry: $DESKTOP_FILE"
echo "Next: freefall-gui (desktop icon) or freefall gui"
echo "      freefall doctor"
echo "      freefall demo"
echo '      freefall --mode dry-run --text "show me a dry run"'
