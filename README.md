# Galaxy Control Center

A top bar menu for GNOME that puts a Samsung Galaxy phone, Galaxy Buds4 Pro, Samsung Find and SmartThings
in one place. It follows your Zorin or GNOME theme, light or dark.

![The overview, the Buds page and the phone page](docs/screenshot.png)

*Unofficial. Not made, approved or supported by Samsung, Zorin or GNOME. Galaxy, Galaxy Buds and
SmartThings are trademarks of Samsung, named here only to say what the extension works with.*

## What you need

| For | You need |
|---|---|
| Everything | GNOME Shell 46. Made and tested on Zorin OS 18.2. |
| The Buds | **Galaxy Buds4 Pro** (`SM-R640`), paired, with PipeWire. Other Buds are not supported. |
| The phone | **Galaxy S26 Ultra**, paired in **Zorin Connect**. Other phones, GSConnect and KDE Connect are not supported yet. |
| Quick Share | [Packet](https://flathub.org/apps/io.github.nozwock.Packet), for receiving and for other devices. Optional. |
| SmartThings | Samsung's own command line tool, see [docs/SMARTTHINGS.md](docs/SMARTTHINGS.md). Optional. |

Each part works without the others.

## Install

```sh
sudo apt install python3-gi python3-gi-cairo python3-dbus gir1.2-adw-1 gir1.2-gtk-4.0 gir1.2-soup-3.0 pulseaudio-utils
git clone https://github.com/amitamit10/galaxy-control-center
cd galaxy-control-center
/usr/bin/python3 package.py --install
```

Log out and in, then turn on **Galaxy Control Center** in the Extensions app. To update, run `git pull`, install
again, and log out and in. To remove it, use the Extensions app.

For pictures of your devices, open **Buds settings → Device pictures** in the menu and press **Get pictures**.

Setting up the phone is explained in [docs/PHONE.md](docs/PHONE.md).

## In the top bar

The button shows the Buds icon and, while the phone is connected, the phone's status next to it:

- a phone icon and the **battery percentage**, with a green bolt while it charges (orange at 15% or less);
- the **mobile network type** the phone reports, such as LTE or 5G;
- a **signal icon** with 0 to 4 bars.

Each part appears only when the phone reports it now. When the phone is not reachable, not paired, or Zorin Connect is unavailable, only the Buds icon remains: an old reading is never shown. The Buds icon dims while the Buds are not connected. Screen readers get the whole status as text, for example `"S26 Ultra phone battery 82 percent, charging, LTE, signal 3 of 4 bars. Buds4 Pro connected"`.

On the lock screen the button, menu and connection card are hidden and nothing can be sent. The controller keeps running, so locking does not drop the Buds settings connection or ask the earbuds for their status again.

## The menu

**Overview** (what opens first)

- Two cards: **S26 Ultra** (battery, network and signal, or why it is not available) and **Buds4 Pro** (left, right and case, or a single `Buds <n>%` fallback from `budsBattery` when only one live percentage is available, plus any reported case level). Each opens its own page.
- **Noise controls** for the Buds, when connected and reported by the earbuds.
- **Quick Share** opens its own page, see below.
- **Clipboard sync** shows whether sharing is both ways, one direction, off, or unavailable. Turning anything off takes one click; turning it on first asks for confirmation because everything copied on the laptop, **including passwords and other sensitive text**, is sent to the phone.
- **Samsung Find** and **SmartThings** open their dedicated pages in the menu.
- **Phone settings** opens the phone's settings in the menu. **Sound settings** opens GNOME's sound panel.

**Quick Share page**

- **Send to S26 Ultra** hands files straight to the phone through Zorin Connect: nothing to pick or accept, up to 25 at a time. **Send to Nearby device** opens [Packet](https://flathub.org/apps/io.github.nozwock.Packet) with the files ready, so you only pick who gets them.
- **Choose files**, **Latest screenshot**, **Latest download**, or **What you copied** (files or a picture). The last ones show the names first, and only what was shown is sent; copied files are listed with their folder and ask once more, up to 12 at a time, and hidden files and links are refused. Folders can't be sent.
- **Receive files** keeps Packet running without a window, so your phone finds this laptop. You still accept every file. It is off until you turn it on, stays on after signing in again, and follows Packet's own visibility switch.
- Without Packet, sending to the phone still works and the page offers to install it.

**Samsung Find page**

- **Ring S26 Ultra** is enabled only while the phone is connected and reports ring capability, and asks for a separate confirmation before ringing.
- **Samsung Find online** closes the menu and opens Samsung's official Find web page through the backend, even when the phone is offline.
- **Galaxy Buds4 Pro** points to [Samsung Find → Devices](https://www.samsung.com/ca/support/mobile-devices/how-to-find-your-galaxy-buds-series-when-they-are-lost/) on your phone. The panel never collects location data.

**SmartThings page** (see [SMARTTHINGS.md](docs/SMARTTHINGS.md))

- Nothing is signed in, fetched, or listed on startup or when opening the menu.
- **Connect** / **Refresh** runs only on explicit click. Browser OAuth grants the official SmartThings CLI permission to read and control your devices and scenes, while Connect and Refresh themselves only list them. During browser sign-in, the menu closes so GNOME Shell never holds an input grab over the browser.
- **Devices and scenes** are paged in the menu, with a search filter (Esc or **Clear** resets) and optional label pins that sort matching items first. Only switchable lights, plugs, and plain switches offer **On** and **Off**; other devices are view-only; scenes offer **Run**.
- Clicking **On**, **Off**, or **Run** prepares a single-use confirmation with **Cancel** focused by default; leaving the page or closing the menu cancels it.
- **Sign out** asks for confirmation (defaulting to **Cancel**), cancels any active list or sign-in job, refuses during an active command, and removes only `credentials.json` while keeping pinned display labels.

**Phone page**

- The battery level with a bar, how long it lasts or takes to fill (Zorin Connect's own estimate), the mobile network and the signal.
- Eight tiles: **Quick Share** (the page above), **Messages**, **Gallery** (the camera folder), **Files** (all shared phone storage), **Clipboard** (sends the laptop's copied text once), **Open link** (opens the web address you copied on this laptop on the phone), **Keyboard**, and **Ring**, which goes to the Samsung Find page and asks first. Clipboard and Open link say **Sent** once Zorin Connect accepted the request; that is not a receipt from the phone. The laptop clipboard is read only when you click Open link, and only `http` and `https` addresses are sent.
- While the phone plays something, its title with previous, play/pause and next. This needs media control in Zorin Connect on the phone.
- **Disconnect phone storage** while the phone's files are open on this laptop.
- When the phone is not connected, what to do about it, with **Try again** or **Start Zorin Connect**.
- **Phone settings**: both clipboard directions (on Android, tap **Send Clipboard** in the Zorin Connect notification to send to the laptop); **When the phone rings** and **During calls**: **Pause media**, **Laptop volume** (lower to 15%, mute, leave unchanged, or restore immediately) and **Mute laptop microphone**; and **Alerts**: phone fully charged, phone battery low, and laptop notifications on the phone. Only what the phone link offers is listed. **More phone settings** opens the Galaxy Phone window for everything else.

**Buds page** (Galaxy Buds4 Pro)

- **Target & Bluetooth pairing**: targets only a single paired **Galaxy Buds4 Pro** (`SM-R640`), also under its short name with an owner, such as “Dana's Buds4 Pro” ([how it is recognized](docs/BUDS4PRO_PROTOCOL.md#which-bluetooth-device-it-is)). If Bluetooth is off or the Buds4 Pro are not paired, the action button opens GNOME **Bluetooth settings** on explicit click instead. Binding `buds_mac` in `~/.config/seuil/config.toml` happens only after pairing, leaving any prior address and phone preferences untouched until then.
- **Connect / Disconnect** connects or disconnects Buds4 Pro audio on this laptop.
- **Battery** shows the levels reported for each earbud. The case level appears when at least one earbud is docked and reports it. A lightning bolt indicates charging. If Bluetooth supplies only one percentage, the panel labels it **Buds** and records it separately in history. **Retry Buds controls** requests status again without disconnecting audio. The earbuds may continue to report only a combined level.
- **Noise controls** offers Off, Ambient sound, Adaptive and Noise cancelling, in the order Samsung's app uses. Ambient sound has five levels, set on a slider with minus and plus. Above them, one arc for each earbud (or one for both while they are equal) and one for the case show the battery. **Equalizer** offers six presets. The panel shows only the controls the connected earbuds report.
- **Audio output** switches between Galaxy Buds4 Pro and laptop speakers independently of Auto Switch and the phone link (showing the active codec when reported by PipeWire, such as AAC, SBC-XQ, LDAC, aptX, LC3, or mSBC/CVSD; on a new local Buds4 Pro sink connection after startup, the controller switches laptop output to the Buds4 Pro even with speaker default and Auto Switch off).
- **Auto Switch** hands the Buds over between the phone and this laptop. It belongs to a separate project, [seuil](https://github.com/Eddie02345/seuil), and shows only if that is installed.
- **Buds settings** and **Sound settings**.

Changes wait for the earbuds to confirm them. If they don't, the menu says so and keeps showing the previous setting.

Pages, cards, switches, battery levels and the chosen noise mode move when they change, and the device picture hovers gently while its page is open. All of it stops when the menu closes, and is off when GNOME's **Animations** setting is off.

Every page has a back arrow, returns to the overview on close, supports keyboard navigation, and scrolls inside the menu on short screens (such as 720 px high).

### Pictures of your devices

The extension comes without product pictures, because they belong to Samsung. There are two ways to add them:

- **Get them from Samsung.** Open **Device pictures** (in Buds settings or Phone settings), choose your colours and press **Get pictures**. Your computer downloads them from Samsung's website, `images.samsung.com`, for your own use. Nothing is downloaded before you press the button, and a failed download changes nothing. Buds4 Pro: Black, White and Pink Gold. S26 Ultra: Sky Blue and Black. **Remove** deletes them again.
- **Add your own.** Put transparent PNGs, twice as wide as they are high, in `~/.local/share/galaxy-buds-seuil/art/` and sign in again. 300 × 150 looks best. Downloaded pictures go first; yours are kept and come back after **Remove**.

| File | Where it shows |
|---|---|
| `buds.png` | connection pop-up, battery history, Buds page |
| `buds-pair.png` | the Buds page instead of `buds.png` |
| `buds-open.png` | plays once when the Buds connect: 24 frames of 184 × 92 in a 6 × 4 grid, ending like `buds.png` |
| `phone.png` | phone page, Galaxy Phone window |
| `phone-thumb.png` | the **Ring** row, 52 × 68 |
| `phone-offline.png`, `phone-unpaired.png` | the phone page while it is not connected |
| `phone-searching.png` | moves while the phone is being looked for, a grid like `buds-open.png` |

### Buds settings

Open **Buds settings** at the bottom of the Buds page.

- **Pinch and hold** lets you assign the left and right actions separately. The panel preserves unrecognized assignments as **Other**. The gesture switches for pinch and hold and volume swipe are read-only. On One UI 8 or later, use [Settings → Galaxy Buds4 Pro → Earbud controls](https://www.samsung.com/us/support/answer/ANS10001318/) to turn those gestures on or off. See the [Buds4 Pro protocol notes](docs/BUDS4PRO_PROTOCOL.md) for supported settings and firmware limits.
- **On this laptop** (stored only on this computer, all on by default):
  - **Pause on removal** pauses compatible MPRIS media players using the Buds when you take an earbud out (ignoring brief adjustments, non-Buds outputs, calls, and phone-mirrored players).
  - **Connection pop-up** shows a card with battery levels when the Buds4 Pro connect after opening the case, respecting GNOME **Do Not Disturb**. While Do Not Disturb is on, this row says the card is hidden, and **Low battery alerts** says its notifications are silent. **Preview connection pop-up** triggers the card on click (using live levels when connected, or empty readings when disconnected).
  - **Low battery alerts** notify once per level per discharge, re-arming on charging or a 10-point rise. **Alert levels** lets you choose **Standard** (20/10%, case 10%), **Early** (30/15%, case 15%), or **Low** (15%, case 10%).
  - **Battery history** opens a window (also via **Galaxy Buds4 Pro Battery History**) showing 1 h, 6 h, 24 h, or 7 days from up to 2000 readings over 31 days. Gaps mark disconnected periods without showing stale readings as current. Use the header bar to **Export** readings as CSV or JSON, or **Clear** history after a confirmation (with **Cancel** as default and **Export first**).
- **Keyboard shortcuts**: open the extension's **Settings** in GNOME Extensions (`prefs.js`) to bind optional global shortcuts for opening/closing the menu or cycling noise control modes. Both are unbound by default.

Nothing reconnects the Buds or changes the audio output when you sign in or when the panel starts.

## Privacy and limits

- Settings stay on this laptop: `~/.config/galaxy-buds-seuil/features.json` and distinct Buds4 Pro state under `$XDG_STATE_HOME/galaxy-buds-seuil/buds4-pro/` (`~/.local/state/galaxy-buds-seuil/buds4-pro/alerts.json` and `history.json`, battery percentages and times only). Delete them to reset.
- The paired Buds4 Pro address stays in `~/.config/seuil/config.toml` and the background controller; GNOME Shell never sees it.
- The controller sends one [status request](docs/BUDS4PRO_PROTOCOL.md#status-request-manager_info-the-only-unprompted-frame) on a new settings connection. It sends setting changes only on your request. When the laptop's audio output for the Buds briefly disappears, for example as a call starts, the open connection is [kept for up to 20 seconds](docs/BUDS4PRO_PROTOCOL.md#when-the-audio-output-comes-and-goes) without showing readings or sending anything. There is no firmware update, earbud find/ring, pairing, or factory reset.
- Configured for adapter `hci0`, and PipeWire with `pactl`.

**What has been tested.** Automated tests cover the protocol, battery history,
phone backend, SmartThings wrapper, menu, launcher and packaging in private
sessions with simulated devices. A separate test with real Buds4 Pro on
Zorin verified recognition under a personalized name, separate left and
right battery levels, and clearing current readings on disconnect. The case
level and recovery during a call profile change still need hardware checks.
These tests do not establish phone or SmartThings account behavior.

This is not a Samsung product. The panel style is inspired by Samsung's own Buds, SmartThings and Find apps, with original graphics.

## Licence and themes

- **Licence:** [GPL-3.0-or-later](LICENSE). What it builds on is in [CREDITS.md](CREDITS.md).
- **No product pictures:** they belong to Samsung, so none are included. You can have them [downloaded or add your own](#pictures-of-your-devices).
- **Nothing is collected:** no telemetry, and no accounts except the SmartThings sign-in you start yourself.
- **Themes:** follows light and dark mode on GNOME Shell 46, adapts to GNOME's `accent-color` setting when available, and matches all eight Zorin OS accent themes (`ZorinBlue`, `ZorinBrown`, `ZorinGreen`, `ZorinGrey`, `ZorinOrange`, `ZorinPurple`, `ZorinRed`, `ZorinYellow`, Light and Dark). The connection pop-up follows the active theme too.

## How it fits together

- `extension.js`, `center.js`, `view.js`, `phone_view.js`, `share_view.js`, `find_view.js`, `smartthings_view.js`, `state.js`, `widgets.js`, `motion.js`, and `connection.js` are the GNOME Shell 46 extension. `prefs.js`, `prefs_pictures.js` and `pictures.js` are its settings window, the only part that downloads pictures. Disabling the extension or ending the session stops the `bridge.py --shell` subprocess and releases the profile; locking the screen does not. If the controller crashes it is restarted after a growing delay, which resets once it has run for a minute.
- `bridge.py` is the controller: audio outputs, `seuil.service`, `phone_center.py` ([PHONE.md](docs/PHONE.md)), `quick_share.py`, `smartthings.py` ([SMARTTHINGS.md](docs/SMARTTHINGS.md)), `buds_target.py`, `bluetooth_link.py`, `buds4pro.py` (with `buds2.py` retained in the package), and `buds_features.py`.
- `buds_history.py` is the GTK 4 history window; `buds_popup.py` is the connection card when the controller runs without the panel.

To remove the panel, turn off **Galaxy Control Center** in Extensions. Your Bluetooth pairings stay untouched.

## Build and test

Run tests from this folder with `/usr/bin/python3`:

```sh
/usr/bin/python3 -B -m unittest discover -s tests -v
```

Tests run in private D-Bus sessions, temp `HOME` folders, and simulated system services. `BUDS_HISTORY_GUI_TESTS=1` enables the history window GUI tests; `tests/test_control_center.py` runs state checks with `gjs`; `GALAXY_UI_SMOKE=1` runs the nested GNOME Shell tests (`tests/test_ui_smoke.py`: both themes, the lock screen, your own pictures, and that every animation comes to rest), which also need `xdotool`.

Build the extension archive:

```sh
/usr/bin/python3 -B package.py --out-dir /tmp/buds-build
```

Adding `--install` atomically updates `~/.local/share/gnome-shell/extensions/galaxy-buds@seuil.local` and the **Galaxy Phone** (`local.seuil.GalaxyPhone`) and **Galaxy Buds4 Pro Battery History** (`local.seuil.BudsHistory`) launchers in `~/.local/share/applications` while leaving unrelated extensions, launchers, `~/.config`, `~/.local/state`, and Bluetooth pairings untouched. GNOME Shell loads the updated extension at the next sign-in.

Bug reports and pull requests are welcome. Say which Buds, phone, GNOME and distribution you use, and leave out
Bluetooth addresses and account details.
