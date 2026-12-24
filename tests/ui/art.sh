# SPDX-License-Identifier: GPL-3.0-or-later
# Pictures the user added (run.sh copies them from $ART). Writes the pixel in the middle of
# each picture to $OUT/art.txt as "name rrggbb" lines, checked by test_ui_smoke.py.
middle() {  # NAME ACTOR
    local p; p=$(evaljs "(() => { const [x, y] = $2.get_transformed_position(); const [w, h] = $2.get_transformed_size(); return $2.mapped ? Math.round(x + w / 2) + ' ' + Math.round(y + h / 2) : ''; })()"); p=${p//\"/}
    import -window root "$OUT/$1.png"
    echo "$1 $([[ -n "$p" ]] && convert "$OUT/$1.png" -format "%[hex:p{${p% *},${p#* }}]" info: || echo hidden)" >> "$OUT/art.txt"
}
: > "$OUT/art.txt"
xdo mousemove 640 400; sleep 1
step art
hit "$B"; evaljs "$E._view.go('phone')" > /dev/null; sleep .5
middle phone "$E._view.phone.picture"
evaljs "$E._view.go('buds')" > /dev/null; sleep .5
middle buds "$E._view.buds.picture"
for page in overview find budsSettings; do
    evaljs "$E._view.go('$page')" > /dev/null; sleep .4; import -window root "$OUT/page-$page.png"
done
xdo key Escape; sleep .4
# session.sh turns animations off, and GNOME does so itself under software rendering.
gsettings set org.gnome.desktop.interface enable-animations true
evaljs "imports.gi.St.Settings.get().uninhibit_animations()" > /dev/null
# Not connected: its own picture, and a moving one while looking for the phone.
note() { echo "$1 $(evaljs "$2")" >> "$OUT/art.txt"; }
mock offline; hit "$B"; evaljs "$E._view.go('phone')" > /dev/null; sleep .6
middle offline "$E._view.phone.picture"
mock searching; sleep .4; middle searching "$E._view.phone.search"
note search-moves "$E._view.phone.search.playing"
xdo key Escape; sleep .6
note search-stops "$E._view.phone.search.playing"
mock healthy
# The opening plays once, then the still picture is back.
mock popup
note opening "Boolean($E._card._opening && !$E._card._picture.visible)"
sleep 1.9; middle popup "$E._card._picture"
note after "Boolean($E._card._opening || $E._card._frameTimer)"
sleep 2.6
# Stop it on frame 13 (third row, second column) to check that the right cell shows.
mock popup
evaljs "(() => { const c = $E._card; imports.gi.GLib.Source.remove(c._frameTimer); c._frameTimer = 0; c._showFrame(13); })()" > /dev/null; sleep .4
middle frame13 "$E._card._opening"
sleep 4.2
gsettings set org.gnome.desktop.interface enable-animations false; sleep .3
mock popup
note reduced "Boolean($E._card._opening)"
middle still "$E._card._picture"
# New pictures from the settings window show at once, with the same state and the same controller.
sleep 4.2
fetched=$HOME/.local/share/galaxy-buds-seuil/art/samsung-1; mkdir "$fetched"
convert -size 300x150 xc:'#7700aa' "PNG32:$fetched/phone.png"
evaljs "$E._settings.set_string('pictures-changed', '1')" > /dev/null; sleep .5
hit "$B"; evaljs "$E._view.go('phone')" > /dev/null; sleep .5
middle replaced "$E._view.phone.picture"
note kept-state "$E._view.phone.battery.text === '82%' && Boolean($E._helper)"
# One device's pictures are never mixed: no old offline picture beside a fetched phone.
note not-mixed "$E._view.phone.art['phone-offline'] === null && $E._view.buds.picture.ownPicture"
rm -r "$fetched"; evaljs "$E._settings.set_string('pictures-changed', '2')" > /dev/null; sleep .5
hit "$B"; evaljs "$E._view.go('phone')" > /dev/null; sleep .5
middle own-again "$E._view.phone.picture"
step done
