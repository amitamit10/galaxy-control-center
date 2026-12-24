# SPDX-License-Identifier: GPL-3.0-or-later
# With animations on: whatever is interrupted, everything comes to rest where it belongs.
# Results go to $OUT/motion.txt as "name value" lines, checked by test_ui_smoke.py.
note() { echo "$1 $(evaljs "$2")" >> "$OUT/motion.txt"; }
: > "$OUT/motion.txt"
gsettings set org.gnome.desktop.interface enable-animations true
evaljs "imports.gi.St.Settings.get().uninhibit_animations()" > /dev/null
# Lists every shown actor of the open page that is not at rest. The hovering picture is exempt.
evaljs "globalThis.astray = () => { const v = $E._view, bad = []; const art = [v.buds.picture, v.phone.picture];
  const walk = a => { if (!a.visible) return; const knob = a.style_class === 'galaxy-toggle-knob';
    if (!art.includes(a) && ((!knob && a.translation_x) || a.translation_y || a.scale_x !== 1 || a.rotation_angle_z))
      bad.push([a.style_class, a.translation_x, a.translation_y, a.scale_x].join('/'));
    if (knob && a.translation_x !== (a.get_parent().state ? 20 : 0)) bad.push('knob');
    if (a.refill && (a.level !== (a._target ?? 0) || a.fill && Math.abs(a.fill.width - a.width * a.level) > 6)) bad.push('meter');
    if (a.level?.value != null && !a.text.includes(a.level.value + '%')) bad.push(a.text);
    a.get_children().forEach(walk); };
  const page = v.pages[v.page]; if (page.opacity !== 255) bad.push('page ' + page.opacity); walk(page);
  for (const m of [v.noiseMarker, v.buds.modeMarker, v.buds.levelMarker, v.share.marker]) if (m.mark.mapped) {
    const x = a => a.get_transformed_position()[0] + a.get_transformed_size()[0] / 2;
    if (Math.abs(x(m.mark) - x(m.target)) > 1) bad.push('marker'); }
  return bad.join(' ') || 'none'; }" > /dev/null
xdo mousemove 640 400; sleep 1
step motion
note moving-on-open "$B.menu.open() || $E._view.pages.overview.get_children().some(c => c.translation_y > 0) && Boolean($E._view.cardBattery.level.count)"
sleep 1.2; note rest-overview "astray()"
for page in phone phoneSettings share buds budsSettings find smartThings overview; do
    evaljs "$E._view.go('$page')" > /dev/null; sleep 1; note "rest-$page" "astray()"
