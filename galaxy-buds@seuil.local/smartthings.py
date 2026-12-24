# SPDX-License-Identifier: GPL-3.0-or-later
"""SmartThings home controls for bridge.Controller, through Samsung's official CLI.

Nothing here talks to SmartThings on its own. The official ``smartthings`` CLI
(v3.0.1, installed per user by ``install_smartthings.py``) does all network and
OAuth work, in a private, isolated environment:

* the CLI's config, data (``credentials.json``), state (logs), cache, HOME and TMPDIR
  live only under ``~/.config/galaxy-control-center/smartthings`` (0700 / 0600);
* its environment is built from scratch (no inherited tokens, profiles, proxies,
  ``NODE_OPTIONS``, display or D-Bus addresses), umask 077, own process group;
* its stdout/stderr are read privately and never logged or shown: only fixed
  messages and sanitized labels reach the menus.

Browser sign-in: the CLI opens its local login page with ``xdg-open``. A private
``xdg-open`` shim (first on the CLI's PATH) accepts only
``http://localhost:6197[3-5]/start`` and passes just the port number back through
a private FIFO. The controller then opens that page in the user's default browser
via the desktop portal (falling back to GIO), in the normal session environment,
so the regular browser profile is used. Commands never sign in: if a command run
asks for a browser, it is stopped before anything is sent.

State contract (``Controller.emit`` key ``smartHome``)::

    {status: 'missing'|'signedOut'|'idle'|'loading'|'ready'|'error',
     devices: [{key, label, switchable}], scenes: [{key, label}],
     pending: null | {nonce, label, action}, message: str, pinned: [str]}

Actions: ``smartRefresh`` (None), ``smartPrepare`` ({key, action}),
``smartConfirm`` (nonce), ``smartCancel`` (None), ``smartPin`` ({label, pinned}),
``smartSignOut`` (None).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import subprocess
import threading
import time
import unicodedata
from typing import Any, Callable

CLI_VERSION = "3.0.1"
SMART_ACTIONS = frozenset({
    "smartRefresh", "smartPrepare", "smartConfirm", "smartCancel", "smartPin", "smartSignOut",
})
STATUSES = ("missing", "signedOut", "idle", "loading", "ready", "error")
LOGIN_PORTS = (61973, 61974, 61975)  # login-authenticator.ts, v3.0.1

PENDING_TTL = 20.0       # seconds a prepared action waits for its confirmation
LIST_TIMEOUT = 60.0      # one list call, signed in
LOGIN_TIMEOUT = 300.0    # waiting for the user in the browser
COMMAND_TIMEOUT = 30.0
MAX_STDOUT = 48 * 1024 * 1024
MAX_STDERR = 64 * 1024
MAX_DEVICES = 300
MAX_SCENES = 150
MAX_PINS = 100
MAX_LABEL = 48
MAX_MESSAGE = 160

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KEY_RE = re.compile(r"[A-Za-z0-9_-]{16,32}")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{22,64}")

# A device is offered On/Off only when everything it can do is in this set: lights,
# plugs and plain switches. Locks, doors, valves, alarms, appliances, thermostats,
# TVs and anything else unknown are listed but not switchable.
SAFE_CAPABILITIES = frozenset({
    "switch", "switchLevel", "colorControl", "colorTemperature", "light", "lightingMode",
    "refresh", "healthCheck", "configuration", "actuator", "sensor", "bridge", "ocf",
    "firmwareUpdate", "signalStrength", "battery", "powerMeter", "energyMeter",
    "powerConsumptionReport", "voltageMeasurement", "currentMeasurement",
    "temperatureMeasurement", "relativeHumidityMeasurement", "illuminanceMeasurement",
    "powerSource",
})
SAFE_CATEGORIES = frozenset({"light", "switch", "smartplug", "outlet"})
UNSAFE_CATEGORIES = frozenset({
    "smartlock", "lock", "door", "garagedoor", "doorbell", "valve", "watervalve", "gasvalve",
    "siren", "securitypanel", "alarm", "camera", "heater", "spaceheater", "oven", "range",
    "cooktop", "microwave", "kettle", "dryer", "washer", "dishwasher", "irrigation",
    "blind", "curtain", "shade", "window", "elevator", "airconditioner", "thermostat",
    "boiler", "waterheater", "robotcleaner", "medicaldevice",
})

MESSAGES = {
    "missing": "Install the SmartThings CLI to use home controls.",
    "browser": "Sign in to SmartThings in your browser…",
    "browserFailed": "Couldn’t open the browser for SmartThings sign-in.",
    "loginCanceled": "SmartThings sign-in was canceled or timed out.",
    "loginExpired": "SmartThings sign-in expired. Click Connect to sign in again.",
    "denied": "SmartThings refused access. Click Connect to sign in again.",
    "network": "Couldn’t reach SmartThings. Check the connection and refresh.",
    "timeout": "SmartThings didn’t answer in time.",
    "failed": "SmartThings didn’t complete that request.",
    "badData": "SmartThings sent data this panel can’t read.",
    "badCli": "The SmartThings CLI install looks damaged. Reinstall it.",
    "canceled": "Canceled.",
    "expired": "That confirmation expired. Choose the action again.",
    "unknownItem": "That item is no longer listed. Refresh and try again.",
    "ambiguous": "More than one SmartThings item has that name. Rename it first.",
    "busy": "Wait for the current SmartThings request to finish.",
    "invalid": "That SmartThings action isn’t available.",
    "notReady": "Refresh SmartThings first.",
    "done": "Request sent.",
    "commandUnknown": "No answer from SmartThings; the action may not have run.",
    "signedOut": "Signed out of SmartThings.",
    "signOutBusy": "Wait for the current command to finish before signing out.",
    "signOutFailed": "Couldn’t remove SmartThings credentials.",
}

LOGGING_YAML = """# Written by Galaxy Control Center: SmartThings CLI logging is off.
appenders:
  quiet:
    type: stderr
