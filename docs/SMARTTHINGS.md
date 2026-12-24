# SmartThings Home Controls (`galaxy-buds@seuil.local`)

Backend integration for **SmartThings** devices and scenes in `bridge.Controller`, built around Samsung's official `@smartthings/cli` (`v3.0.1`) in an isolated per-user environment.

- Owned backend files:
  - [`galaxy-buds@seuil.local/smartthings.py`](../galaxy-buds@seuil.local/smartthings.py) (CLI isolation, portal browser handoff, safety filtering, confirmation state machine)
  - [`galaxy-buds@seuil.local/bridge.py`](../galaxy-buds@seuil.local/bridge.py) (`Controller` `smartHome` state and action wiring)
  - [`install_smartthings.py`](../install_smartthings.py) (pinned user-only CLI installer, offline verifier, uninstaller)
  - [`tests/test_smartthings.py`](../tests/test_smartthings.py), [`tests/test_smartthings_install.py`](../tests/test_smartthings_install.py), [`tests/test_smartthings_bridge.py`](../tests/test_smartthings_bridge.py)

## 1. Exact Setup (User-only, no `sudo`)

Install the pinned `v3.0.1` x86_64 Linux binary from the project folder:

```sh
/usr/bin/python3 -B install_smartthings.py
```

Useful installer modes:

- `--archive <file>`: install from an already-downloaded `smartthings-linux-x64.tgz` without network access.
- `--check`: verify the installed binary offline (directory/file ownership and permissions, `manifest.json`, SHA-256, and `--version` / `--help` in a throwaway environment).
- `--remove`: remove `bin/smartthings` and `manifest.json` (keeps local sign-in data unless you remove it separately).

Pinned release verified by `install_smartthings.py`:

- Source: `https://github.com/SmartThingsCommunity/smartthings-cli/releases/download/%40smartthings/cli%403.0.1/smartthings-linux-x64.tgz` (HTTPS redirects restricted to `github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`)
- Archive size: `49552744` bytes
- Archive SHA-256: `0d5d870f161e07cf04767681c37d5738404bf50a22ea79643744037218d36cae`
- Installed binary: `~/.local/share/galaxy-control-center/smartthings/bin/smartthings` (`0700`)
- Manifest: `~/.local/share/galaxy-control-center/smartthings/manifest.json` (`0600`, stores `version`, `archiveSha256`, `sha256`, `size`, `source`)

`install_smartthings.py` never signs in, lists devices, or modifies desktop/extension/Bluetooth settings. Sign-in happens only later when the user explicitly clicks **Connect** / **Refresh** (`smartRefresh`) in the menu.

## 2. Authentication, File Locations, Permissions & Privacy

### No PAT or Developer App Required

Authentication uses the official SmartThings CLI v3.0.1 browser OAuth 2.0 PKCE flow (public CLI client ID `d18cf96e-c626-4433-bf51-ddbb10c5d1ed` against `https://oauthin-regional.api.smartthings.com/oauth`). No Personal Access Token (PAT) or custom SmartThings Developer App is needed.

