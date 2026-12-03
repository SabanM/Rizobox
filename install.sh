#!/usr/bin/env bash
# Run once on the Raspberry Pi from inside this folder:  bash install.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

sudo apt-get update
sudo apt-get install -y python3-tk python3-venv git
# the app window is shown by Chromium (preinstalled on Raspberry Pi OS) in the Inter typeface
sudo apt-get install -y fonts-inter || true
command -v chromium >/dev/null || command -v chromium-browser >/dev/null || \
    sudo apt-get install -y chromium || sudo apt-get install -y chromium-browser || true

python3 -m venv --system-site-packages "$DIR/.venv"
"$DIR/.venv/bin/pip" install --upgrade pip
"$DIR/.venv/bin/pip" install "pymodbus>=3.6" pyserial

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
Icon=utilities-system-monitor
Terminal=false
Categories=Utility;
DESKTOP

if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$LAUNCHER" || true; fi
cp "$LAUNCHER" "$HOME/Desktop/rizobox-logger.desktop"
chmod +x "$LAUNCHER" "$HOME/Desktop/rizobox-logger.desktop"
gio set "$HOME/Desktop/rizobox-logger.desktop" metadata::trusted true 2>/dev/null || true

echo
echo "Installed. Launcher: ~/Desktop/rizobox-logger.desktop and the menu (Accessories)."
echo "Log out and back in once (for serial port access)."
echo "If the app doesn't open, see $DIR/app.log or run: bash $DIR/run.sh"
