# SPDX-License-Identifier: GPL-3.0-or-later
"""Local Galaxy Buds4 Pro extras: auto-pause, low battery alerts, battery history and the popup.

Nothing here talks to the earbuds. Files hold only toggles, alert levels and battery
percentages with timestamps: no Bluetooth addresses, device names or account data.
"""
import json
import os
from dataclasses import dataclass
from pathlib import Path
import stat
import subprocess
import tempfile
import time

TOGGLES = ("pauseOnRemove", "lowAlerts", "showPopup")
APP = "galaxy-buds-seuil"
MODEL_STATE_DIR = "buds4-pro"
POPUP = Path(__file__).resolve().with_name("buds_popup.py")
PYTHON = "/usr/bin/python3"

REMOVED = frozenset(("idle", "case", "closed"))
# Once a removal is armed, an earbud that then drops off the link (put in the case and
# the lid closed) is still removed. A "disconnected" reading never arms by itself.
GONE = REMOVED | {"disconnected"}
INTO_CASE = frozenset(("case", "closed"))
KNOWN = REMOVED | {"wearing", "disconnected"}
# Taking an earbud out to adjust it can briefly read idle. Dropping it into the case is
# deliberate, and the audio output may vanish when the lid closes, so act sooner.
PAUSE_DELAY_MS = 1500
CASE_DELAY_MS = 400

# Alert once per level per discharge. Charging, or a reading at least REARM points
# above the last alert (charged while away from this laptop), starts a new cycle.
# "buds" is BlueZ's single combined level, used only while no earbud level is known.
# It shares its cycle with both earbuds, so a switch between the two sources never
# repeats an alert for the same level.
ALERT_PRESETS = {
    "standard": {"left": (20, 10), "right": (20, 10), "case": (10,), "buds": (20, 10)},
    "early": {"left": (30, 15), "right": (30, 15), "case": (15,), "buds": (30, 15)},
    "low": {"left": (15,), "right": (15,), "case": (10,), "buds": (15,)},
}
DEFAULT_ALERT_PRESET = "standard"
ALERT_LEVELS = ALERT_PRESETS[DEFAULT_ALERT_PRESET]
CHARGING_BIT = {"left": 0x10, "right": 0x04, "case": 0x01, "buds": 0}
PART_NAMES = {"left": "Left earbud", "right": "Right earbud", "case": "Case", "buds": "Buds"}
EARBUDS = ("left", "right", "buds")
REARM = 10

HISTORY_LIMIT = 2000
HISTORY_DAYS = 31
HISTORY_INTERVAL = 300
HISTORY_HEARTBEAT = 3600

PLAYER_PREFIX = "org.mpris.MediaPlayer2."
PLAYER_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
PROPERTIES = "org.freedesktop.DBus.Properties"
NOTIFY_NAME = "org.freedesktop.Notifications"
NOTIFY_PATH = "/org/freedesktop/Notifications"


def _xdg(variable, fallback):
    value = os.environ.get(variable, "")
    base = Path(value) if value and os.path.isabs(value) else Path.home() / fallback
    return base / APP


def config_dir():
    return _xdg("XDG_CONFIG_HOME", ".config")


def state_dir():
    return _xdg("XDG_STATE_HOME", ".local/state") / MODEL_STATE_DIR


def alerts_path():
    return state_dir() / "alerts.json"