- **OAuth scope (`controller:stCli`)**: grants broad read and control access across devices and scenes in the signed-in SmartThings account. The panel restricts what can actually be triggered (see [Device & Scene Limits](#4-device-and-scene-limits)).
- **Automatic refresh tokens**: the CLI stores OAuth access and refresh tokens in `credentials.json` and refreshes automatically via `https://auth-global.api.smartthings.com/oauth/token` when the access token is within 1 hour of expiry.
- **No auto-login on startup or commands**:
  - Controller startup, periodic polling, and menu `refresh` never launch the CLI; `recheck()` only inspects `lstat` metadata on the binary, manifest, and `credentials.json`.
  - Device commands and scene runs execute with `allow_login=False`. If sign-in has expired and the CLI attempts to open a login browser, the controller terminates the CLI process group immediately before any OAuth page is opened, drops the lists, and reports `loginExpired`.

### Exact Storage Locations & Permissions

Everything written by the CLI or wrapper stays in two private per-user trees (never following symlinks, rejecting hard links `st_nlink != 1`, non-regular files, or unowned paths):

- **Binary & manifest** (`~/.local/share/galaxy-control-center/smartthings/`, `0700`):
  - `bin/smartthings` (`0700`, verified against `manifest.json` SHA-256 before execution; `bin/` must contain only `smartthings`, with no `dist_bin/` or `xdg-open` alongside it).
  - `manifest.json` (`0600`).
- **Private CLI runtime & credentials** (`~/.config/galaxy-control-center/smartthings/`, `0700`; parent `~/.config/galaxy-control-center` also `0700`):
  - `data/@smartthings/cli/credentials.json` (`0600`) — verified from the v3.0.1 binary (`envPaths('@smartthings_cli', {suffix: ''})` mapped to `@smartthings/cli` under `XDG_DATA_HOME`).
  - `config/@smartthings/cli/logging.yaml` (`0600`) — sets log4js category `default` level to `"off"` so the CLI does not write request/token logs to disk.
  - `home/`, `config/`, `data/`, `state/`, `cache/`, `tmp/`, `run/`, `run/bin/xdg-open` (`0700` private shim).

Before both `smartRefresh` and post-approval `smartConfirm`, `prepare_environment()` enforces `0700` on all project directories and `0600` on owned single-link `credentials.json` without following symlinks.

### Subprocess Isolation & Browser Handoff

- Every CLI run starts in a new session (`start_new_session=True`) with `umask=0o077`, `stdin=DEVNULL`, `cwd=paths.home`, and a from-scratch environment containing only `HOME`, `PATH=<shim_dir>:/usr/bin:/bin`, private `XDG_*` and `TMPDIR`, `LANG`/`LC_ALL=C.UTF-8`, `TERM=dumb`, `NO_COLOR=1`, `FORCE_COLOR=0`, `CI=1`, and (when needed) `GCC_SMARTTHINGS_FIFO`.
- Inherited tokens (`SMARTTHINGS_TOKEN`, `SMARTTHINGS_PROFILE`), `NODE_OPTIONS`, proxies, `DISPLAY`, `WAYLAND_DISPLAY`, `DBUS_SESSION_BUS_ADDRESS`, and `BROWSER` are never passed to the CLI.
- **Browser handoff on explicit Connect (`smartRefresh`)**:
  1. The CLI starts a local OAuth callback listener on `http://localhost:61973–61975` and invokes `open('http://localhost:<port>/start')`.
  2. Node's `open` package checks `<dirname(import.meta.url)>/xdg-open` (`bin/dist_bin/xdg-open`) before falling back to `xdg-open` on `PATH`. Because `install_smartthings.py` extracts only `smartthings` and `binary_present()` rejects any extra file/directory in `bin/`, `open` selects `xdg-open` on `PATH`, hitting our private `run/bin/xdg-open` shim.
  3. The shim accepts only exact `http://localhost:6197[3-5]/start` URLs and writes just the port number to the private FIFO.
  4. `smartthings.py` opens that URL in the user's regular browser session via `org.freedesktop.portal.OpenURI.OpenURI` (watching `org.freedesktop.portal.Request::Response` for user cancel/failure), falling back to `Gio.AppInfo.launch_default_for_uri` only if the portal D-Bus call fails.
- Raw CLI stdout/stderr, OAuth credentials, and SmartThings device/scene UUIDs are never logged or exposed in `smartHome` state; UI items receive only ephemeral per-refresh random `key` tokens and sanitized labels.

## 3. Cancel or Remove

- **Cancel a pending device/scene action**: send `smartCancel` (`None`), or wait `20` seconds (`PENDING_TTL`) for the single-use `nonce` to expire.
- **Cancel an in-flight sign-in or list refresh**: send `smartCancel` (`None`); the controller terminates (`SIGTERM`, then `SIGKILL`) the entire CLI process group, including its local OAuth HTTP listener.
- **Uninstall the CLI binary**:
  ```sh
  /usr/bin/python3 -B install_smartthings.py --remove
  ```
- **Sign out / remove stored credentials and private state**:
  - Click **Sign out** on the SmartThings page (confirmed via `smartSignOut`, defaulting to **Cancel**) to remove only `credentials.json` while keeping pinned display labels, or delete `~/.config/galaxy-control-center/smartthings/data/@smartthings/cli/credentials.json` manually. Remove `~/.config/galaxy-control-center/smartthings` to wipe everything including `pins.json`.

## 4. Device and Scene Limits

### `smartHome` State & Action Contract

Every `bridge.Controller` state snapshot emits `smartHome`:

```json
{
  "status": "missing | signedOut | idle | loading | ready | error",
  "devices": [{"key": "...", "label": "...", "switchable": true}],
  "scenes": [{"key": "...", "label": "..."}],
  "pending": null,
  "message": "",
  "pinned": []
}
```

When awaiting confirmation, `pending` is `{"nonce": "...", "label": "...", "action": "on|off|run"}`.

Actions handled by `SmartHome.handle_action` (independent of Buds `busy` / `link.pending`):

- `smartRefresh` (`null`): runs read-only `devices --json` and `scenes --json` (retries once after 1 s on a network hiccup only for lists; allows interactive browser login if signed out).
- `smartPrepare` (`{"key": str, "action": "on"|"off"|"run"}`): validates target and safety rules, mints a single-use `nonce` valid for 20 seconds. Sends nothing to the CLI.
- `smartConfirm` (`nonce: str`): consumes the pending `nonce` unconditionally (single-use), re-verifies the binary and private directories/credentials, and runs `devices:commands <uuid> main:switch:on|off` or `scenes:execute <uuid>`. Commands never auto-login and never retry. On success, reports `"Request sent."` (confirming SmartThings accepted the request, not that physical hardware completed it).
- `smartCancel` (`null`): clears a pending confirmation or cancels an in-flight sign-in/refresh. (An already-sent command cannot be rolled back.)
- `smartPin` (`{"label": str, "pinned": bool}`): saves sanitized display labels only (never UUIDs, max 100) in `0600` `pins.json` under `~/.config/galaxy-control-center/smartthings/`.
- `smartSignOut` (`null`): refuses during an active command, cancels any active list or sign-in job, verifies and removes only `credentials.json`, drops lists, and returns to `signedOut` (or `missing`) with a fixed message.

### Safety & Resource Filtering

- **Switchable devices (`is_switchable`)**: a device is marked `switchable: true` only when:
  - It has a non-empty `components` list with unique non-empty component IDs and exactly one `"main"` component.
  - Every component has a non-empty `capabilities` list and every capability ID is in `SAFE_CAPABILITIES` (lights, plugs, switches, and passive sensors/health/power metering — no `lock`, `ovenOperatingState`, `execute`, `momentary`, etc.).
  - Every declared category (if any) is in `SAFE_CATEGORIES` (`Light`, `Switch`, `SmartPlug`, `Outlet`), rejecting all unsafe and unknown categories (`SmartLock`, `Heater`, `Oven`, `Garage Door`, `Water-Valve`, `Television`, `CoffeeMaker`, etc.).
  - Exactly one `switch` capability exists across the whole device, and it is on `"main"` (so multi-outlet power strips are listed with `switchable: false`).
- **Ambiguous / conflicting labels**: device and scene labels are treated as untrusted text (NFC normalized, control/bidi/newline characters replaced, whitespace collapsed, truncated to `48` characters, preserving Unicode including Hebrew). If two or more devices share the same sanitized `label` (case-insensitively, including collisions caused by truncation or outside the `300`-item cap), all colliding devices are forced `switchable: false`. If two or more scenes share the same sanitized `label`, `smartPrepare` refuses them with a fixed message.
- **List caps**: at most `300` devices and `150` scenes are exposed (`truncated` sets `"Showing the first items only; your account has more."`).
- **Command acknowledgement**: `devices:commands` requires exit code `0` and `"Command executed successfully"` on stdout; `scenes:execute` requires exit code `0` and `"Scene executed successfully"` on stdout. `401`/`403` or login prompts on a command drop the lists and transition to `error` (`denied` / `loginExpired`).

### Fixed Status Diagnostics

| `status` | Meaning / Action |
| :--- | :--- |
| `missing` | CLI binary or `manifest.json` missing, malformed, wrong permissions, or `bin/` contains unexpected files (e.g. `dist_bin/xdg-open`). Run `install_smartthings.py`. |
| `signedOut` | CLI installed, no valid single-link owned `credentials.json`. Explicit Connect (`smartRefresh`) triggers browser sign-in. |
| `idle` | CLI installed and `credentials.json` metadata present, nothing listed yet. Click Refresh (`smartRefresh`). |
| `loading` | Sign-in, list refresh, or command dispatch in progress. |
| `ready` | Lists loaded (`devices`, `scenes`). Errors on a command (except `loginExpired`/`denied`) keep `ready` and report a fixed `message`. |
| `error` | Setup/permission check failed, binary hash failed (`badCli`), list/network/data error, or sign-in expired/denied (`loginExpired` / `denied`). |

## 5. Real vs Mock Verification

- **Verified against the real installed `v3.0.1` binary**:
  - Archive size, SHA-256, and binary SHA-256 via `install_smartthings.py --check`.
  - `--version` (`3.0.1`) and `--help` (presence of `devices`, `scenes`, `devices:commands`, `scenes:execute`) in an isolated throwaway `HOME` with stripped environment.
  - Static inspection of the bundled `snapshot/dist_bin/smartthings.mjs` inside the binary for `envPaths` (`@smartthings/cli/credentials.json`, `logging.yaml`), `controller:stCli` OAuth PKCE & refresh endpoints, `open`'s `localXdgOpenPath` vs system `xdg-open` logic, `devices:commands` (`Command executed successfully`), and `scenes:execute` (`Scene executed successfully`).
- **Verified with mocks in isolated test environments (no live SmartThings account, no live browser)**:
  - Full backend unit tests (`tests/test_smartthings.py`), installer tests (`tests/test_smartthings_install.py`), and `bridge.py` end-to-end integration (`tests/test_smartthings_bridge.py`) using private fake `HOME`, `GSETTINGS_BACKEND=memory`, `tests/session.conf` private `dbus-run-session`, mock `org.freedesktop.portal.OpenURI` + `Request::Response`, and a fake CLI script.
  - Live OAuth sign-in, token refresh, and live SmartThings cloud device/scene calls are **not** executed during automated tests and are verified only against the real binary's source and mocked CLI behavior.

Run the SmartThings tests from the project folder:

```sh
/usr/bin/python3 -B -m unittest tests.test_smartthings tests.test_smartthings_install tests.test_smartthings_bridge -v
```
