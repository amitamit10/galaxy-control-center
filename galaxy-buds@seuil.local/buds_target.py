# SPDX-License-Identifier: GPL-3.0-or-later
"""Which paired Bluetooth device is the Galaxy Buds4 Pro (SM-R640), and binding Seuil to it.

Everything here is passive. The target comes from BlueZ's own object list
(org.freedesktop.DBus.ObjectManager.GetManagedObjects), as already paired by the user in
GNOME Settings: nothing scans, pairs, connects or guesses an address. Exactly one paired
device that is unmistakably a Galaxy Buds4 Pro is the target; none, several, a Buds2, a
non-Pro or a look-alike is never one, and nothing falls back to an older or the first device.

Public interface (pure, no D-Bus, safe to import from any tool):

    resolve(objects, adapter="hci0") -> Target
        objects: the GetManagedObjects() mapping {path: {interface: {property: value}}},
        or None when BlueZ could not be asked. Target.status is one of
        "ready" (exactly one paired Buds4 Pro, connected or not), "unpaired",
        "ambiguous" (more than one paired candidate) or "unavailable" (no BlueZ or no
        such adapter). Target.path and Target.address are set only when "ready".
        repr()/str() of a Target never include the address.
    matches(device_properties) -> bool   one Device1 property dict, paired or not.
    adapter_name(config_dict) -> str     the validated `adapter` config key, else "hci0".

Addresses never leave this process: they are not logged, published or put in errors.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
import tomllib

MODEL = "Galaxy Buds4 Pro"
MODEL_NUMBER = "SM-R640"
STATUSES = ("ready", "unpaired", "ambiguous", "unavailable")

DEVICE = "org.bluez.Device1"
ADAPTER = "org.bluez.Adapter1"
A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
SAMSUNG_SPP = "2e73a4ad-332d-41fc-90e2-16bef06523f2"  # The settings channel (buds4pro.SPP).
# LE Audio stream control and published capabilities. The Buds4 Pro lists both on its
# classic device; the Buds2 (SM-R177) has no LE Audio and lists neither.
LE_AUDIO = frozenset(("0000184e-0000-1000-8000-00805f9b34fb",
                      "00001850-0000-1000-8000-00805f9b34fb"))
SAMSUNG_VENDOR = 0x0075  # Bluetooth SIG company id, as in BlueZ's Modalias "bluetooth:v0075...".
# Samsung Device ID products used by several earbud models, so they identify none of them.
# 0xA013 is reported by both the Buds2 (SM-R177) and the Buds4 Pro (SM-R640), even with
# the same version, d0001. With one of these the name alone is not enough either: the
# services must fit too (see _buds4_services), which keeps out a renamed Buds2.
SHARED_PRODUCTS = frozenset((0xA013,))

ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
ADAPTER_NAME = re.compile(r"hci[0-9]{1,3}")
# "Galaxy Buds4 Pro", "Galaxy Buds4 Pro (A1B2)" or "(a1b2)", and the owner's name as
# Samsung writes it: "Dana's Galaxy Buds4 Pro" or, in Hebrew, "Galaxy Buds4 Pro של <name>".
# Anchored at both ends: "Galaxy Buds4 Pro Case", "... LE", "Galaxy Buds4",
# "Galaxy Buds2 Pro", "Fake Galaxy Buds4 Pro" are all refused.
_OWNER = r"[^\W_\d](?:[\w .\-]{0,30}[^\W_])?"
NAME = re.compile(rf"(?:{_OWNER}(?:'s|\u2019s) )?Galaxy Buds4 Pro"
                  rf"(?: \([0-9A-Fa-f]{{4}}\)| \u05e9\u05dc {_OWNER})?")
# Current firmware drops "Galaxy" once the owner's name is in: "Dana's Buds4 Pro". Only with
# an owner, and only together with Samsung's vendor id and the Buds4 Pro services.
SHORT_NAME = re.compile(rf"{_OWNER}(?:'s|\u2019s) Buds4 Pro|Buds4 Pro \u05e9\u05dc {_OWNER}")
MODALIAS = re.compile(r"bluetooth:v([0-9A-Fa-f]{4})p([0-9A-Fa-f]{4})d([0-9A-Fa-f]{4})")


@dataclass(frozen=True)
class Target:
    status: str
    path: str = field(default=None, repr=False)
    address: str = field(default=None, repr=False)
    device: dict = field(default=None, repr=False, compare=False)

    def __str__(self):
        return f"Target({self.status})"


def adapter_name(config):
    value = config.get("adapter") if isinstance(config, dict) else None
    return value if isinstance(value, str) and ADAPTER_NAME.fullmatch(value) else "hci0"


def _vendor_product(device):
    found = MODALIAS.fullmatch(str(device.get("Modalias", "")))
    return (int(found[1], 16), int(found[2], 16)) if found else None


def _uuids(device):
    return {str(u).lower() for u in device.get("UUIDs", ()) or ()}


def _classic_audio(device):
    """BR/EDR (public address) earbuds that offer audio, not a BLE-only look-alike.

    The address type is not enough: the Buds4 Pro's separate LE peer has the same name and
    a public address too, but no Class and no A2DP sink.
    """
    if str(device.get("AddressType", "public")) != "public":
        return False
    major = (int(device.get("Class", 0) or 0) >> 8) & 0x1f
    return A2DP_SINK in _uuids(device) or major == 0x04


def _buds4_services(device):
    """The classic services of a Buds4 Pro, as opposed to a Buds2 with the same product id."""
    return _uuids(device) >= LE_AUDIO | {A2DP_SINK, SAMSUNG_SPP}


def matches(device):
    """Is this one Device1 property set a Galaxy Buds4 Pro? Paired or not is not checked."""
    if not isinstance(device, dict) or not _classic_audio(device):
        return False
    ids = _vendor_product(device)
    if ids is not None and ids[0] != SAMSUNG_VENDOR:
        return False  # Another maker using the name.
    name = device.get("Name")  # Never Alias: the user can set that to anything.
    # " LE" is the Bluetooth LE identity of earbuds, never the classic audio device.
    if not isinstance(name, str) or name.endswith(" LE"):
        return False
    if NAME.fullmatch(name):
        return ids is None or ids[1] not in SHARED_PRODUCTS or _buds4_services(device)
    return bool(SHORT_NAME.fullmatch(name)) and ids is not None and _buds4_services(device)


def resolve(objects, adapter="hci0"):
    """The one paired Buds4 Pro under this adapter, from a GetManagedObjects() mapping."""
    adapter = adapter if ADAPTER_NAME.fullmatch(str(adapter)) else "hci0"
    base = "/org/bluez/" + adapter
    if not isinstance(objects, dict) or ADAPTER not in (objects.get(base) or {}):
        return Target("unavailable")
    paired = []
    for path, interfaces in objects.items():
        device = (interfaces or {}).get(DEVICE)
        path = str(path)
        if not device or not path.startswith(base + "/dev_") or "/" in path[len(base) + 1:]:
            continue
        device = dict(device)
        if str(device.get("Adapter", base)) != base or not matches(device):
            continue
        address = str(device.get("Address", "")).upper()
        if not ADDRESS.fullmatch(address) or path != base + "/dev_" + address.replace(":", "_"):
            continue  # Inconsistent object: never a target.
        if bool(device.get("Paired")):
            paired.append((path, address, device))
    if len(paired) > 1:
        return Target("ambiguous")
    if not paired:
        return Target("unpaired")
    path, address, device = paired[0]
    return Target("ready", path, address, device)


# Seuil's own config: only the top-level buds_mac is ever rewritten, and only for the target.

CONFIG = Path.home() / ".config/seuil/config.toml"
UNIT = "seuil.service"
MAX_CONFIG = 256 * 1024
# A line like `buds_mac = "AA:BB:..."  # comment` before any [table]. Anything fancier
# (multi-line strings, dotted keys, inline tables) is left for the user to edit.
MAC_LINE = re.compile(r"""^([ \t]*buds_mac[ \t]*=[ \t]*)("[^"\\\n]*"|'[^'\n]*')([ \t]*(?:#[^\n]*)?)$""")
TABLE = re.compile(r"^[ \t]*\[")
IDLE_ACTIVE = frozenset(("inactive", "failed"))
IDLE_FILE = frozenset(("disabled", "masked", "masked-runtime", ""))
IDLE_LOAD = frozenset(("loaded", "not-found", "masked"))


