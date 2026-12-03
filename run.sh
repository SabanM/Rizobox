#!/usr/bin/env bash
# Launches the Rizobox logger with its own Python environment.
# Works from the desktop icon, a local terminal, or an SSH session
# (it then opens the window on the Pi's own screen).
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ -z "$DISPLAY" ]; then
    export DISPLAY=:0
    [ -z "$XDG_RUNTIME_DIR" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"
    [ -z "$XAUTHORITY" ] && [ -f "$HOME/.Xauthority" ] && export XAUTHORITY="$HOME/.Xauthority"
fi

if [ -t 1 ]; then
    # started from a terminal: show errors there too
    exec "$DIR/.venv/bin/python" "$DIR/rizobox_logger.py" "$@" 2>&1 | tee -a "$DIR/app.log"
else
    exec "$DIR/.venv/bin/python" "$DIR/rizobox_logger.py" "$@" >>"$DIR/app.log" 2>&1
fi
