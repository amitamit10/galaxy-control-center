# Galaxy Phone Companion (`local.seuil.GalaxyPhone`)

Standalone GTK4/libadwaita companion window for an already-paired **Samsung Galaxy S26 Ultra** via **Zorin Connect 74** on GNOME 46.

- Entry point: `/usr/bin/python3 -B phone.py` (`--page setup` opens Setup directly)
- App ID: `local.seuil.GalaxyPhone`

## Real Samsung S26 Ultra Setup & Permissions

Everything runs over local Wi-Fi (and Bluetooth/Wi-Fi for Quick Share). **USB connections and USB debugging (ADB) are not required or recommended.**

1. **Zorin Connect on the phone**:
   - Keep the phone and laptop on the same Wi-Fi network.
   - Set **Zorin Connect** battery usage to **Unrestricted** in Android app info so One UI does not suspend background sync.
2. **Messages**:
   - Grant **SMS** and **Phone** permissions (Zorin Connect's Messages plugin requires both; Contacts is optional for display names).
   - **Messages** opens Zorin Connect's live Messaging window (`sms`).
   - *Limitation*: Android restricts third-party access to RCS chat databases; RCS threads typically arrive as repliable **Notifications** instead of appearing in the SMS window.
3. **Gallery & Phone storage**:
   - Enable **Filesystem access** in Zorin Connect on the phone (called **Filesystem expose** in older versions).
   - Current `ZorinOS/zorin-connect-android` on Android 11+ exposes `/storage/emulated/0` and requests **All files access** (`MANAGE_EXTERNAL_STORAGE`).
   - *Privacy option*: Because All files access grants broad storage access, you can leave Filesystem access off and use **Quick Share** (`Packet`) or Zorin Connect **Send File** to share only selected photos/files.
   - SFTP mounting works over Wi-Fi (`LanChannel`), not Bluetooth.
4. **Quick Share**:
   - Uses user-installed Flatpak **Packet** (`io.github.nozwock.Packet`).
   - Keep Bluetooth on and both devices on the same Wi-Fi; confirm the pairing code on both screens before accepting transfers.
5. **Remote keyboard**:
   - Enable **Keyboard receiver (via Android keyboard)** in Zorin Connect on the phone.
   - On Samsung One UI: **Settings → General management → Keyboard list and default**, enable **Zorin Connect Remote Keyboard**, and switch to it when typing into a text field from the laptop.
6. **Universal clipboard**:
   - **Laptop to phone**: Controlled by the **Laptop to phone** switch (automatically sends copied text, including sensitive/password text, when enabled).
   - **Phone to laptop**: Android 10+ blocks background clipboard reads; tap **Send Clipboard** in the Zorin Connect persistent notification on the phone.
7. **Phone calls & Notifications**:
   - Grant **Phone** and **Call logs** for incoming/ongoing call audio handling. With the call options on the Phone tab, Zorin Connect pauses media and lowers (or mutes) laptop audio while the phone rings, then restores previous laptop volume/playback after the call ends.
   - Grant **Notification access** on the phone for native GNOME top-bar alerts with **Reply** where supported by the phone app.

## Privacy & Safety Guarantees

- Strictly targets only the paired **Galaxy S26 Ultra**; ignores other paired/unpaired devices and never falls back to another phone.
- Never displays TLS verification keys/encryption details or other devices.
- Never reads Zorin Connect's SMS or contacts caches, never sends SMS or test notifications programmatically, and never mounts or stats remote phone folders on startup.
- Status diagnostics reflect only what the laptop can observe via Zorin Connect D-Bus and GSettings; the laptop cannot directly verify Android permission toggles.

## Unified Top-Bar Galaxy Control Center (`phone_center.py` + `bridge.py`)

`galaxy-buds@seuil.local/phone_center.py` exposes the paired Galaxy S26 Ultra state and actions through `bridge.Controller` so the panel has one backend contract without changing Buds or Auto Switch (`phone`) behaviour.

### `galaxy` State Contract

Every regular `bridge.Controller` state includes a nested `galaxy` object with fixed keys:

- `status`: `"ready" | "offline" | "unpaired" | "unavailable" | "ambiguous"`
- `battery`: `int` (`0..100`) or `null` (when offline, disabled, or invalid)
- `charging`: `bool`
- `network`: canonical mobile network name (`"5G"`, `"LTE"`, `"CDMA"`, `"EDGE"`, `"GPRS"`, `"GSM"`, `"HSPA"`, `"UMTS"`, `"CDMA2000"`, `"iDEN"`) or `""` (empty/`"Unknown"` normalizes to `""` while keeping valid `0..4` signal; non-canonical/untrusted strings are rejected)
- `signal`: `int` (`0..4`) or `null` (cellular hidden with `""` and `null` unless a valid report is present)
- `clipboardSend`, `clipboardReceive`: `bool` or `null` when unknown/not configurable
- `packet`, `messages`, `gallery`, `keyboard`, `galleryBusy`, `ring`: `bool` (`ring` is `true` only when the single paired Galaxy S26 Ultra is `ready` with an enabled zero-parameter `ring` GAction and `findmyphone` not disabled)
- `callPause`: `bool` or `null`
- `ringVolume`: `"lower" | "mute" | "nothing" | "restore"` or `null`
- `talkPause`, `talkMic`: `bool` or `null`; `talkVolume`: like `ringVolume`
- `clipboardPush`, `share`, `link`, `galleryMounted`, `canUnmount`: `bool`, what can be done now
- `batteryTime`: Zorin Connect's estimate in seconds until empty, or full while charging, in 5 minute steps; `null` when it has none
- `batteryFull`, `batteryLow`, `laptopAlerts`: `bool` or `null` when not configurable
- `reconnecting`: `true` for up to 6 seconds after `phoneReconnect`, until the phone is back
- `sent`: `""`, or `"clipboard:N"` / `"link:N"` for the last send Zorin Connect accepted; `N` grows with every send
- `media`: `null` or `{title, artist, playing, toggle, next, previous}` from the phone's own mirrored players (`phone_media.py`). Another phone's player is never used

### UI Actions (`Controller.action`)

Phone actions are handled independently of Buds `busy` or `link.pending` states, reject malformed inputs and unavailable plugins via `Controller.error`, avoid writing unchanged GSettings, and never mutate unrelated preferences:

- `quickShare` (`null`): launches Flatpak Packet on explicit click only.
- `phoneMessages` (`null`): opens Zorin Connect's live SMS UI (`sms`) only.
- `phoneGallery` (`null`): opens the camera folder via async `GalleryController` on explicit click only.
- `phoneKeyboard` (`null`): opens Zorin Connect Remote Input (`keyboard`) only.
- `phoneClipboard` (strict `bool`): turns both `send-content` and `receive-content` off (`false`) or on (`true`) for the selected paired phone only (works offline if known). On dual-write failure, `false` preserves any successful off write while `true` rolls back half-applied opt-in; state always reflects true persisted GSettings.
- `phoneClipboardSend`, `phoneClipboardReceive` (strict `bool`): individual clipboard direction switches.
- `phoneCallPause` (strict `bool`): updates `ringing-pause`.
- `phoneRingVolume` (`"lower" | "mute" | "nothing" | "restore"`): updates `ringing-volume`.
- `phoneTalkPause`, `phoneTalkMic` (strict `bool`), `phoneTalkVolume`: the same for calls in progress.
- `phoneBatteryFull`, `phoneBatteryLow`, `phoneLaptopAlerts` (strict `bool`): one Zorin Connect notification switch each.
- `phoneClipboardPush`, `phoneShare`, `phoneUnmount` (`null`): send the clipboard once, open Zorin Connect's file picker, disconnect the storage.
- `phoneLink` (one `http` or `https` address, at most 2048 characters): opens it on the phone (`shareUri`). Anything else is refused.
- `phoneFiles` (`null`): opens the top of the shared storage, like `phoneGallery` does for the camera folder.
- `shareChoose` (`{to}`), `shareLatest` (`{to, what, name}`), `sharePaths` (`{to, uris}`), with `to` = `"phone"` (Zorin Connect's `shareFile`) or `"nearby"` (Packet). `shareLatest` sends only the file whose name was shown. Packet's sandbox sees only Downloads, so every file is granted to it through the document portal, read only and until you sign out (`quick_share.py`).
- `shareReceive` (strict `bool`), `shareLook`, `shareFolder`, `shareInstall` (`null`). State: `quickShare` = `{packet, phone, receive, ready, name, screenshot, download, sent}`.
- `phoneReconnect` (`null`): looks for the paired phone again, or starts Zorin Connect. Only while the phone is offline or Zorin Connect is not running.
- `phoneMediaToggle`, `phoneMediaNext`, `phoneMediaPrevious` (`null`): sent to the player shown in `media`, if it offers the command.
- `findWeb` (`null`): opens the fixed official Samsung Find site (`https://smartthingsfind.samsung.com/`) via `Gio.AppInfo.launch_default_for_uri_async` regardless of phone state.
- `phoneRing` (`null`): re-checks strict eligibility and invokes the Zorin Connect `ring` action on explicit confirmation only.

Direct launch of `phone.py --page setup` remains available for advanced setup and notification rules.

## Maintenance & Verification

- **Owned files**:
  - `galaxy-buds@seuil.local/phone.py` (GTK4/libadwaita UI)
  - `galaxy-buds@seuil.local/phone_service.py` (D-Bus, GSettings, SFTP mount guards, Quick Share)
  - `galaxy-buds@seuil.local/phone_view.js` (the phone pages of the menu)
  - `galaxy-buds@seuil.local/phone_media.py` (what the phone is playing)
  - `galaxy-buds@seuil.local/phone_center.py` (unified top-bar backend adapter for `bridge.py`)
  - `galaxy-buds@seuil.local/bridge.py` (`Controller` `galaxy` integration)
  - `tests/test_phone_service.py`, `tests/test_phone_app.py`, `tests/test_phone_center.py`, `tests/test_phone_media.py`, `tests/test_phone_center_bridge.py`, `tests/session.conf`
- **Isolated tests** (in-memory GSettings, private `dbus-run-session`, `xvfb-run`, temp `HOME`):
  ```bash
  /usr/bin/python3 -B -m unittest discover -s tests -p 'test_phone*.py'
  ```
