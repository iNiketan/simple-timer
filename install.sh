#!/bin/sh
# Install Simple Timer for the current user (no root required).
# Usage: ./install.sh [--uninstall]
set -eu

APP_ID="io.github.simpletimer.Timer"
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PREFIX="${PREFIX:-$HOME/.local}"
APP_DIR="$PREFIX/lib/simple-timer"
BIN_DIR="$PREFIX/bin"
ICON_DIR="$PREFIX/share/icons/hicolor/scalable/apps"
APPS_DIR="$PREFIX/share/applications"
DESKTOP_FILE="$APPS_DIR/$APP_ID.desktop"
LAUNCHER="$APP_DIR/simple-timer"

refresh_caches() {
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t "$PREFIX/share/icons/hicolor" >/dev/null 2>&1 || true
    fi
}

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$DESKTOP_FILE" "$BIN_DIR/simple-timer" "$ICON_DIR/simple-timer.svg"
    rm -rf "$APP_DIR"
    refresh_caches
    echo "Removed Timer. Saved timers were left in ${XDG_DATA_HOME:-$HOME/.local/share}/simple-timer."
    exit 0
fi

PYTHON=${TIMER_PYTHON:-/usr/bin/python3}
if ! "$PYTHON" -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1; then
    echo "Timer needs PyGObject and GTK 3." >&2
    echo "Install them with: sudo apt install python3-gi gir1.2-gtk-3.0" >&2
    exit 1
fi

install -d "$APP_DIR" "$BIN_DIR" "$ICON_DIR" "$APPS_DIR"
install -m 755 "$HERE/simple-timer" "$LAUNCHER"
install -m 644 "$HERE/simple_timer.py" "$APP_DIR/simple_timer.py"
install -m 644 "$HERE/timer_core.py" "$APP_DIR/timer_core.py"
install -m 644 "$HERE/style.css" "$APP_DIR/style.css"
install -m 644 "$HERE/simple-timer.svg" "$ICON_DIR/simple-timer.svg"
rm -rf "$APP_DIR/__pycache__"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Timer
GenericName=Countdown Timer
Comment=Simple countdown timer with a floating overlay
Exec="$LAUNCHER"
TryExec=$LAUNCHER
Icon=simple-timer
Terminal=false
Categories=Utility;Clock;
Keywords=timer;countdown;alarm;clock;
StartupNotify=true
StartupWMClass=Timer
EOF

ln -sfn "$LAUNCHER" "$BIN_DIR/simple-timer"
refresh_caches

echo "Installed Timer to $APP_DIR"
echo "Open it from your app grid, or run: $BIN_DIR/simple-timer"