categories:
  default:
    appenders: [quiet]
    level: "off"
"""

# Private xdg-open: the only browser path the CLI has. It forwards just a port number.
SHIM = """#!/usr/bin/python3 -I
# Written by Galaxy Control Center. Accepts only the SmartThings CLI's local login page.
import os, sys
PAGES = {"http://localhost:%d/start" % port: port for port in (61973, 61974, 61975)}
port = PAGES.get(sys.argv[1]) if len(sys.argv) == 2 else None
fifo = os.environ.get("GCC_SMARTTHINGS_FIFO", "")
if port is None or not fifo:
    sys.exit(3)
try:
    fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.write(fd, b"%d\\n" % port)
    finally:
        os.close(fd)
except OSError:
    sys.exit(4)
"""


class Paths:
    """Fixed per-user locations. Nothing outside these is read or written."""

    def __init__(self, home: Path | None = None) -> None:
        home = Path(home) if home is not None else Path.home()
        self.install = home / ".local/share/galaxy-control-center/smartthings"
        self.binary = self.install / "bin/smartthings"
        self.manifest = self.install / "manifest.json"
        self.root = home / ".config/galaxy-control-center/smartthings"
        self.home = self.root / "home"
        self.config = self.root / "config"
        self.data = self.root / "data"
        self.state = self.root / "state"
        self.cache = self.root / "cache"
        self.tmp = self.root / "tmp"
        self.run = self.root / "run"
        self.shim_dir = self.run / "bin"
        self.shim = self.shim_dir / "xdg-open"
        self.cli_config = self.config / "@smartthings/cli"
        self.cli_data = self.data / "@smartthings/cli"
        # Exact file the v3.0.1 CLI uses: envPaths('@smartthings_cli').data + /credentials.json
        self.credentials = self.cli_data / "credentials.json"
        self.pins = self.root / "pins.json"
        self.logging = self.cli_config / "logging.yaml"

    def private_dirs(self) -> list[Path]:
        return [self.root, self.home, self.config, self.data, self.state, self.cache, self.tmp,
                self.run, self.shim_dir, self.cli_config.parent, self.cli_config,
                self.cli_data.parent, self.cli_data]


def _owned_dir(path: Path) -> None:
    """Create a directory if absent, then verify via lstat it is a real owned directory."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError("unsafe SmartThings parent directory")


def _private_dir(path: Path) -> None:
    """Create or repair one 0700 directory owned by us; never follow a symlink."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError("unsafe SmartThings directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)


def _write_private(path: Path, text: str, mode: int) -> None:
    """Atomically write a small file we own (0600/0700), only when it changed."""
    data = text.encode()
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError("unsafe SmartThings file")
        if stat.S_IMODE(info.st_mode) == mode and info.st_size == len(data):
            with open(path, "rb") as handle:
                if handle.read() == data:
                    return
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _load_pins(paths: Paths) -> list[str]:
    """Read saved pinned display labels (never UUIDs) from 0600 pins.json, failing closed."""
    uid = os.getuid()
    for directory in (paths.root.parent, paths.root):
        try:
            dinfo = os.lstat(directory)
        except OSError:
            return []
        if not stat.S_ISDIR(dinfo.st_mode) or dinfo.st_uid != uid:
            return []
    try:
        info = os.lstat(paths.pins)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or info.st_nlink != 1 or info.st_size > 16384):
            return []
        raw = json.loads(paths.pins.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    pins: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, str):
            continue
        label = sanitize_text(entry, MAX_LABEL, "")
        if not label or label in seen or UUID_RE.search(label):
            continue
        seen.add(label)
        pins.append(label)
        if len(pins) >= MAX_PINS:
            break
    return pins


def _save_pins(paths: Paths, pins: list[str]) -> None:
    _owned_dir(paths.root.parent.parent)  # ~/.config
    _private_dir(paths.root.parent)        # ~/.config/galaxy-control-center
    _private_dir(paths.root)
    _write_private(paths.pins, json.dumps(pins, ensure_ascii=False), 0o600)


def _unlink_credentials(paths: Paths) -> bool:
    """Remove only credentials.json after lstat checks. Returns True if removed or absent."""
    uid = os.getuid()
    for directory in (paths.root.parent, paths.root, paths.data,
                      paths.cli_data.parent, paths.cli_data):
        try:
            dinfo = os.lstat(directory)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not stat.S_ISDIR(dinfo.st_mode) or dinfo.st_uid != uid:
            return False
    try:
        info = os.lstat(paths.credentials)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1:
        return False
    try:
        os.unlink(paths.credentials)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _guard_credentials(paths: Paths) -> None:
    """Verify credentials.json (if present via lstat) is an unshared regular owned 0600 file."""
    try:
        info = os.lstat(paths.credentials)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise PermissionError("unsafe SmartThings credentials file")
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.chmod(paths.credentials, 0o600)


def prepare_environment(paths: Paths) -> None:
    """Private CLI directories, logging off, credentials guard and xdg-open shim. Idempotent."""
    _owned_dir(paths.root.parent.parent)  # ~/.config
    _private_dir(paths.root.parent)        # ~/.config/galaxy-control-center
    for directory in paths.private_dirs():
        _private_dir(directory)
    _write_private(paths.logging, LOGGING_YAML, 0o600)
    _write_private(paths.shim, SHIM, 0o700)
    _guard_credentials(paths)


def cli_environment(paths: Paths, fifo: Path | None) -> dict[str, str]:
    """The CLI's complete environment. Nothing is inherited from this process."""
    env = {
        "HOME": str(paths.home),
        "PATH": f"{paths.shim_dir}:/usr/bin:/bin",
        "XDG_CONFIG_HOME": str(paths.config),
        "XDG_DATA_HOME": str(paths.data),
        "XDG_STATE_HOME": str(paths.state),
        "XDG_CACHE_HOME": str(paths.cache),
        "TMPDIR": str(paths.tmp),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
        "CI": "1",
    }
    if fifo is not None:
        env["GCC_SMARTTHINGS_FIFO"] = str(fifo)
    return env