def history_path():
    return state_dir() / "history.json"


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _save(path, data):
    """Atomic private write. Returns False instead of raising."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, separators=(",", ":"))
            os.chmod(temp, 0o600)
            os.replace(temp, path)
        except BaseException:
            os.unlink(temp)
            raise
        return True
    except (OSError, ValueError, TypeError):
        return False


class Toggles:
    """pauseOnRemove, lowAlerts and showPopup, all on by default."""

    def __init__(self, path=None):
        self.path = path or config_dir() / "features.json"
        self.values = dict.fromkeys(TOGGLES, True)
        self.preset = DEFAULT_ALERT_PRESET
        data = _load(self.path)
        if isinstance(data, dict):
            self.values.update({k: v for k, v in data.items() if k in TOGGLES and type(v) is bool})
            preset = data.get("lowAlertPreset")
            if isinstance(preset, str) and preset in ALERT_PRESETS:
                self.preset = preset

    def __getitem__(self, name):
        return self.values[name]

    def set(self, name, value=None):
        """True sets, False clears, None flips. Returns False for anything else."""
        if name not in TOGGLES or (value is not None and type(value) is not bool):
            return False
        updated = self.values | {name: not self.values[name] if value is None else value}
        if not _save(self.path, updated | {"lowAlertPreset": self.preset}):
            return False
        self.values = updated
        return True

    def set_preset(self, preset):
        """Set low-battery alert threshold preset ('standard', 'early', 'low')."""
        if not isinstance(preset, str) or preset not in ALERT_PRESETS:
            return False
        if not _save(self.path, self.values | {"lowAlertPreset": preset}):
            return False
        self.preset = preset
        return True


class RemovalDetector:
    """Wear transitions within one settings session.

    update() returns "arm" when an earbud goes from wearing to idle/case/closed,
    "cancel" when no removal is outstanding, else None. The first reading of a
    session, unknown readings and earbuds dropping off the link never arm.
    After "arm", into_case says whether an earbud went straight into the case.
    """

    def __init__(self):
        self.session = None
        self.prev = None
        self.removed = set()
        self.into_case = False

    def update(self, session, left, right):
        wear = {"L": left, "R": right}
        if session != self.session or not all(v in KNOWN for v in wear.values()):
            self.session = session
            self.prev = wear if all(v in KNOWN for v in wear.values()) else None
            self.removed.clear()
            return "cancel"
        if self.prev is None:
            self.prev = wear
            return "cancel"
        newly = {s for s in wear if self.prev[s] == "wearing" and wear[s] in REMOVED}
        self.removed = {s for s in self.removed if wear[s] in GONE} | newly
        self.prev = wear
        if newly:
            self.into_case = any(wear[s] in INTO_CASE for s in newly)
            return "arm"
        return None if self.removed else "cancel"

    def confirm(self, session, left, right):
        """After the debounce: is the removal still real? Consumes it."""
        wear = {"L": left, "R": right}
        ok = session == self.session and any(wear[s] in GONE for s in self.removed)
        self.removed.clear()
        return ok


class LowBattery:
    def __init__(self, path=None, preset=DEFAULT_ALERT_PRESET):
        self.path = path or alerts_path()
        self.preset = preset if preset in ALERT_PRESETS else DEFAULT_ALERT_PRESET
        self.levels = ALERT_PRESETS[self.preset]
        self.alerted = dict.fromkeys(self.levels)
        data = _load(self.path)
        if isinstance(data, dict):
            for part, levels in self.levels.items():
                if data.get(part) in levels:
                    self.alerted[part] = data[part]

    def set_preset(self, preset):
        if preset not in ALERT_PRESETS:
            return False
        self.preset = preset
        self.levels = ALERT_PRESETS[preset]
        changed = False
        for part, levels in self.levels.items():
            if self.alerted[part] is not None and self.alerted[part] not in levels:
                self.alerted[part] = None
                changed = True
        if changed:
            _save(self.path, self.alerted)
        return True

    def _last(self, part):
        """The level already alerted for this part, counting the other earbud source."""
        if part not in EARBUDS:
            return self.alerted[part]
        shared = [self.alerted[p] for p in (part, "buds") if self.alerted[p] is not None]
        if part == "buds":
            shared = [self.alerted[p] for p in EARBUDS if self.alerted[p] is not None]
        return min(shared, default=None)

    def observe(self, values, enabled=True):
        """Return [(part, percent)] that need an alert now.

        values holds either earbud levels (left/right/case) or only "buds": never both.
        """
        due = []
        before = dict(self.alerted)
        raw_charging = values.get("charging")
        charging = raw_charging if type(raw_charging) is int and raw_charging >= 0 else 0
        # Transfer a shared alert to both ears before checking either one. A high
        # reading on one side must only re-arm that side, regardless of order.
        if self.alerted["buds"] is not None and any(
                type(values.get(side)) is int and 0 <= values[side] <= 100
                for side in ("left", "right")):
            for side in ("left", "right"):
                self.alerted[side] = self._last(side)
            self.alerted["buds"] = None
        for part, levels in self.levels.items():
            level = values.get(part)
            if type(level) is not int or isinstance(level, bool) or not 0 <= level <= 100:
                continue
            last = self._last(part)
            if (charging & CHARGING_BIT[part]
                    or (last is not None and level >= last + REARM)):
                self.alerted[part] = None
                if part in EARBUDS:
                    # Charged: a new cycle for the other source too.
                    self.alerted["buds"] = None
                    if part == "buds":
                        self.alerted["left"] = self.alerted["right"] = None
                continue
            if not enabled:
                continue
            crossed = [limit for limit in levels if level <= limit]
            if crossed and (last is None or min(crossed) < last):
                self.alerted[part] = min(crossed)
                due.append((part, level))
        if self.alerted != before:
            _save(self.path, self.alerted)
        return due

    def retract(self, due, levels):
        """The alert for due was not delivered: forget it so a later reading retries.

        levels is self.alerted as it was before observe() returned due.
        """
        changed = False
        for part, _ in due:
            if part in ("left", "right"):
                # If observe() split a shared "buds" alert onto both ears, keep it on this ear.
                prior = [levels.get(p) for p in (part, "buds")
                         if levels.get(p) in self.levels[part]]
                target = min(prior, default=None)
            else:
                target = levels.get(part)
            if self.alerted[part] != target:
                self.alerted[part] = target
                changed = True
        if changed:
            _save(self.path, self.alerted)


def alert_text(due):
    body = " · ".join(f"{PART_NAMES[part]} {level}%" for part, level in due)
    return "Galaxy Buds4 Pro battery low", body


def _source(entry):
    """Where a row's levels came from: "combined" (Battery1), "detailed" or "none"."""
    if entry.get("budsBattery") is not None:
        return "combined"
    return "detailed" if any(entry[k] is not None for k in ("left", "right", "case")) else "none"


