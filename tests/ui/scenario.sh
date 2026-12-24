# SPDX-License-Identifier: GPL-3.0-or-later
# Coordinates are for 1280x720 with the healthy sample state. The top bar button
# is clicked near its right end so it is hit whether or not phone status shows.
openm() { click 1215 13; }
close() { xdo key Escape; sleep .4; }
# The steps fall into three parts that each start from a known mock state, so the test can
# run them side by side in separate nested sessions. PART=1..3 runs one; unset runs all.
part() { [[ -z ${PART:-} || $PART == "$1" ]]; }
xdo mousemove 640 400; sleep 1

if part 1; then
bar bar-healthy
step overview
openm; shot overview
step clipboard-off
click 1095 342; shot clipboard-off
step clipboard-on-after-confirm
click 1095 342; shot clipboard-confirm
click 1170 463; shot clipboard-on
close
step phone-page
# Tab stops: back(0), Quick Share, Messages, Gallery, Files, Clipboard(5), Open link(6), Keyboard, Ring(8),
# Disconnect phone storage, Phone settings(10).
openm; click 1010 155; shot phone
for _ in $(seq 1 5); do key Tab; done; key Return; shot phone-sent
# Nothing was copied on this laptop, so Open link only explains itself.
key Tab; key Return; shot phone-link-tip
# Ring asks on the Find page, with Cancel focused.
key Tab; key Tab; key Return; shot phone-ring-confirm; key Return; close
openm; click 1010 155
for _ in $(seq 1 10); do key Tab; done; key Return; shot phone-settings
# back(0), both clipboard directions(1, 2), Pause media(3), Laptop volume(4) and its choices.
key Tab; key Return
key Tab; key Tab; key Tab; key Return; shot phone-ring-open
key Tab; key Tab; key Return; shot phone-ring-picked; close
step quick-share
# Overview Tab stops: cards(1, 2), four noise modes(3..6), Quick Share(7).
openm; for _ in $(seq 1 7); do key Tab; done; key Return; shot share
# back(0), S26 Ultra(1), Nearby(2), Choose(3), screenshot(4), download(5), [nothing copied], Receive(6).
for _ in $(seq 1 4); do key Tab; done; key Return; shot share-sent
key Tab; key Tab; key Return; shot share-receiving
# Nearby: Packet opens, so the menu closes.
for _ in $(seq 1 4); do xdo key ISO_Left_Tab; sleep .2; done; key Return; shot share-nearby
key Tab; key Return; shot share-closed
for s in share_no_packet share_nothing share_no_phone; do
    mock healthy; mock "$s"; openm; for _ in $(seq 1 7); do key Tab; done; key Return; shot "$s"; close
done
mock healthy
step messages-closes-menu
openm; click 1010 155; key Tab; key Tab; key Return; shot after-messages
step async-error-notification
mock error; sleep .6; shot error-notification; sleep 4; mock noerror
step noise-from-overview
openm
# Overview Tab stops: 1=phoneCard, 2=budsCard, 3=Off, 4=Ambient, 5=Adaptive, 6=ANC.
for _ in $(seq 1 4); do key Tab; done; key Return; shot overview-ambient
key Tab; key Return; shot overview-adaptive
step buds-pages
# Switch back to Ambient on overview, then open Buds page and navigate to Buds settings.
xdo key ISO_Left_Tab; sleep .2; key Return
click 1175 155; shot buds
# Focus starts on back(0): Disconnect(1), 4 modes(2..5), less(6), 5 levels(7..11), more(12), EQ(13),
# output(14), auto(15), Buds settings(16).
for _ in $(seq 1 16); do key Tab; done; key Return; shot buds-settings
# Tab to Right pinch-and-hold picker (Tab 1=Left, Tab 2=Right), open choices, pick Voice assistant.
key Tab; key Tab; key Return; key Tab; key Tab; key Return; shot buds-settings-hold-picked
# Show read-only pinch-and-hold off guidance.
mock buds_hold_off; shot buds-settings-hold-off
close
fi