done
# Every page in one go, then again with the menu closed halfway.
evaljs "for (const p of ['buds', 'phone', 'find', 'budsSettings', 'overview', 'buds']) $E._view.go(p)" > /dev/null
sleep 1.2; note rest-after-rush "astray()"
note hovering "Boolean($E._view.buds.picture.get_transition('translation-y'))"
evaljs "$E._view.go('phone'); $B.menu.close()" > /dev/null; sleep .8
note still-when-closed "[$E._view.buds.picture, $E._view.phone.picture].some(a => a.get_transition('translation-y')) || [$E._view.phone.bolt, $E._view.cardBolt, $E._view.cardCaseBolt, ...$E._view.cardBuds.map(c => c.charge), ...Object.values($E._view.buds.chips).map(c => c.charge)].some(a => a.get_transition('opacity'))"
hit "$B"; sleep 1.2; note rest-reopened "astray()"
# A real click that leaves the page while the button is still springing back.
evaljs "$E._view.go('overview')" > /dev/null; sleep 1
hit "$E._view.phoneCard"
sleep .1; note clicked-away "$E._view.page !== 'overview'"
evaljs "$E._view.go('overview')" > /dev/null; sleep 1; note rest-after-click "astray()"
step mode
# The blue mark glides to the next mode and lands on it.
evaljs "$E._view.go('buds')" > /dev/null; sleep 1
evaljs "$E._view.buds.modes[1].emit('clicked', 1)" > /dev/null; sleep .12
import -window root "$OUT/gliding.png"; sleep 1; note rest-mode "astray()"
note mode "$E._view.buds.modes[1].checked || $E._view.buds.modes[1].has_style_pseudo_class('checked')"
import -window root "$OUT/mode.png"
evaljs "$E._view.buds.showEq(true)" > /dev/null; sleep .45; note rest-eq-open "astray()"
evaljs "$E._view.buds.showEq(false)" > /dev/null; sleep .45; note rest-eq-closed "astray()"
step alerts
evaljs "$E._view.go('budsSettings'); $E._view.buds.testPopupRow.grab_key_focus()" > /dev/null; sleep 1
hit "$E._view.buds.alertPresetRow"; sleep .6; note rest-alerts "astray()"; import -window root "$OUT/alert-levels.png"
hit "$E._view.buds.alertPresetButtons[1]"; sleep .5
note alert-level "$E._view.buds.alertPresetValue.text === 'Early' && !$E._view.buds.alertPresetChoices.visible"
step level
evaljs "$E._view.go('overview')" > /dev/null; sleep 1; mock battery; sleep 1; note rest-level "astray()"
step ring
mock healthy; evaljs "$E._view.go('find')" > /dev/null; sleep .8
evaljs "$E._view.find._confirm(true); $E._view.find._confirmRing()" > /dev/null; sleep .5
import -window root "$OUT/ringing.png"; sleep 4.5; note rest-ring "astray()"
xdo key Escape; sleep .5
step phone
# Music on the phone: the bars dance while the page is open, and go on when something else changes.
mock music; hit "$B"; evaljs "$E._view.go('phone')" > /dev/null; sleep 1.2
bars="$E._view.phone.mediaBars.get_child_at_index(0)"
evaljs "globalThis.dance = $bars.get_transition('scale-y'); 1" > /dev/null
note dancing "Boolean(globalThis.dance) && Boolean($E._view.phone.bolt.get_transition('opacity'))"
import -window root "$OUT/dancing.png"
mock noerror; note still-dancing "globalThis.dance === $bars.get_transition('scale-y')"
hit "$E._view.phone.mediaToggle"; sleep .5; note rest-paused "$bars.get_transition('scale-y') ? 'moving' : astray()"
# A copied web address goes to the phone, and the tile says so for a moment.
evaljs "imports.gi.St.Clipboard.get_default().set_text(imports.gi.St.ClipboardType.CLIPBOARD, ' https://example.com/a?b=c ')" > /dev/null
evaljs "$E._view.phone.link.emit('clicked', 1)" > /dev/null; sleep .4
note sent "$E._view.phone.link.caption.text === 'Sent'"; import -window root "$OUT/sent.png"
sleep 2; note sent-over "$E._view.phone.link.caption.text === 'Open link'"
hit "$E._view.phone.ringTile"
note ring-asks "$E._view.page === 'find' && $E._view.find.ringConfirmBox.visible && $E._view.find.ringCancel.has_key_focus()"
xdo key Escape; sleep .5
step share
# What was copied is looked at by type, and read only after the click.
hit "$B"; evaljs "$E._view.go('share')" > /dev/null; sleep .8
note nothing-copied "!$E._view.share.rows.copied.reactive"
evaljs "(() => { const s = imports.gi.St; s.Clipboard.get_default().set_content(s.ClipboardType.CLIPBOARD, 'text/uri-list', new imports.gi.GLib.Bytes(new TextEncoder().encode(['# x', 'file:///tmp/a%20b.txt', 'file:///tmp/c.png', ''].join(String.fromCharCode(13, 10))))); })()" > /dev/null; sleep .3
evaljs "$E._view.share.look()" > /dev/null; sleep .3
note copied-files "$E._view.share.rows.copied.reactive && $E._view.share.rows.copied.note.text === 'Copied files'"
evaljs "$E._view.share.rows.copied.emit('clicked', 1)" > /dev/null; sleep .8
note copied-asked "$E._view.share.confirmBox.visible && $E._view.share.confirmCancel.has_key_focus() && $E._view.share.confirmText.text.includes('from /tmp') && $E._view.share.confirmText.text.includes('a b.txt') && $E._view.share.confirmText.text.includes('c.png')"
import -window root "$OUT/copied-asked.png"
# A decoy after the real name is not shown, because what is sent is what is shown. Long lists are refused.
note copied-honest "(() => { const v = $E._view.share; const sent = []; const real = v.send; v.send = (a, x) => sent.push(x); v._askAbout(['file:///tmp/secret?x/cute.png']); const shown = v.confirmText.text; v.confirmSend.emit('clicked', 1); v._askAbout(Array(13).fill('file:///tmp/a')); const many = v.confirmBox.visible; v.send = real; v._waiting = ''; return shown.includes('secret') && !shown.includes('cute') && sent[0].uris[0] === 'file:///tmp/secret' && !many; })()"
evaljs "$E._view.share._askAbout(['file:///tmp/a%20b.txt', 'file:///tmp/c.png'])" > /dev/null
# The clipboard changes while the question is open: what was shown is what goes out.
evaljs "(() => { const s = imports.gi.St; s.Clipboard.get_default().set_content(s.ClipboardType.CLIPBOARD, 'text/uri-list', new imports.gi.GLib.Bytes(new TextEncoder().encode('file:///tmp/other'))); })()" > /dev/null; sleep .2
evaljs "$E._view.share.confirmSend.emit('clicked', 1)" > /dev/null; sleep .8
note copied-sent "$E._view.share.rows.copied.note.text === 'On its way to your phone'"
hit "$E._view.share.targets[1]"; sleep .6; note rest-target "astray()"
xdo key Escape; sleep .5
step dirty
# Changes arriving while the menu is closed or on another page show up as soon as it opens.
mock battery
evaljs "$B.menu.open()" > /dev/null; sleep 1
note closed-flushed "$E._view.cardBattery.text === '47%' && $E._view.cardBattery.level.value === 47"
mock buds_charging
evaljs "$E._view.go('buds')" > /dev/null; sleep 1
note hidden-buds-flushed "$E._view.buds.chips.left.value.text === '100%' && $E._view.buds.chips.case.value.text === '100%'"
evaljs "$E._view.go('phone')" > /dev/null; sleep 1
note hidden-phone-flushed "$E._view.phone.battery.text === '47%'"
xdo key Escape; sleep .4
step off
gsettings set org.gnome.desktop.interface enable-animations false; sleep .3
hit "$B"; evaljs "$E._view.go('buds')" > /dev/null
note instant "astray()"
# The mark behind the chosen mode is in its new place at once, too.
evaljs "$E._view.buds.modes[0].emit('clicked', 1)" > /dev/null; sleep .5; note rest-instant-mode "astray()"
note no-hover "Boolean($E._view.buds.picture.get_transition('translation-y'))"; note no-panel-fade "Boolean($E._view.budsIcon.get_transition('opacity'))"
step done
