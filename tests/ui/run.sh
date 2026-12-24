#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Fake-UI smoke test for the Galaxy Control Center. Runs a nested GNOME Shell on
# Xvfb (1280x720) with a private D-Bus, a temporary HOME and a mock controller in
# place of bridge.py. Never touches the real display, bus, settings or devices.
#
#   [PART=1|2|3] [SCENARIO=lock.sh|art.sh|motion.sh] [ART=dir] tests/ui/run.sh OUTDIR [dark|light]
#
# Needs xvfb-run, dbus-run-session, gnome-shell 46, ImageMagick `import` and
# xdotool (set XDOTOOL=/path/to/xdotool and XDOTOOL_LIBS=dir if not installed).
# OUTDIR receives screenshots, events.log (actions the menu sent) and shell.log.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$HERE/../../galaxy-buds@seuil.local" && pwd)
OUT=$(realpath -m "${1:?output folder}")
VARIANT=${2:-dark}
XDOTOOL=${XDOTOOL:-$(command -v xdotool || true)}
[[ -x "$XDOTOOL" ]] || { echo "xdotool not found; set XDOTOOL" >&2; exit 77; }
mkdir -p "$OUT"
# Short private root: the Wayland socket path must stay under 108 bytes.
root=$(mktemp -d /tmp/galaxy-ui.XXXXXX)
trap '[[ -n "${KEEP:-}" ]] || rm -rf "$root"' EXIT
mkdir -m 700 -p "$root/home/.local/share/gnome-shell/extensions" "$root/run"
ext="$root/home/.local/share/gnome-shell/extensions/galaxy-buds@seuil.local"
cp -r "$SRC" "$ext"
rm -rf "$ext/__pycache__"
if [[ -d "$ext/schemas" ]]; then
    glib-compile-schemas "$ext/schemas"
fi
cp "$HERE/mock_controller.py" "$ext/bridge.py"
if [[ -n "${ART:-}" ]]; then  # a folder with buds.png and phone.png, as a user would add them
    mkdir -p "$root/home/.local/share/galaxy-buds-seuil/art"
    cp "$ART"/*.png "$root/home/.local/share/galaxy-buds-seuil/art/"
fi
status=0
env -i PATH=/usr/bin:/bin USER="$(id -un)" LOGNAME="$(id -un)" LANG=C.UTF-8 HOME="$root/home" \
    XDG_RUNTIME_DIR="$root/run" XDG_SESSION_TYPE=x11 XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_DESKTOP=gnome \
    LIBGL_ALWAYS_SOFTWARE=1 GSETTINGS_BACKEND=keyfile NO_AT_BRIDGE=1 GIO_USE_VFS=local \
    GNOME_SHELL_SESSION_MODE=user XDG_DATA_DIRS=/usr/share:/usr/local/share XDG_CONFIG_DIRS=/etc/xdg \
    XDOTOOL="$XDOTOOL" XDOTOOL_LIBS="${XDOTOOL_LIBS:-}" OUT="$OUT" VARIANT="$VARIANT" HERE="$HERE" ROOT="$root" \
    PART="${PART:-}" SCENARIO="${SCENARIO:-scenario.sh}" \
    xvfb-run -a -s "-screen 0 1280x720x24 -nolisten tcp -noreset" \
    dbus-run-session -- bash "$HERE/session.sh" > "$OUT/session.log" 2>&1 || status=$?
cp "$root/home/gnome.log" "$OUT/shell.log" 2>/dev/null || :
cp "$root/home/events" "$OUT/events.log" 2>/dev/null || : > "$OUT/events.log"
exit $status
