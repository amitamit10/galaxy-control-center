# SPDX-License-Identifier: GPL-3.0-or-later
# Lock screen and controller restarts. The nested shell runs with --unsafe-mode here so the
# session mode can be switched the way the real lock screen does it. Results go to
# $OUT/lock.txt as "name value" lines, checked by test_ui_smoke.py.
note() { echo "$1 $2" >> "$OUT/lock.txt"; }
starts() { wc -l < "$HOME/starts"; }
: > "$OUT/lock.txt"
xdo mousemove 640 400; sleep 1
step lock
hit "$B"
note open-before "$(evaljs "$B.menu.isOpen")"
note starts-before "$(starts)"
evaljs "Main.sessionMode.pushMode('unlock-dialog')" > /dev/null; sleep 1.5
note mode-locked "$(evaljs "Main.sessionMode.currentMode")"
note starts-locked "$(starts)"
note button-locked "$(evaljs "Boolean($B && $B.container.visible && $B.mapped)")"
note open-locked "$(evaljs "Boolean($B && $B.menu.isOpen)")"
# Nothing the menu could send or show may work from the lock screen.
evaljs "$E._send('phoneClipboard', true)" > /dev/null
mock popup; note card-locked "$(evaljs "Boolean($E._card?._card)")"
import -window root "$OUT/locked.png"
evaljs "Main.sessionMode.popMode('unlock-dialog')" > /dev/null; sleep 1.5
note starts-unlocked "$(starts)"
note button-unlocked "$(evaljs "Boolean($B.container.visible && $B.mapped)")"
step unlocked
hit "$B"; note open-after "$(evaljs "$B.menu.isOpen")"
hit "$E._view.clip"; xdo key Escape; sleep .4
step quiet
quiet() { evaljs "$E._view.buds.quietHints.map(h => h.visible).join()"; }
note quiet-off "$(quiet)"
gsettings set org.gnome.desktop.notifications show-banners false; sleep .3
hit "$B"; evaljs "$E._view.go('budsSettings')" > /dev/null; sleep .4
note quiet-on "$(quiet)"; import -window root "$OUT/quiet.png"
gsettings set org.gnome.desktop.notifications show-banners true; xdo key Escape; sleep .4
step old-error
# A SmartThings problem from earlier says nothing about the app just launched.
mock healthy smart_old_error; hit "$B"; evaljs "$E._view.go('share')" > /dev/null; sleep .4; hit "$E._view.share.app"; sleep .6; mock clipoff
note old-error-notified "$(evaljs "Main.messageTray.getSources().some(s => s.notifications.some(n => /Old SmartThings/.test(n.title + ' ' + n.body)))")"
step crash
# A controller that reports once and then dies must be retried less and less often:
# after about 2, 4 and 8 seconds, not every 2 seconds for ever.
n=$(starts); touch "$HOME/crash"; mock exit; sleep 13
note restarts-in-13s "$(( $(starts) - n ))"
step done