def export_text(path, text):
    """Atomically write exported text (0600) without following symlinks or hardlinks."""
    if not path or not isinstance(text, str):
        return False
    target = Path(path)
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    except OSError:
        return False
    if info is not None and (not stat.S_ISREG(info.st_mode)
                             or info.st_uid != os.getuid() or info.st_nlink != 1):
        return False
    try:
        fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-export-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(temp, 0o600)
            os.replace(temp, target)
        except BaseException:
            os.unlink(temp)
            raise
        return True
    except (OSError, ValueError, TypeError):
        return False


def clear_history(path=None):
    """Atomically replace the battery history log with an empty list."""
    return _save(Path(path) if path is not None else history_path(), [])


def _file_stamp(path):
    try:
        st = os.lstat(path)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


class History:
    """Bounded battery log: time (unix s), left/right/case (% or None), charging (raw mask).

    budsBattery (BlueZ's single combined %) is added only to rows with no left or right
    level. It is never written as a side and never carries charging. Normal rows and
    end-of-readings rows do not have the key.
    """

    def __init__(self, path=None):
        self.path = path or history_path()
        self.entries = read_history(self.path)
        self._stamp = _file_stamp(self.path)
        self.session = None

    def _sync_external_clear(self):
        stamp = _file_stamp(self.path)
        if stamp != self._stamp:
            self.entries = read_history(self.path)
            self._stamp = stamp
            self.session = None

    def observe(self, session, values, now=None, combined=None):
        self._sync_external_clear()
        now = int(time.time() if now is None else now)
        entry = {"time": now, **{k: values.get(k) for k in ("left", "right", "case")},
                 "charging": values.get("charging") or 0}
        if (_percent(combined) is not None and entry["left"] is None
                and entry["right"] is None):
            entry["budsBattery"] = combined
        if _source(entry) == "none":
            return False
        last = self.entries[-1] if self.entries else None
        new_session = session != self.session
        self.session = session
        if last is not None and _source(last) == _source(entry):
            # A switch between sources (or from no readings) is always logged at once.
            same = all(last.get(k) == entry.get(k)
                       for k in ("left", "right", "case", "charging", "budsBattery"))
            age = now - last["time"]
            if age < 0:
                pass  # Clock went back: record so the log stays truthful going forward.
            elif same and age < HISTORY_HEARTBEAT:
                return False
            elif (not same and not new_session and last["charging"] == entry["charging"]
                  and age < HISTORY_INTERVAL):
                return False
        self._append(entry, now)
        return True

    def offline(self, now=None):
        """Mark the end of live readings, so the window never shows an old level as current.

        Writes one row with no levels, only after a row that had levels.
        """
        self._sync_external_clear()
        last = self.entries[-1] if self.entries else None
        self.session = None
        if last is None or _source(last) == "none":
            return False
        now = int(time.time() if now is None else now)
        self._append({"time": max(now, last["time"]), "left": None, "right": None,
                      "case": None, "charging": 0}, now)
        return True

    def _append(self, entry, now):
        self.entries.append(entry)
        cutoff = now - HISTORY_DAYS * 86400
        self.entries = [e for e in self.entries if e["time"] >= cutoff][-HISTORY_LIMIT:]
        if _save(self.path, self.entries):
            self._stamp = _file_stamp(self.path)