def credentials_present(paths: Paths) -> bool:
    """Whether the CLI holds a sign-in. Only metadata is checked, never contents."""
    uid = os.getuid()
    for directory in (paths.root.parent, paths.root, paths.data,
                      paths.cli_data.parent, paths.cli_data):
        try:
            dinfo = os.lstat(directory)
        except OSError:
            return False
        if not stat.S_ISDIR(dinfo.st_mode) or dinfo.st_uid != uid:
            return False
    try:
        info = os.lstat(paths.credentials)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == uid
            and info.st_nlink == 1 and info.st_size > 2)


def _safe_install_dirs(paths: Paths) -> bool:
    uid = os.getuid()
    share = paths.install.parent.parent
    try:
        sinfo = os.lstat(share)
    except OSError:
        return False
    if not stat.S_ISDIR(sinfo.st_mode) or sinfo.st_uid != uid:
        return False
    for directory in (paths.install.parent, paths.install, paths.binary.parent):
        try:
            info = os.lstat(directory)
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            return False
    return True


def read_manifest(paths: Paths) -> dict[str, Any] | None:
    if not _safe_install_dirs(paths):
        return None
    try:
        info = os.lstat(paths.manifest)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 4096):
            return None
        data = json.loads(paths.manifest.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != CLI_VERSION:
        return None
    if not isinstance(data.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"]):
        return None
    if type(data.get("size")) is not int:
        return None
    return data


def binary_present(paths: Paths) -> bool:
    """Cheap check (no hashing): installed, regular, ours, executable, size as recorded."""
    manifest = read_manifest(paths)
    if manifest is None:
        return False
    try:
        info = os.lstat(paths.binary)
        entries = [p.name for p in paths.binary.parent.iterdir()]
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o022 and info.st_mode & 0o100
            and info.st_size == manifest["size"]
            and entries == [paths.binary.name])


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sanitize_text(value: Any, limit: int, fallback: str) -> str:
    """Printable single line for local display: no controls, bidi overrides or newlines."""
    if not isinstance(value, str):
        return fallback
    value = unicodedata.normalize("NFC", value[: limit * 4])
    kept = []
    for char in value:
        category = unicodedata.category(char)
        if category in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            kept.append(" ")
        else:
            kept.append(char)
    text = " ".join("".join(kept).split())
    if not text:
        return fallback
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _capabilities(component: dict) -> set[str] | None:
    caps = component.get("capabilities")
    if not isinstance(caps, list) or not caps:
        return None
    found = set()
    for cap in caps:
        if not isinstance(cap, dict) or not isinstance(cap.get("id"), str) or not cap["id"]:
            return None
        found.add(cap["id"])
    return found


def _categories(component: dict) -> set[str] | None:
    raw = component.get("categories")
    if raw is None:
        return set()
    if not isinstance(raw, list):
        return None
    names = set()
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            return None
        names.add(item["name"].replace(" ", "").replace("_", "").replace("-", "").lower())
    return names


def is_switchable(device: dict) -> bool:
    """One unambiguous on/off target: 'switch' on the main component only, and nothing
    beyond lights, plugs and switches anywhere on the device."""
    components = device.get("components")
    if not isinstance(components, list) or not components:
        return False
    main = None
    switches = 0
    seen_components: set[str] = set()
    for component in components:
        if not isinstance(component, dict):
            return False
        comp_id = component.get("id")
        if not isinstance(comp_id, str) or not comp_id or comp_id in seen_components:
            return False
        seen_components.add(comp_id)
        caps = _capabilities(component)
        if caps is None or not caps <= SAFE_CAPABILITIES:
            return False
        cats = _categories(component)
        if cats is None or (cats & UNSAFE_CATEGORIES) or not cats <= SAFE_CATEGORIES:
            return False
        if "switch" in caps:
            switches += 1
        if comp_id == "main":
            main = caps
    return main is not None and "switch" in main and switches == 1


def _mark_ambiguous(items: list[dict], *, disable_switchable: bool = False) -> None:
    """Flag items whose sanitized label collides (case-insensitively, including truncation)."""
    counts: dict[str, int] = {}
    for item in items:
        key = item["label"].casefold()
        counts[key] = counts.get(key, 0) + 1
    for item in items:
        ambiguous = counts[item["label"].casefold()] > 1
        item["ambiguous"] = ambiguous
        if ambiguous and disable_switchable:
            item["switchable"] = False


def parse_devices(raw: bytes) -> list[dict] | None:
    """[{id, label, switchable, ambiguous}] from ``devices --json``; None if not that shape."""
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    devices = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            return None
        device_id = item.get("deviceId")
        if not isinstance(device_id, str) or not UUID_RE.fullmatch(device_id) or device_id in seen:
            continue
        seen.add(device_id)
        name = item.get("label") if isinstance(item.get("label"), str) and item["label"].strip() \
            else item.get("name")
        devices.append({"id": device_id,
                        "label": sanitize_text(name, MAX_LABEL, "Unnamed device"),
                        "switchable": is_switchable(item)})
    _mark_ambiguous(devices, disable_switchable=True)
    return devices


def parse_scenes(raw: bytes) -> list[dict] | None:
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    scenes = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            return None
        scene_id = item.get("sceneId")
        if not isinstance(scene_id, str) or not UUID_RE.fullmatch(scene_id) or scene_id in seen:
            continue
        seen.add(scene_id)
        scenes.append({"id": scene_id,
                       "label": sanitize_text(item.get("sceneName"), MAX_LABEL, "Unnamed scene")})
    _mark_ambiguous(scenes)
    return scenes


def classify_failure(stderr: bytes) -> str:
    """Map private CLI stderr to one fixed message key. stderr itself is discarded."""
    text = stderr[-MAX_STDERR:].decode("utf-8", "replace").lower()
    if any(word in text for word in ("401", "403", "unauthorized", "forbidden",
                                     "unable to obtain user credentials",
                                     "unable to get authentication info")):
        return "denied"
    if any(word in text for word in ("enotfound", "econnrefused", "econnreset", "etimedout",
                                     "eai_again", "network error", "socket hang up",
                                     "getaddrinfo")):
        return "network"
    return "failed"


class _Run:
    """One CLI invocation in the worker thread: bounded output, deadline, cancel, login."""

    def __init__(self, job: "_Job", argv: list[str], allow_login: bool, timeout: float) -> None:
        self.job = job
        self.argv = argv
        self.allow_login = allow_login
        self.timeout = timeout
        self.browser = False      # the CLI asked for the sign-in page during this run
        self.login_refused = False
        self.timed_out = False
        self.result: tuple[int | None, bytes, bytes] = (None, b"", b"")

    def execute(self) -> tuple[int | None, bytes, bytes]:
        paths = self.job.paths
        fifo = paths.run / f"login-{secrets.token_hex(8)}"
        os.mkfifo(fifo, 0o600)
        fifo_fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        # Our own writer end keeps the FIFO from reading as EOF after the shim closes it.
        keep_fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        proc = None
        try:
            proc = subprocess.Popen(
                [str(paths.binary), *self.argv[1:]], executable=str(paths.binary),
                env=cli_environment(paths, fifo), cwd=str(paths.home),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, close_fds=True, start_new_session=True, umask=0o077)
            self.job.attach(proc)
            return self._pump(proc, fifo_fd)
        finally:
            if proc is not None:
                self.job.kill(proc)
                for stream in (proc.stdout, proc.stderr):
                    try:
                        stream.close()
                    except OSError:
                        pass
                self.job.attach(None)
            os.close(fifo_fd)
            os.close(keep_fd)
            try:
                os.unlink(fifo)
            except OSError:
                pass

    def _pump(self, proc: subprocess.Popen, fifo_fd: int) -> tuple[int | None, bytes, bytes]:
        out, err, ports = bytearray(), bytearray(), bytearray()
        streams = {proc.stdout.fileno(): out, proc.stderr.fileno(): err}
        deadline = time.monotonic() + self.timeout
        drain_until = None
        while streams:
            if self.job.cancelled.is_set():
                return None, b"", bytes(err)
            now = time.monotonic()
            left = deadline - now
            if left <= 0:
                self.timed_out = True
                return None, b"", bytes(err)
            if drain_until is None and proc.poll() is not None:
                # Exited. Something it started may still hold the pipes: don't wait for EOF.
                drain_until = now + 0.5
            if drain_until is not None and now >= drain_until:
                break
            ready, _, _ = select.select(list(streams) + [fifo_fd], [], [], min(left, 0.1))
            for fd in ready:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if fd == fifo_fd:
                    ports.extend(chunk[:16])
                    while b"\n" in ports:
                        line, _, rest = ports.partition(b"\n")
                        ports[:] = rest
                        if not self._login_requested(line):
                            return None, b"", bytes(err)
                        deadline = max(deadline, time.monotonic() + LOGIN_TIMEOUT)
                    continue
                if not chunk:
                    del streams[fd]
                    continue
                buffer = streams[fd]
                if fd == proc.stdout.fileno():
                    if len(buffer) + len(chunk) > MAX_STDOUT:
                        return None, b"", bytes(err)
                    buffer.extend(chunk)
                else:
                    buffer.extend(chunk)
                    del buffer[:-MAX_STDERR]
        try:
            code = proc.wait(timeout=max(0.1, min(5.0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            self.timed_out = True
            return None, b"", bytes(err)
        return code, bytes(out), bytes(err)

    def _login_requested(self, line: bytes) -> bool:
        try:
            port = int(line.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            return False
        if port not in LOGIN_PORTS:
            return False
        if not self.allow_login:
            self.login_refused = True
            return False
        if not self.browser:
            self.browser = True
            self.job.open_login(port)
        return True


class _Job:
    """Background worker for one user request. Results come back on the main loop."""

    def __init__(self, owner: "SmartHome", kind: str) -> None:
        self.owner = owner
        self.paths = owner.paths
        self.kind = kind
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None

    def start(self, work: Callable[["_Job"], tuple]) -> None:
        def run():
            try:
                result = work(self)
            except Exception:  # noqa: BLE001 - never let details escape; fixed message only
                result = ("error", "failed")
            self.owner._post(self, result)
        self.thread = threading.Thread(target=run, name="smartthings", daemon=True)
        self.thread.start()

    def attach(self, proc: subprocess.Popen | None) -> None:
        with self.lock:
            self.proc = proc
        if proc is not None and self.cancelled.is_set():
            self.kill(proc)

    def cancel(self, wait: bool = False) -> None:
        """Ask the CLI to stop. The worker finishes the kill unless ``wait`` (teardown)."""
        self.cancelled.set()
        with self.lock:
            proc = self.proc
        if proc is None:
            return
        if wait:
            self.kill(proc)
        elif proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

    @staticmethod
    def kill(proc: subprocess.Popen) -> None:
        """Stop the CLI and everything it started (its OAuth listener included)."""
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # stragglers left in the group
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    def open_login(self, port: int) -> None:
        self.owner._idle(lambda: self.owner._open_login(self, port))

    def run(self, argv: list[str], allow_login: bool, timeout: float) -> _Run:
        runner = _Run(self, argv, allow_login, timeout)
        runner.result = runner.execute()
        return runner

    def check_binary(self) -> bool:
        manifest = read_manifest(self.paths)
        if manifest is None or not binary_present(self.paths):
            return False
        info = os.stat(self.paths.binary)
        stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
        if self.owner._verified == stamp:
            return True
        if not hmac.compare_digest(sha256_file(self.paths.binary), manifest["sha256"]):
            return False
        self.owner._verified = stamp
        return True


def _default_idle(callback: Callable[[], Any]) -> None:
    from gi.repository import GLib

    def once():
        callback()
        return False
    GLib.idle_add(once)


def _default_timeout(seconds: float, callback: Callable[[], Any]) -> Any:
    from gi.repository import GLib

    def once():
        callback()
        return False
    return GLib.timeout_add(int(seconds * 1000), once)


def _default_cancel_timeout(handle: Any) -> None:
    from gi.repository import GLib
    GLib.source_remove(handle)


def _valid_login_uri(uri: str) -> bool:
    return any(uri == f"http://localhost:{port}/start" for port in LOGIN_PORTS)


def open_in_session_browser(uri: str, done: Callable[[bool], None]) -> None:
    """Open a local login page in the user's default browser and profile.

    The desktop portal launches it from the session (outside this controller's
    sandboxing, e.g. NoNewPrivileges); GIO's default handler is the fallback."""
    if not _valid_login_uri(uri):
        done(False)
        return
    from gi.repository import Gio, GLib

    finished = False
    sub_id = 0
    cleanup_id = 0
    request_path: str | None = None
    early_responses: dict[str, int] = {}
    bus = None

    def finish(ok: bool) -> None:
        nonlocal finished, sub_id, cleanup_id
        if finished:
            return
        finished = True
        if sub_id and bus is not None:
            bus.signal_unsubscribe(sub_id)
            sub_id = 0
        if cleanup_id:
            GLib.source_remove(cleanup_id)
            cleanup_id = 0
        done(ok)

    def fallback() -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
            finish(True)
        except GLib.Error:
            finish(False)

    def on_response(_connection, _sender, object_path, _iface, _signal, params) -> None:
        code = int(params.unpack()[0])
        if request_path is None:
            early_responses[object_path] = code
            return
        if object_path == request_path:
            finish(code == 0)

    def replied(connection, result) -> None:
        nonlocal request_path, sub_id
        try:
            res = connection.call_finish(result)
            handle = res.unpack()[0]
        except GLib.Error:
            if sub_id and bus is not None:
                bus.signal_unsubscribe(sub_id)
                sub_id = 0
            fallback()
            return
        if not isinstance(handle, str) or not handle.startswith("/"):
            finish(False)
            return
        request_path = handle
        if handle in early_responses:
            code = early_responses.pop(handle)
            finish(code == 0)
        early_responses.clear()

    def cleanup_timeout() -> bool:
        nonlocal sub_id, cleanup_id
        cleanup_id = 0
        if sub_id and bus is not None:
            bus.signal_unsubscribe(sub_id)
            sub_id = 0
        return False

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        sub_id = bus.signal_subscribe(
            "org.freedesktop.portal.Desktop",
            "org.freedesktop.portal.Request",
            "Response",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            on_response,
        )
        cleanup_id = GLib.timeout_add(int(LOGIN_TIMEOUT * 1000), cleanup_timeout)
        options = {"handle_token": GLib.Variant("s", f"gcc_{secrets.token_hex(8)}")}
        bus.call("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                 "org.freedesktop.portal.OpenURI", "OpenURI",
                 GLib.Variant("(ssa{sv})", ("", uri, options)), GLib.VariantType("(o)"),
                 Gio.DBusCallFlags.NONE, 10000, None, replied)
    except GLib.Error:
        fallback()


class SmartHome:
    """Owns the ``smartHome`` state and its four actions. Main loop only, except _Job."""

    def __init__(self, on_update: Callable[[], None], *, home: Path | None = None,
                 open_uri: Callable[[str, Callable[[bool], None]], None] | None = None,
                 idle: Callable[[Callable[[], Any]], None] | None = None,
                 timeout_add: Callable[[float, Callable[[], Any]], Any] | None = None,
                 timeout_remove: Callable[[Any], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.paths = Paths(home)
        self._on_update = on_update
        self._open_uri = open_uri or open_in_session_browser
        self._idle = idle or _default_idle
        self._timeout_add = timeout_add or _default_timeout
        self._timeout_remove = timeout_remove or _default_cancel_timeout
        self._clock = clock
        self._closed = False
        self._job: _Job | None = None
        self._verified: tuple | None = None
        self._items: dict[str, dict] = {}
        self._devices: list[dict] = []
        self._scenes: list[dict] = []
        self._pinned: list[str] = _load_pins(self.paths)
        self._pending: dict | None = None   # {nonce, key, action, label, expires}
        self._pending_timer = None
        self._message = ""
        self._status = self._resting_status()

    # Public, main loop

    @property
    def state(self) -> dict[str, Any]:
        pending = None
        if self._pending is not None:
            pending = {k: self._pending[k] for k in ("nonce", "label", "action")}
        return {"status": self._status,
                "devices": [dict(d) for d in self._devices],
                "scenes": [dict(s) for s in self._scenes],
                "pending": pending,
                "message": self._message,
                "pinned": list(self._pinned)}

    def recheck(self) -> None:
        """Cheap local re-check (file metadata only) when nothing has been loaded."""
        if self._closed or self._job is not None or self._status not in ("missing", "signedOut",
                                                                         "idle"):
            return
        status = self._resting_status()
        if status != self._status:
            self._status = status
            self._message = ""
            self._emit()

    def handle_action(self, name: str, value: Any = None) -> bool:
        if name not in SMART_ACTIONS:
            return False
        if self._closed:
            return True
        if name == "smartRefresh":
            self._refresh(value)
        elif name == "smartPrepare":
            self._prepare(value)
        elif name == "smartConfirm":
            self._confirm(value)
        elif name == "smartPin":
            self._pin(value)
        elif name == "smartSignOut":
            self._sign_out(value)
        else:
            self._cancel(value)
        return True

    def stop(self) -> None:
        self._closed = True
        self._clear_pending()
        job, self._job = self._job, None
        if job is not None:
            job.cancel(wait=True)  # no CLI or OAuth listener outlives the controller

    # Actions

    def _refresh(self, value: Any) -> None:
        if value is not None:
            return self._say("invalid")
        if self._job is not None:
            return self._say("busy")
        self._clear_pending()
        if not binary_present(self.paths):
            self._status = "missing"
            self._message = MESSAGES["missing"]
            self._drop_lists()
            return self._emit()
        try:
            prepare_environment(self.paths)
        except OSError:
            self._status = "error"
            self._message = MESSAGES["failed"]
            self._drop_lists()
            return self._emit()
        self._status = "loading"
        self._message = ""
        job = self._job = _Job(self, "list")
        job.start(_list_work)
        self._emit()

    def _prepare(self, value: Any) -> None:
        if self._job is not None:
            return self._say("busy")
        if self._status != "ready":
            return self._say("notReady")
        if not isinstance(value, dict) or set(value) != {"key", "action"}:
            return self._say("invalid")
        key, action = value["key"], value["action"]
        if not isinstance(key, str) or not KEY_RE.fullmatch(key) or action not in ("on", "off",
                                                                                   "run"):
            return self._say("invalid")
        item = self._items.get(key)
        if item is None:
            return self._say("unknownItem")
        if (item["kind"] == "scene") != (action == "run"):
            return self._say("invalid")
        if item.get("ambiguous"):
            return self._say("ambiguous")
        if item["kind"] == "device" and not item["switchable"]:
            return self._say("invalid")
        self._clear_pending()
        self._pending = {"nonce": secrets.token_urlsafe(24), "key": key, "action": action,
                         "label": item["label"], "expires": self._clock() + PENDING_TTL}
        self._pending_timer = self._timeout_add(PENDING_TTL, self._pending_expired)
        self._message = ""
        self._emit()

    def _confirm(self, value: Any) -> None:
        pending = self._pending
        # Single use: whatever happens next, this confirmation is spent.
        self._clear_pending()
        if pending is None or not isinstance(value, str) or not NONCE_RE.fullmatch(value) \
                or not hmac.compare_digest(value.encode(), pending["nonce"].encode()):
            return self._say("expired" if pending is None else "invalid")
        if self._clock() >= pending["expires"]:
            return self._say("expired")
        if self._job is not None:
            return self._say("busy")
        item = self._items.get(pending["key"])
        if self._status != "ready" or item is None:
            return self._say("unknownItem")
        if item["kind"] == "scene":
            argv = ["smartthings", "scenes:execute", item["id"]]
            verb = "Running"
        else:
            argv = ["smartthings", "devices:commands", item["id"], f"main:switch:{pending['action']}"]
            verb = "Turning on" if pending["action"] == "on" else "Turning off"
        if not binary_present(self.paths):
            self._status = "missing"
            self._message = MESSAGES["missing"]
            self._drop_lists()
            return self._emit()
        try:
            prepare_environment(self.paths)
        except OSError:
            self._status = "error"
            self._message = MESSAGES["failed"]
            self._drop_lists()
            return self._emit()
        self._status = "loading"
        self._message = f"{verb} “{item['label']}”…"
        job = self._job = _Job(self, "command")
        job.start(lambda j: _command_work(j, argv, item["kind"]))
        self._emit()

    def _cancel(self, value: Any) -> None:
        if value is not None:
            return self._say("invalid")
        if self._pending is not None:
            self._clear_pending()
            self._message = MESSAGES["canceled"]
            return self._emit()
        job = self._job
        if job is not None and job.kind == "list":
            # Stops a sign-in or list in progress; a sent command can't be taken back.
            self._job = None
            job.cancel()
            self._drop_lists()
            self._status = self._resting_status()
            self._message = MESSAGES["canceled"]
            self._emit()

    def _pin(self, value: Any) -> None:
        if not isinstance(value, dict) or set(value) != {"label", "pinned"}:
            return self._say("invalid")
        raw_label, pinned = value["label"], value["pinned"]
        if not isinstance(raw_label, str) or type(pinned) is not bool:
            return self._say("invalid")
        label = sanitize_text(raw_label, MAX_LABEL, "")
        if not label or UUID_RE.search(label):
            return self._say("invalid")
        if pinned:
            if label in self._pinned:
                return
            if len(self._pinned) >= MAX_PINS:
                return self._say("invalid")
            updated = [*self._pinned, label]
        else:
            if label not in self._pinned:
                return
            updated = [item for item in self._pinned if item != label]
        try:
            _save_pins(self.paths, updated)
        except OSError:
            return self._say("failed")
        self._pinned = updated
        self._emit()

    def _sign_out(self, value: Any) -> None:
        if value is not None:
            return self._say("invalid")
        job = self._job
        if job is not None and job.kind == "command":
            return self._say("signOutBusy")
        self._clear_pending()
        if job is not None:
            self._job = None
            job.cancel(wait=True)  # or it could still save a fresh sign-in after the removal
        removed = _unlink_credentials(self.paths)
        if not removed:
            self._status = self._resting_status()
            self._message = MESSAGES["signOutFailed"]
            return self._emit()
        self._drop_lists()
        self._status = self._resting_status()
        self._message = MESSAGES["signedOut"]
        self._emit()

    # Internals

    def _resting_status(self) -> str:
        if not binary_present(self.paths):
            return "missing"
        return "idle" if credentials_present(self.paths) else "signedOut"

    def _say(self, key: str) -> None:
        self._message = MESSAGES[key]
        self._emit()

    def _emit(self) -> None:
        if not self._closed:
            self._on_update()

    def _drop_lists(self) -> None:
        self._items = {}
        self._devices = []
        self._scenes = []

    def _clear_pending(self) -> None:
        self._pending = None
        if self._pending_timer is not None:
            self._timeout_remove(self._pending_timer)
            self._pending_timer = None

    def _pending_expired(self) -> None:
        self._pending_timer = None
        if self._pending is not None and not self._closed:
            self._pending = None
            self._message = MESSAGES["expired"]
            self._emit()

    def _open_login(self, job: _Job, port: int) -> None:
        if self._closed or job is not self._job or job.cancelled.is_set():
            return
        self._message = MESSAGES["browser"]
        self._emit()

        def done(ok: bool) -> None:
            if not ok and job is self._job and not self._closed:
                self._job = None
                job.cancel()
                self._drop_lists()
                resting = self._resting_status()
                self._status = "error" if resting == "idle" else resting
                self._message = MESSAGES["browserFailed"]
                self._emit()
        self._open_uri(f"http://localhost:{port}/start", done)

    def _post(self, job: _Job, result: tuple) -> None:
        self._idle(lambda: self._finish(job, result))

    def _finish(self, job: _Job, result: tuple) -> None:
        if self._closed or job is not self._job:
            return
        self._job = None
        outcome = result[0]
        if outcome == "lists":
            devices, scenes, truncated = result[1], result[2], result[3]
            self._items = {}
            self._devices = []
            self._scenes = []
            for device in devices:
                key = self._new_key()
                self._items[key] = {"kind": "device", **device}
                self._devices.append({"key": key, "label": device["label"],
                                      "switchable": device["switchable"]})
            for scene in scenes:
                key = self._new_key()
                self._items[key] = {"kind": "scene", "switchable": False, **scene}
                self._scenes.append({"key": key, "label": scene["label"]})
            self._status = "ready"
            self._message = ("Showing the first items only; your account has more."
                             if truncated else "")
        elif outcome == "done":
            self._status = "ready"
            self._message = MESSAGES["done"]
        elif outcome == "commandError":
            # Keep the lists: the command failed or its result is unknown. No retry.
            self._status = "ready"
            self._message = MESSAGES[result[1]]
        else:  # "error": sign-in or list failures, and expired sign-in on a command
            self._drop_lists()
            key = result[1]
            resting = self._resting_status()
            if resting == "missing":
                self._status, key = "missing", "missing"
            elif resting == "signedOut":
                self._status = "signedOut"
            else:
                self._status = "error"
            self._message = MESSAGES.get(key, MESSAGES["failed"])
        self._emit()

    def _new_key(self) -> str:
        while True:
            key = secrets.token_urlsafe(18)
            if key not in self._items:
                return key


def _list_work(job: _Job) -> tuple:
    if not job.check_binary():
        return ("error", "badCli")
    lists = {}
    for name, parse in (("devices", parse_devices), ("scenes", parse_scenes)):
        attempts = 0
        while True:
            attempts += 1
            run = job.run(["smartthings", name, "--json"], allow_login=True,
                          timeout=LIST_TIMEOUT)
            code, out, err = run.result
            if job.cancelled.is_set():
                return ("error", "canceled")
            if code == 0:
                try:
                    _guard_credentials(job.paths)
                except OSError:
                    return ("error", "failed")
                parsed = parse(out)
                if parsed is None:
                    return ("error", "badData")
                lists[name] = parsed
                break
            if run.browser and not credentials_present(job.paths):
                return ("error", "loginCanceled")
            if run.timed_out:
                return ("error", "timeout")
            reason = classify_failure(err)
            # Read-only lists may be retried once after a network hiccup; commands never are.
            if reason == "network" and attempts == 1:
                time.sleep(1.0)
                continue
            return ("error", reason)
    devices = sorted(lists["devices"], key=lambda d: (d["label"].casefold(), d["label"]))
    scenes = sorted(lists["scenes"], key=lambda s: (s["label"].casefold(), s["label"]))
    truncated = len(devices) > MAX_DEVICES or len(scenes) > MAX_SCENES
    return ("lists", devices[:MAX_DEVICES], scenes[:MAX_SCENES], truncated)


def _command_work(job: _Job, argv: list[str], kind: str) -> tuple:
    # Re-validate what goes on the command line: fixed verbs, a UUID, a fixed command.
    if argv[1] == "scenes:execute":
        valid = len(argv) == 3 and kind == "scene" and UUID_RE.fullmatch(argv[2])
    else:
        valid = (len(argv) == 4 and kind == "device" and argv[1] == "devices:commands"
                 and UUID_RE.fullmatch(argv[2]) and argv[3] in ("main:switch:on",
                                                                "main:switch:off"))
    if not valid:
        return ("commandError", "invalid")
    if not job.check_binary():
        return ("error", "badCli")
    try:
        _guard_credentials(job.paths)
    except OSError:
        return ("error", "failed")
    run = job.run(argv, allow_login=False, timeout=COMMAND_TIMEOUT)
    code, out, err = run.result
    if run.login_refused:
        return ("error", "loginExpired")
    if job.cancelled.is_set() or run.timed_out:
        return ("commandError", "commandUnknown")
    if code != 0:
        reason = classify_failure(err)
        if reason == "denied":
            return ("error", "denied")
        return ("commandError", reason)
    expected = b"Scene executed successfully" if kind == "scene" else b"Command executed successfully"
    if expected not in out:
        return ("commandError", "failed")
    return ("done",)
