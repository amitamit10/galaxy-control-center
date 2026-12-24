#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Inside the private Xvfb + D-Bus session started by run.sh.
set -euo pipefail
[[ "$DISPLAY" != ":0" && "$HOME" == "$ROOT/home" && -n "$DBUS_SESSION_BUS_ADDRESS" ]] || exit 20
# The controller is mocked; any system bus client sees only this private bus.
export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
uuid=galaxy-buds@seuil.local
if [[ $VARIANT == light ]]; then scheme=prefer-light theme=ZorinBlue-Light; else scheme=prefer-dark theme=ZorinBlue-Dark; fi
gsettings set org.gnome.desktop.interface color-scheme "$scheme"
gsettings set org.gnome.desktop.interface enable-animations false
gsettings set org.gnome.shell.extensions.user-theme name "$theme" 2>/dev/null || :
gsettings set org.gnome.shell welcome-dialog-last-shown-version '99.0'
gsettings set org.gnome.shell disable-user-extensions false
gsettings set org.gnome.shell enabled-extensions "['user-theme@gnome-shell-extensions.gcampax.github.com','$uuid']"
export MUTTER_DEBUG_DUMMY_MODE_SPECS=1280x720
flags=()
[[ ${SCENARIO:-scenario.sh} != scenario.sh ]] && flags=(--unsafe-mode)
gnome-shell --nested --wayland --no-x11 --sm-disable --mode=user "${flags[@]}" > "$HOME/gnome.log" 2>&1 &
shell=$!
trap 'kill $shell 2>/dev/null || true; wait $shell || true' EXIT
# Wait for the shell first. Asked too early, gnome-extensions blocks on D-Bus for two minutes,
# and the extension is active some seconds before the shell takes clicks.
for _ in {1..150}; do
    grep -q 'GNOME Shell started' "$HOME/gnome.log" && break
    sleep .2
done
grep -q 'GNOME Shell started' "$HOME/gnome.log" || exit 23
for _ in {1..80}; do
    gnome-extensions info "$uuid" 2>/dev/null | grep -q 'ACTIVE' && break
    sleep .2
done
gnome-extensions info "$uuid" | grep -q ACTIVE || exit 22
xdo() { LD_LIBRARY_PATH="$XDOTOOL_LIBS" "$XDOTOOL" "$@"; }
click() { xdo mousemove "$1" "$2"; sleep .05; xdo click 1; sleep .45; xdo mousemove 640 360; sleep .05; xdo mousemove 40 680; sleep .25; }
shot() { xdo mousemove 640 360; sleep .05; xdo mousemove 40 680; sleep .6; import -window root "$OUT/$1.png"; }
bar() { sleep .4; import -window root -crop 420x32+860+0 +repage "$OUT/$1.png"; }
mock() { echo "$*" > "$HOME/mock"; sleep .6; }
step() { echo "--- $1" >> "$HOME/events"; }
key() { xdo key "$@"; sleep .2; }
sleep 1.5
xdo key Escape
# For scenarios in --unsafe-mode: evaluate JS in the shell, and click a control by where it is
# (the unsafe-mode icon moves the panel).
evaljs() { gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.gnome.Shell.Eval "$1" | sed -E "s/^\\(true, '(.*)'\\)$/\\1/"; }
hit() { local p; p=$(evaljs "(() => { const a = $1; const [x, y] = a.get_transformed_position(); const [w, h] = a.get_transformed_size(); return Math.round(x + w / 2) + ' ' + Math.round(y + h / 2); })()"); p=${p//\"/}; click ${p% *} ${p#* }; }
E="Main.extensionManager.lookup('$uuid').stateObj"
B="Main.panel.statusArea['$uuid']"
source "$HERE/${SCENARIO:-scenario.sh}"