def _percent(value):
    return value if type(value) is int and 0 <= value <= 100 else None


def read_history(path=None):
    """List of {time, left, right, case, charging[, budsBattery]}, oldest first. Never raises.

    budsBattery is kept only when it is a valid percentage on a row with no left or
    right level; otherwise the key is left out.
    """
    data = _load(path or history_path())
    entries = []
    for item in data if isinstance(data, list) else ():
        if not isinstance(item, dict) or type(item.get("time")) is not int:
            continue
        charging = item.get("charging")
        entry = {"time": item["time"], "left": _percent(item.get("left")),
                 "right": _percent(item.get("right")), "case": _percent(item.get("case")),
                 "charging": charging if type(charging) is int and charging >= 0 else 0}
        combined = _percent(item.get("budsBattery"))
        if combined is not None and entry["left"] is None and entry["right"] is None:
            entry["budsBattery"] = combined
        entries.append(entry)
    entries.sort(key=lambda e: e["time"])
    return entries[-HISTORY_LIMIT:]


@dataclass(frozen=True)
class Playback:
    buds: frozenset
    other: frozenset
    mixed: bool


def _owners(stream):
    """Include the parent of a browser's separate audio process. Never read argv."""
    props = stream.get("properties") or {}
    pid = str(props.get("pipewire.sec.pid") or props.get("application.process.id") or "")
    result = set()
    for _ in range(4):
        if not pid.isdecimal() or int(pid) < 2 or int(pid) in result:
            break
        result.add(int(pid))
        try:
            pid = (Path("/proc") / pid / "stat").read_text().rsplit(")", 1)[-1].split()[1]
        except (OSError, IndexError, UnicodeError):
            break
    return result


def buds_streaming(run, sink):
    """Look up active media on the Buds and any concurrent output routes."""
    def items(*argv):
        data = json.loads(run(*argv))
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    index = next((s.get("index") for s in items("pactl", "-f", "json", "list", "sinks")
                  if s.get("name") == sink), None)
    if type(index) is not int:
        return None
    buds, other = set(), set()
    playing = mixed = False
    for stream in items("pactl", "-f", "json", "list", "sink-inputs"):
        if stream.get("corked") is not False or stream.get("mute"):
            continue
        if (stream.get("properties") or {}).get("media.role") in ("event", "notification", "phone"):
            continue
        if stream.get("sink") == index:
            playing = True
            buds.update(_owners(stream))
        else:
            mixed = True
            other.update(_owners(stream))
    return Playback(frozenset(buds), frozenset(other), mixed) if playing else None