# Parsed config cache keyed by path; guarded by full metadata + 50 ms racy-mtime window.
_CONFIG_CACHE = {}
_CONFIG_LOCK = threading.Lock()
_RACY_NS = 50_000_000


def read_config(path=None):
    """(parsed dict or None, signature) for Seuil's config. Never raises."""
    path = Path(path or CONFIG)
    key = str(path)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG:
            with _CONFIG_LOCK:
                _CONFIG_CACHE.pop(key, None)
            return None, None
        sig = (info.st_ino, info.st_size, info.st_mtime_ns)
        cache_key = (sig, info.st_ctime_ns)
        stamp_ns = max(info.st_mtime_ns, info.st_ctime_ns)
        if time.time_ns() - stamp_ns > _RACY_NS:
            with _CONFIG_LOCK:
                hit = _CONFIG_CACHE.get(key)
            if hit is not None and hit[0] == cache_key:
                return dict(hit[1]), sig
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        with _CONFIG_LOCK:
            _CONFIG_CACHE.pop(key, None)
        return None, None
    if time.time_ns() - stamp_ns > _RACY_NS:
        with _CONFIG_LOCK:
            _CONFIG_CACHE[key] = (cache_key, data)
    return dict(data), sig


def is_bound(config, address):
    value = config.get("buds_mac") if isinstance(config, dict) else None
    return bool(address) and isinstance(value, str) and value.strip().upper() == address