if part 2; then
mock healthy buds_ready
step buds-unpaired
mock buds_unpaired buds_no_auto; bar bar-buds-unpaired; openm; shot overview-buds-unpaired
key Tab; key Tab; key Return; shot buds-unpaired; close
step buds-popup-connected
mock buds_ready popup; sleep .4; shot popup-connected; sleep 4.5
step keyboard
mock buds_ready; openm; key Tab; key Tab; shot keyboard-focus; key Return; shot keyboard-buds; close
step states
for s in battery low offline searching unpaired nogalaxy hostile music legacy_phone; do
    mock healthy; mock "$s"; bar "bar-$s"; openm; shot "overview-$s"; click 1010 155; shot "phone-$s"; close
done
mock healthy budsoff; bar bar-buds-off; openm; shot overview-buds-off; close
step tall-buds
mock budson all error; openm; key Tab; key Tab; key Return; shot buds-tall
for _ in $(seq 1 13); do key Tab; done; shot buds-tall-focus-scrolled; close
step buds-charging
mock healthy buds_charging; openm; shot overview-charging
key Tab; key Tab; key Return; shot buds-charging; close
mock popup; sleep .4; shot popup-charging; sleep 4.5
fi

if part 3; then
step find-page
mock healthy buds_ready; openm
for _ in $(seq 1 9); do key Tab; done; key Return
shot find-ready
# Open Ring confirmation (focus defaults to Cancel), press Return to verify Cancel sends nothing.
key Tab; key Return; shot find-ring-confirm
key Return; sleep .2
# Re-open Ring confirmation, then simulate phone going offline -> confirmation clears safely.
key Return; sleep .2; mock offline; shot find-offline
# Restore healthy, open Ring confirmation, Tab to Ring phone, Return -> sends phoneRing.
mock healthy; key Tab; key Return; key Tab; key Return; shot find-ring-sent
# Tab to Samsung Find online, Return -> sends findWeb and closes menu.
key Tab; key Return; shot find-web-closed
mock finderror; sleep .6; shot find-web-error; sleep .4; mock noerror

step smartthings-states
mock smart_missing; openm
for _ in $(seq 1 10); do key Tab; done; key Return
shot smart-missing; close
mock smart_signed_out; openm
for _ in $(seq 1 10); do key Tab; done; key Return
shot smart-signed-out
# Connect closes menu for browser OAuth and sends smartRefresh.
key Tab; key Return; shot smart-connect-closed
# Reopen menu while browser OAuth is still loading: menu must stay open so user can Cancel.
openm; for _ in $(seq 1 10); do key Tab; done; key Return
shot smart-loading-browser
key Tab; key Return; close
mock smart_error; openm
for _ in $(seq 1 10); do key Tab; done; key Return
shot smart-error; close

step smartthings-actions
mock healthy smart_ready; openm
for _ in $(seq 1 10); do key Tab; done; key Return
shot smart-ready
# Page devices with Next -> Prev (back=0, Refresh=1, Filter=2, Next=3).
key Tab; key Tab; key Tab; key Return; shot smart-page2
key Return
# Tab to Hall light On (Next=3, Pin=4, On=5) -> smartPrepare; default focus is Cancel -> smartCancel.
key Tab; key Tab; key Return; shot smart-pending
key Return
# Prepare Movie time Run (16 Tabs from back with Filter + per-row Pin buttons).
for _ in $(seq 1 16); do key Tab; done; key Return
key Tab; key Return; shot smart-done
# Prepare Hall light Off (6 Tabs from back), then dismiss menu with Escape -> smartCancel.
for _ in $(seq 1 6); do key Tab; done; key Return; close
# Re-open, navigate to SmartThings, click Refresh -> sends smartRefresh.
openm; for _ in $(seq 1 10); do key Tab; done; key Return
key Tab; key Return; shot smart-refreshed; close
fi
step done