def _ignore(*_):
    pass


def pause_players(bus, dbus_module, playback, still_removed):
    """Skip phone proxies. When routing is ambiguous, require a matching process."""
    daemon = bus.get_object(dbus_module.BUS_DAEMON_NAME, dbus_module.BUS_DAEMON_PATH,
                            introspect=False)

    def paused(name):
        def check(status):
            if str(status) == "Playing" and still_removed():
                bus.get_object(name, PLAYER_PATH, introspect=False).Pause(
                    dbus_interface=PLAYER_IFACE, reply_handler=_ignore, error_handler=_ignore,
                    timeout=3)
        return check

    def inspect(name):
        def check_owner(pid):
            if pid in playback.buds and pid not in playback.other and still_removed():
                bus.get_object(name, PLAYER_PATH, introspect=False).Get(
                    PLAYER_IFACE, "PlaybackStatus", dbus_interface=PROPERTIES,
                    reply_handler=paused(name), error_handler=_ignore, timeout=3)
        return check_owner

    def names(found):
        excluded = ("zorinconnect", "gsconnect", "kdeconnect", "playerctld")
        local = [str(name) for name in found if str(name).startswith(PLAYER_PREFIX)
                 and not str(name)[len(PLAYER_PREFIX):].lower().startswith(excluded)]
        if not still_removed():
            return
        for name in local:
            if len(local) == 1 and not playback.mixed:
                # Some sandboxed players expose a separate D-Bus proxy PID.
                bus.get_object(name, PLAYER_PATH, introspect=False).Get(
                    PLAYER_IFACE, "PlaybackStatus", dbus_interface=PROPERTIES,
                    reply_handler=paused(name), error_handler=_ignore, timeout=3)
            else:
                daemon.GetConnectionUnixProcessID(name, dbus_interface=dbus_module.BUS_DAEMON_IFACE,
                    reply_handler=inspect(name), error_handler=_ignore, timeout=3)

    daemon.ListNames(dbus_interface=dbus_module.BUS_DAEMON_IFACE, reply_handler=names,
                     error_handler=_ignore, timeout=3)


def notify(bus, dbus_module, summary, body, replaces, done):
    """freedesktop Notify, async. done(id) gets the new id, or 0 on failure."""
    hints = dbus_module.Dictionary({"urgency": dbus_module.Byte(1),
                                    "category": dbus_module.String("device")}, signature="sv")
    bus.get_object(NOTIFY_NAME, NOTIFY_PATH, introspect=False).Notify(
        "Galaxy Buds", dbus_module.UInt32(replaces), "audio-headphones", summary, body,
        dbus_module.Array([], signature="s"), hints, -1, dbus_interface=NOTIFY_NAME,
        reply_handler=lambda nid: done(int(nid)), error_handler=lambda _: done(0), timeout=5)


def popup_data(values, combined=None):
    """The detailed levels; budsBattery only as the fallback when no earbud level is known.

    combined is BlueZ's single Battery1 percentage: never split into left, right or case.
    """
    data = {k: values.get(k) for k in ("left", "right", "case")} | {
        "charging": values.get("charging") or 0}
    if (type(combined) is int and 0 <= combined <= 100
            and data["left"] is None and data["right"] is None):
        data["budsBattery"] = combined
    return data


def launch_popup(data, path=POPUP, environ=None, popen=subprocess.Popen):
    """Start the popup detached from our pipes. Returns the process or None."""
    environ = os.environ if environ is None else environ
    if not (environ.get("WAYLAND_DISPLAY") or environ.get("DISPLAY")) or not Path(path).is_file():
        return None
    try:
        return popen([PYTHON, "-B", str(path), json.dumps(data, separators=(",", ":"))],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
                     cwd=str(Path(path).parent))
    except OSError:
        return None