def service_idle(run=None):
    """seuil.service is disabled and not running, read fresh. Unknown counts as busy."""
    try:
        raw = (run or _systemctl)("systemctl", "--user", "show", UNIT,
                                  "--property=LoadState,UnitFileState,ActiveState")
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    fields = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    return (fields.get("LoadState") in IDLE_LOAD and fields.get("ActiveState") in IDLE_ACTIVE
            and fields.get("UnitFileState", "") in IDLE_FILE)


def _systemctl(*args):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=12,
                          env={**os.environ, "LC_ALL": "C"}).stdout


def rewrite(text, address):
    """The same config text with only the top-level buds_mac value replaced, or None."""
    lines = text.split("\n")
    hits = []
    for index, line in enumerate(lines):
        if TABLE.match(line):
            break
        body = line[:-1] if line.endswith("\r") else line
        if re.match(r"[ \t]*buds_mac\b", body):
            found = MAC_LINE.match(body)
            if not found:
                return None
            hits.append((index, found, line.endswith("\r")))
    if len(hits) != 1:
        return None
    index, found, crlf = hits[0]
    lines[index] = found[1] + f'"{address}"' + found[3] + ("\r" if crlf else "")
    new = "\n".join(lines)
    try:
        before, after = tomllib.loads(text), tomllib.loads(new)
    except ValueError:
        return None
    before.pop("buds_mac", None)
    if after.pop("buds_mac", None) != address or before != after:
        return None
    return new


def _private_dir(directory):
    info = directory.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o022)


def _write_new(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)


def bind(address, path=None, idle=None):
    """Point Seuil's existing config at this target. Returns "bound", "unchanged" or "refused".

    Only an existing regular file owned by this user, in a private folder, with exactly one
    plain top-level buds_mac, while seuil.service is disabled and inactive. The previous
    file is kept as a private (0600) backup next to it; the new one is written atomically.
    Nothing is created when there is no config: that needs Seuil's own setup.
    """
    path = Path(path or CONFIG)
    if not isinstance(address, str) or not ADDRESS.fullmatch(address):
        return "refused"
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_size > MAX_CONFIG or not _private_dir(path.parent)):
            return "refused"
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        current = tomllib.loads(text)
    except (OSError, ValueError, UnicodeError):
        return "refused"
    if is_bound(current, address):
        return "unchanged"
    if not isinstance(current.get("buds_mac"), str):
        return "refused"
    new = rewrite(text, address)
    if new is None or not (idle or service_idle)():
        return "refused"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.before-buds4pro-{stamp}")
    temp = None
    try:
        if path.read_bytes() != raw or path.lstat().st_ino != info.st_ino:
            return "refused"  # Changed under us: try again on a later reading.
        _write_new(backup, raw)
        fd, temp = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=path.parent)
        os.close(fd)
        os.unlink(temp)
        _write_new(temp, new.encode("utf-8"))
        os.replace(temp, path)
        temp = None
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    except OSError:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass
        return "refused"
    return "bound"
