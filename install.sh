#!/usr/bin/env bash
# Run once on the Raspberry Pi from inside this folder:  bash install.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

sudo apt-get update
sudo apt-get install -y python3-venv git
# the window is drawn with Qt (PySide6) in the Inter typeface; no browser needed
sudo apt-get install -y fonts-inter || true
sudo apt-get install -y python3-pyside6.qtwidgets python3-pyside6.qtgui python3-pyside6.qtcore qt6-wayland || true

python3 -m venv --system-site-packages "$DIR/.venv"
"$DIR/.venv/bin/pip" install --upgrade pip
"$DIR/.venv/bin/pip" install "pymodbus>=3.6" pyserial
# use the system PySide6 if apt had it, otherwise get it from PyPI
"$DIR/.venv/bin/python" -c "import PySide6.QtWidgets" 2>/dev/null || "$DIR/.venv/bin/pip" install PySide6-Essentials

# access to USB/RS-485 serial adapters
sudo usermod -aG dialout "$USER"

chmod +x "$DIR/run.sh" "$DIR"/*.py
[ -f "$DIR/config.json" ] || cp "$DIR/config.default.json" "$DIR/config.json"
mkdir -p "$DIR/data/sensors" "$HOME/.local/share/applications"

# remove launchers left by the first version
rm -f "$DIR/rizobox-logger.desktop"

LAUNCHER="$HOME/.local/share/applications/rizobox-logger.desktop"
cat > "$LAUNCHER" <<DESKTOP
[Desktop Entry]
Type=Application
Version=1.0
Name=Rizobox Sensors
Comment=Live soil sensor readings, daily CSV pushed to GitHub
Exec=/bin/bash "$DIR/run.sh"
Path=$DIR
Icon=$DIR/assets/rizobox.png
Terminal=false
Categories=Utility;
DESKTOP

if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$LAUNCHER" || true; fi
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
mkdir -p "$DESKTOP_DIR"
cp "$LAUNCHER" "$DESKTOP_DIR/rizobox-logger.desktop"
chmod +x "$LAUNCHER" "$DESKTOP_DIR/rizobox-logger.desktop"
gio set "$DESKTOP_DIR/rizobox-logger.desktop" metadata::trusted true 2>/dev/null || true
# open desktop launchers on double-click without the "Execute?" question
CONF="$HOME/.config/libfm/libfm.conf"
if [ -f "$CONF" ]; then
    if grep -q '^quick_exec=' "$CONF"; then sed -i 's/^quick_exec=.*/quick_exec=1/' "$CONF"
    elif grep -q '^\[config\]' "$CONF"; then sed -i '/^\[config\]/a quick_exec=1' "$CONF"
    else printf '\n[config]\nquick_exec=1\n' >> "$CONF"; fi
else
    mkdir -p "$(dirname "$CONF")" && printf '[config]\nquick_exec=1\n' > "$CONF"
fi

echo
echo "Installed. Double-click the Rizobox icon on the desktop (also in the menu, Accessories)."
echo "Log out and back in once (for serial port access)."
echo "If the app doesn't open, see $DIR/app.log or run: bash $DIR/run.sh"
