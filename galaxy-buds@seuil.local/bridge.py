#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local controller. GNOME Shell only sees settings, never the pairing data."""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from bluetooth_link import BudsLink, WATCH
from buds4pro import COMMANDS, EQ_NAMES, HOLD_OPTIONS, LEVELS, NOISE_NAMES
import buds_features as features
import buds_target
from phone_center import PhoneCenter
from quick_share import QuickShare
from smartthings import SmartHome

UNIT = "seuil.service"
AUTO_READY = "Samsung Auto Switch connected"
AUTO_WAIT = "Waiting for the Galaxy phone"
SYSTEMD = "org.freedesktop.systemd1"
CONFIG = buds_target.CONFIG
MODEL = buds_target.MODEL
POPUP_WAIT = 3
ALERT_RETRY = 60
HOLD_LIST = [[value, label] for value, label in HOLD_OPTIONS.items()]


def options(names):
    """Labels indexed by the numeric wire value; None where a value isn't offered."""
    return [name if isinstance(name, str) else None for name in names]


NOISE_LIST, EQ_LIST, AMBIENT_LIST = options(NOISE_NAMES), options(EQ_NAMES), options(LEVELS)


def run(*args):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=12,
                          env={**os.environ, "LC_ALL": "C"}).stdout.strip()


def background(task, done):
    """Run task in a thread; done(result) follows on the main loop, None after any failure.

    done always runs: callers hold a flag until then, so an exception that escaped here
    (odd audio data, for example) would stop every later refresh.
    """
    def worker():
        value = None
        try:
            value = task()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        except Exception as error:  # noqa: BLE001 - the type only, never details
            print(f"galaxy-buds: background task failed: {type(error).__name__}",
                  file=sys.stderr, flush=True)
        GLib.idle_add(done, value)
    threading.Thread(target=worker, daemon=True).start()


def audio_outputs(sinks, default, address):
    """(target sink, laptop speaker sink, which is default). No target: no Buds sink."""
    buds = speaker = None
    wanted = ["BLUEZ_OUTPUT", address.replace(":", "_")] if address else None
    for sink in sinks:
        name = sink.get("name", "")
        if wanted and name.upper().split(".")[:2] == wanted:
            buds = name
        elif sink.get("properties", {}).get("device.api") == "alsa":
            port = sink.get("active_port") or ""
            if port == "analog-output-speaker" or port.endswith("[Out] Speaker"):
                speaker = name
    selected = "buds" if buds and default == buds else "speaker" if speaker and default == speaker else "other"
    return buds, speaker, selected


_CODEC_LABELS = (
    ("aptx_adaptive", "aptX Adaptive"),
    ("aptx_hd", "aptX HD"),
    ("aptx_ll", "aptX LL"),
    ("sbc_xq", "SBC-XQ"),
    ("msbc", "mSBC · Call"),
    ("cvsd", "CVSD · Call"),
    ("ldac", "LDAC"),
    ("aptx", "aptX"),
    ("aac", "AAC"),
    ("sbc", "SBC"),
    ("lc3", "LC3"),
)
_CODEC_MAP = dict(_CODEC_LABELS)


_CODEC_PATTERNS = tuple(
    (re.compile(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])"), label)
    for token, label in _CODEC_LABELS
)


def audio_codec(sinks, buds_sink):
    """Short codec/profile label for the active Buds sink from pactl JSON, or ''."""
    if not buds_sink or not isinstance(sinks, list):
        return ""
    sink = next((s for s in sinks if isinstance(s, dict) and s.get("name") == buds_sink), None)
    if not sink:
        return ""
    props = sink.get("properties")
    if not isinstance(props, dict):
        return ""
    raw = str(props.get("api.bluez5.codec") or "").strip().lower().replace("-", "_")
    if raw in _CODEC_MAP:
        return _CODEC_MAP[raw]
    for key in ("device.profile.description", "device.profile.name", "media.name"):
        text = str(props.get(key) or "").strip().lower().replace("-", "_")
        for pattern, label in _CODEC_PATTERNS:
            if pattern.search(text):
                return label
    return ""


def _service_summary(fields, address, config):
    """Build auto-switch status and target binding dict from systemd unit properties."""
    active = fields.get("ActiveState") in ("active", "activating", "reloading")
    auto = active or fields.get("UnitFileState") == "enabled"
    status = fields.get("StatusText") if active else None
    phone = ("Connected" if status == AUTO_READY else "Bluetooth off" if status == "Bluetooth is off"
             else "Waiting for phone" if active else "Stopped" if auto else "Off")
    data, signature = buds_target.read_config(config or CONFIG)
    bound = buds_target.is_bound(data, address)
    # Until Seuil's config names this Buds4 Pro, its service and Retry are not offered:
    # it would otherwise work with the previous earbuds.
    idle = (fields.get("LoadState") in buds_target.IDLE_LOAD
            and fields.get("ActiveState") in buds_target.IDLE_ACTIVE
            and fields.get("UnitFileState", "") in buds_target.IDLE_FILE)
    binding = {"bound": bound, "config": signature, "idle": idle,
               "hasMac": isinstance((data or {}).get("buds_mac"), str)}
    return {"auto": auto, "phone": phone,
            "canRetry": bound and status in (AUTO_READY, AUTO_WAIT),
            "installed": bound and fields.get("LoadState") == "loaded"}, binding


def _read_systemd_subprocess():
    try:
        raw = run("systemctl", "--user", "show", UNIT,
                  "--property=LoadState,UnitFileState,ActiveState,StatusText")
        return dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    except (OSError, subprocess.SubprocessError):
        return {}


def _snapshot_audio(address, config=None, *, service=None):
    """Like snapshot(), plus the active Buds sink codec from the same pactl JSON read."""
    codec = ""
    try:
        sinks = json.loads(run("pactl", "-f", "json", "list", "sinks"))
        outputs = audio_outputs(sinks, run("pactl", "get-default-sink"), address)
        codec = audio_codec(sinks, outputs[0])
        audio_known = True
    except (OSError, ValueError, subprocess.SubprocessError):
        outputs = None, None, "other"
        audio_known = False
    fields = _read_systemd_subprocess() if service is None else service
    auto, binding = _service_summary(fields, address, config)
    return (outputs, auto, audio_known, binding), codec


def snapshot(address, config=None, *, service=None):
    """Audio outputs, the Seuil service, and whether Seuil's config names this target.

    `address` is the resolved target's (or None) and stays in this process. The config's
    own buds_mac is only compared with it, never used as a target.
    """
    data, _codec = _snapshot_audio(address, config, service=service)
    return data


class Controller:
    def __init__(self, publish, shell=False):
        self.publish = publish
        self.shell = shell
        # Only the adapter comes from Seuil's config. Its buds_mac is never a target: the
        # target is the one paired Galaxy Buds4 Pro BlueZ lists, and nothing else.
        config, _ = buds_target.read_config(CONFIG)
        self.auto = {}
        self.binding = {}
        self.bind_tried = None
        self.binding_now = False
        self.buds = self.speaker = self.last = self.sub = None
        self.selected = "other"
        self.codec = ""
        self.busy = self.message = ""
        self.timer = self.action_timer = self.notice_timer = 0
        self.refreshing = self.again = self.closed = False
        self._systemd_dirty = self._full_refresh = True
        self._service_fields = None
        self._systemd_bus_ok = True
        self.toggles = features.Toggles()
        self.removal = features.RemovalDetector()
        self.alerts = features.LowBattery(preset=self.toggles.preset)
        self.history = features.History()
        self.pause_timer = self.popup_timer = self.alert_id = 0
        self.popup = None
        self.popup_wanted = False
        self.was_connected = None  # None until the first audio reading: the baseline.
        # The target's audio output as last seen, for the one automatic switch to it when it
        # newly appears after startup. None: no reading yet (startup), never a switch.
        self.sink_seen = None
        # The pop-up is for the Buds connecting (the case opened), not for the audio output
        # coming back after a profile change or an Auto Switch handoff while still linked.
        self.link_dropped = False
        self.link_seen = False
        self.alerting = False
        self.alert_after = 0.0
        self.link = BudsLink(buds_target.adapter_name(config), self.emit, self.error)
        self.target_generation = self.link.generation
        self.phone_center = PhoneCenter(self.emit, self.error)
        self.quick_share = QuickShare(self.emit, self.error, self.phone_center)
        # SmartThings: nothing is signed in or listed until an explicit smartRefresh.
        self.smart_home = SmartHome(self.emit)
        self.session = dbus.SessionBus()
        self.matches = [
            self.session.add_signal_receiver(self._systemd_changed, "PropertiesChanged",
                                             dbus.PROPERTIES_IFACE, SYSTEMD,
                                             path="/org/freedesktop/systemd1/unit/seuil_2eservice"),
            self.session.add_signal_receiver(self._systemd_changed, "UnitFilesChanged",
                                             SYSTEMD + ".Manager", SYSTEMD),
        ]
        self.sub_watch = self.sub_retry = 0
        self.phone_center.start()
        self.quick_share.start()
        self._subscribe()
        self._refresh()
        self.periodic = GLib.timeout_add_seconds(45, self._periodic)

    def _subscribe(self):
        self.sub_retry = 0
        if self.closed:
            return False
        try:
            self.sub = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                        env={**os.environ, "LC_ALL": "C"})
            self.buf = b""
            self.sub_watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT,
                                                   self.sub.stdout.fileno(), WATCH, self._event)
        except OSError:
            self.sub_retry = GLib.timeout_add_seconds(8, self._subscribe)
        return False

    def _event(self, fd, condition, *_):
        try:
            chunk = os.read(fd, 8192)
        except OSError:
            chunk = b""
        if not chunk:
            self.sub_watch = 0
            self._end_subscription()
            self.sub = None
            self.schedule()
            self.sub_retry = GLib.timeout_add_seconds(3, self._subscribe)
            return False
        parts = (self.buf + chunk).split(b"\n")
        self.buf = parts.pop()[-128:]
        if any(b" on sink #" in line or b" on server #" in line for line in parts):
            self.schedule()
        return True

    def _systemd_changed(self, *_):
        self._systemd_dirty = True
        self._full_refresh = True
        self.schedule()

    def _query_systemd_dbus(self):
        """Read seuil.service properties over the existing session bus; None falls back to systemctl."""
        if not self._systemd_bus_ok:
            return None
        try:
            mgr = dbus.Interface(self.session.get_object(SYSTEMD, "/org/freedesktop/systemd1",
                                                         introspect=False),
                                 SYSTEMD + ".Manager")
            try:
                unit_path = mgr.GetUnit(UNIT, timeout=0.5)
                props = dbus.Interface(self.session.get_object(SYSTEMD, unit_path, introspect=False),
                                       dbus.PROPERTIES_IFACE)
                unit = props.GetAll(SYSTEMD + ".Unit", timeout=0.5)
                load = str(unit.get("LoadState", ""))
                fields = {
                    "LoadState": load,
                    "UnitFileState": str(unit.get("UnitFileState", "")),
                    "ActiveState": str(unit.get("ActiveState", "")),
                    "StatusText": "",
                }
                if load == "loaded":
                    svc = props.GetAll(SYSTEMD + ".Service", timeout=0.5)
                    fields["StatusText"] = str(svc.get("StatusText", ""))
                return fields
            except dbus.DBusException as error:
                if error.get_dbus_name() != SYSTEMD + ".NoSuchUnit":
                    raise
                try:
                    file_state = str(mgr.GetUnitFileState(UNIT, timeout=0.5))
                    if file_state == "bad":
                        raise dbus.DBusException("bad unit file")
                    load = "masked" if file_state in ("masked", "masked-runtime") else "loaded"
                except dbus.DBusException as file_err:
                    if file_err.get_dbus_name() not in (
                            SYSTEMD + ".NoSuchUnit",
                            "org.freedesktop.DBus.Error.FileNotFound"):
                        raise
                    file_state = ""
                    load = "not-found"
                return {"LoadState": load, "UnitFileState": file_state,
                        "ActiveState": "inactive", "StatusText": ""}
        except dbus.DBusException as error:
            # Only disable D-Bus permanently when systemd1 is unavailable; retry transient timeouts.
            if error.get_dbus_name() in (
                    "org.freedesktop.DBus.Error.ServiceUnknown",
                    "org.freedesktop.DBus.Error.NameHasNoOwner",
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    "org.freedesktop.DBus.Error.UnknownObject",
                    "org.freedesktop.DBus.Error.UnknownInterface",
                    "org.freedesktop.DBus.Error.AccessDenied"):
                self._systemd_bus_ok = False
            return None

    def _periodic(self):
        self._reap()
        self._systemd_dirty = True
        self._full_refresh = True
        self.schedule()
        return not self.closed

    def schedule(self, *_):
        if not self.timer and not self.closed:
            self.timer = GLib.timeout_add(120, self._refresh)

    def _refresh(self):
        self.timer = 0
        if self.closed:
            return False
        if self.refreshing:
            self.again = True
        else:
            self.refreshing = True
            full = self._full_refresh
            self._full_refresh = False
            service = self._service_fields
            need_systemd = self._systemd_dirty or service is None
            if need_systemd:
                # Cleared before reading, so a change that arrives meanwhile is read again.
                self._systemd_dirty = False
                service = self._query_systemd_dbus()
                if service is not None:
                    self._service_fields = service
            generation, address = self.link.generation, self.link.address

            def task():
                fields = _read_systemd_subprocess() if (need_systemd and service is None) else service
                data, codec = _snapshot_audio(address, service=fields)
                return data, fields, codec

            background(task, lambda result: self._snapshot_done(result, generation, full=full,
                                                                updated_systemd=need_systemd and service is None))
        return False

    def _snapshot_done(self, result, generation=None, full=True, updated_systemd=False):
        if result and len(result) == 3:
            data, fields, codec = result
        elif result and len(result) == 2:
            data, fields = result
            codec = ""
        else:
            data, fields, codec = None, None, ""
        if data is None:
            self._full_refresh = True
        if updated_systemd:
            if fields:
                self._service_fields = fields
            else:
                self._systemd_dirty = True  # systemctl said nothing: ask again next time
        return self._snapshot(data, generation, full=full, codec=codec)

    def _snapshot(self, data, generation=None, full=True, codec=None):
        self.refreshing = False
        if self.closed:
            return False
        if data:
            outputs, auto, audio_known, binding = data
            prev_outputs = (getattr(self, "buds", None), getattr(self, "speaker", None),
                            getattr(self, "selected", "other"))
            # Pure audio events (e.g. volume or mute changes) need no BlueZ D-Bus query
            # or re-emit when the resolved outputs, service and link state are unchanged.
            next_codec = getattr(self, "codec", "") if codec is None else codec
            if (not full and audio_known and outputs == prev_outputs
                    and next_codec == getattr(self, "codec", "")
                    and auto == getattr(self, "auto", None)
                    and binding == getattr(self, "binding", None)
                    and self.link.status == "ready"
                    and bool(outputs[0]) == bool(self.link.connected)
                    and self.link.connected == getattr(self, "link_seen", self.link.connected)
                    and not self.busy):
                if self.again:
                    self.again = False
                    self.schedule()
                return False
            self.auto, self.binding = auto, binding
            self.link.query()
            self._sync_target()
            if generation is not None and generation != self.link.generation:
                # Read for a target that is no longer the one: nothing in it applies.
                audio_known = False
                self.binding = {}
                self.auto = dict(self.auto, installed=False, canRetry=False)
                self.again = True
            if audio_known:
                # A failed pactl reading says nothing about the Buds output: keep the last
                # known outputs and the settings link as they are instead of closing it.
                self.buds, self.speaker, self.selected = outputs
                self.codec = next_codec if self.buds else ""
                # PipeWire may publish the sink before BlueZ reports Connected, or
                # retain it briefly after disconnect. Count only a usable output.
                if not self.link.connected:
                    self.buds = None
                    self.codec = ""
                    if self.selected == "buds":
                        self.selected = "other"
                self._connection(bool(self.buds))
                self.link.audio(bool(self.buds))
            if self.busy == "connect" and self.buds:
                self._finish()
                if self.selected != "buds":
                    self.action("output", "buds")
            elif self.busy == "disconnect" and not self.buds and not self.link.connected:
                self._finish()
            if audio_known:
                self._appeared(bool(self.buds))
            self._bind()
        self.emit()
        if self.again:
            self.again = False
            self.schedule()
        return False

    def _appeared(self, present):
        """Once, when the target's output newly appears while the laptop speakers play.

        WirePlumber may keep the speakers default for a newly paired device. This switches
        only on a real absent-to-present change after startup, for the linked target, from
        the built-in speakers, and never again while it stays: a later manual choice holds.
        Disappearing is left to WirePlumber's own fallback.
        """
        was, self.sink_seen = self.sink_seen, present
        if (was is False and present and self.selected == "speaker" and self.link.connected
                and self.link.status == "ready" and not self.busy and not self.link.pending):
            self.action("output", "buds")

    def _sync_target(self):
        """The target changed (paired, removed, BlueZ restart): forget the previous one."""
        if self.link.generation == self.target_generation:
            return
        self.target_generation = self.link.generation
        self.buds = None
        self.codec = ""
        if self.selected == "buds":
            self.selected = "other"
        if self.busy in ("connect", "disconnect"):
            self._finish()
        self._cancel_popup()
        self.link_dropped = True
        if self.was_connected:
            self.was_connected = False
        if self.sink_seen is not None:
            self.sink_seen = False
        if self.pause_timer:
            GLib.source_remove(self.pause_timer)
            self.pause_timer = 0
        self.removal = features.RemovalDetector()
        self.alerts = features.LowBattery(preset=self.toggles.preset)
        self.binding = {}
        if self.auto:
            self.auto = dict(self.auto, installed=False, canRetry=False)
        self._full_refresh = True
        self.schedule()

    def _bind(self):
        """Point Seuil's existing config at the new target, once per target and config file.

        Only for a uniquely resolved, paired Buds4 Pro, with seuil.service disabled and
        inactive (checked again right before writing). Never started or enabled here.
        """
        binding = self.binding
        if (self.link.status != "ready" or not self.link.address or not binding
                or binding.get("bound") or not binding.get("hasMac")
                or not binding.get("idle") or self.binding_now):
            return
        key = (self.link.generation, binding.get("config"))
        if key == self.bind_tried:
            return
        self.bind_tried = key
        self.binding_now = True
        address = self.link.address

        def done(result):
            self.binding_now = False
            if not self.closed:
                self._systemd_dirty = True
                self._full_refresh = True
                self.schedule()
            return False

        background(lambda: buds_target.bind(address, CONFIG), done)

    def emit(self):
        if self.closed or not self.auto:
            return
        self._sync_target()
        # A spontaneous status still feeds battery and history, but controls
        # need a socket opened by our own request. Offer Retry on a late socket.
        ready = (self.link.fd is not None and self.link.solicited
                 and self.link.settings.revision is not None)
        if self.link.connected != self.link_seen:
            # The target's link changed: read the audio outputs again soon.
            self.link_seen = self.link.connected
            self._full_refresh = True
            self.schedule()
        if not self.link.connected:
            self.link_dropped = True
        self._observe(ready)
        bound = bool(self.binding.get("bound")) and self.link.status == "ready"
        auto = dict(self.auto)
        if not bound:
            auto.update(installed=False, canRetry=False)
        settings = self.link.settings
        gestures = dict(settings.features)
        if "swipeVolume" not in COMMANDS:
            gestures["swipeVolume"] = None
        state = dict(auto, **settings.values, **gestures,
                     **self.toggles.values, lowAlertPreset=self.toggles.preset,
                     model=MODEL, targetStatus=self.link.status,
                     holdOptions=HOLD_LIST, noiseOptions=NOISE_LIST, eqOptions=EQ_LIST,
                     ambientOptions=AMBIENT_LIST, connected=bool(self.buds and self.link.connected),
                     paired=self.link.paired, powered=self.link.powered,
                     linked=self.link.connected, speaker=bool(self.speaker), output=self.selected,
                     codec=self.codec if (self.buds and self.link.connected) else "",
                     ready=ready, budsBattery=self._combined(),
                     busy=self.busy or (self.link.pending[0] if self.link.pending else ""),
                     error=self.message,
                     galaxy=self.phone_center.state,
                     quickShare=self.quick_share.state,
                     smartHome=self.smart_home.state)
        if state != self.last:
            self.last = state
            self.publish(state)

    def _combined(self):
        """BlueZ Battery1 level while linked to this laptop and no earbud level is known.

        Only a fallback: any real left/right reading from the settings channel wins, and it
        never stands in for per-earbud, case or charging values, controls or wear.
        """
        values = self.link.settings.values
        if not self.link.connected or values["left"] is not None or values["right"] is not None:
            return None
        return self.link.battery

    def _live(self):
        """Battery levels straight from the settings channel, with or without 0x61 yet."""
        values = self.link.settings.values
        return self.link.fd is not None and any(
            values[k] is not None for k in ("left", "right", "case"))

    # Features: connection popup, auto-pause, low battery alerts and history.

    def _connection(self, connected):
        if not self.link.connected:
            self.link_dropped = True
        if self.was_connected is not None and connected and not self.was_connected:
            self._cancel_popup()
            if self.toggles["showPopup"] and self.link_dropped:
                self.popup_wanted = True
                self.popup_timer = GLib.timeout_add_seconds(POPUP_WAIT, self._popup_due)
        elif not connected:
            self._cancel_popup()
        if connected:
            self.link_dropped = False
        self.was_connected = connected

    def _cancel_popup(self):
        if self.popup_timer:
            GLib.source_remove(self.popup_timer)
        self.popup_timer = 0
        self.popup_wanted = False

    def _popup_due(self):
        self.popup_timer = 0
        self._show_popup()
        return False

    def _show_popup(self):
        if not self.popup_wanted:
            return
        self._cancel_popup()
        self._reap()
        if self.closed or not self.buds or not self.toggles["showPopup"] or self.popup is not None:
            return
        data = features.popup_data(self.link.settings.values, self._combined())
        if self.shell:
            self.publish(dict(event="connected", **data))
        else:
            self.popup = features.launch_popup(data)

    def _reap(self):
        if self.popup is not None and self.popup.poll() is not None:
            self.popup = None

    def _end_popup(self):
        """The card closes itself after 4 s; never leave one behind when we stop."""
        popup, self.popup = self.popup, None
        if popup is None or popup.poll() is not None:
            return
        try:
            popup.terminate()
            popup.wait(timeout=1)
        except subprocess.TimeoutExpired:
            popup.kill()
            popup.wait()
        except OSError:
            pass

    def _observe(self, ready):
        values = self.link.settings.values
        wear = self.link.settings.features
        if ready and self.buds and self.toggles["pauseOnRemove"]:
            verdict = self.removal.update(self.link.session, wear["wearL"], wear["wearR"])
        else:
            verdict = self.removal.update(None, "unknown", "unknown")
        if verdict == "arm":
            delay = features.CASE_DELAY_MS if self.removal.into_case else features.PAUSE_DELAY_MS
            if self.pause_timer:
                GLib.source_remove(self.pause_timer)
            self.pause_timer = GLib.timeout_add(delay, self._pause_due)
        elif verdict == "cancel" and self.pause_timer:
            GLib.source_remove(self.pause_timer)
            self.pause_timer = 0
        detailed = bool(self.buds) and (ready or self._live()) and any(
            values[k] is not None for k in ("left", "right", "case"))
        combined = self._combined()
        if not detailed and combined is None:
            # Readings stopped: the last logged level is no longer current. Written once,
            # not again while the Buds stay without any reading.
            self.history.offline()
            return
        if detailed and self.popup_wanted and (values["left"] is not None
                                               or values["right"] is not None):
            self._show_popup()
        levels = values if detailed else {}
        self.history.observe(self.link.session, levels, combined=combined)
        if combined is not None:
            # Only the combined level: alerted as "Buds", never as an earbud or the case.
            levels = {k: v for k, v in levels.items() if k != "left" and k != "right"}
            levels["buds"] = combined
        if self.alerting or time.monotonic() < self.alert_after:
            # One notification in flight, or the notification service just failed.
            # Levels already alerted stay quiet; anything due is retried afterwards.
            return
        before = dict(self.alerts.alerted)
        due = self.alerts.observe(levels, self.toggles["lowAlerts"])
        if due:
            summary, body = features.alert_text(due)
            self.alerting = True
            try:
                features.notify(self.session, dbus, summary, body, self.alert_id,
                                lambda nid: self._alerted(nid, due, before))
            except dbus.DBusException:
                self._alerted(0, due, before)

    def _alerted(self, nid, due=(), before=None):
        self.alerting = False
        if nid:
            self.alert_id = nid
        elif due:
            # Not shown: forget it, and try again on a reading after ALERT_RETRY seconds.
            self.alerts.retract(due, before or {})
            self.alert_after = time.monotonic() + ALERT_RETRY

    def _pause_due(self):
        self.pause_timer = 0
        removed = self.removal.removed.copy()
        wear = self.link.settings.features
        if (self.closed or not self.toggles["pauseOnRemove"]
                or not self.removal.confirm(self.link.session, wear["wearL"], wear["wearR"])
                or not self.buds or self.selected != "buds" or self.link.fd is None):
            return False
        sink, session = self.buds, self.link.session

        def still_removed():
            return (not self.closed and self.toggles["pauseOnRemove"]
                    and self.buds == sink and self.selected == "buds"
                    and self.link.session == session and self.link.fd is not None
                    and any(wear["wear" + side] in features.GONE for side in removed))

        def pause(streaming):
            if streaming and still_removed():
                try:
                    features.pause_players(self.session, dbus, streaming, still_removed)
                except dbus.DBusException:
                    pass
            return False

        background(lambda: features.buds_streaming(run, sink), pause)
        return False

    def _clear_notice(self):
        self.notice_timer = 0
        self.message = ""
        self.emit()
        return False

    def error(self, message):
        if self.notice_timer:
            GLib.source_remove(self.notice_timer)
        self.message = message
        self.notice_timer = GLib.timeout_add_seconds(6, self._clear_notice)
        self.emit()

    def _finish(self):
        if self.action_timer:
            GLib.source_remove(self.action_timer)
        self.action_timer = 0
        self.busy = ""
        self._full_refresh = True
        self.schedule()

    def _timed_out(self):
        self.action_timer = 0
        self._finish()
        self.error("Buds unavailable. Open the case and try again.")
        return False

    def _audio_done(self, name, ok):
        if self.closed or self.busy != name:
            return
        if not ok:
            self._finish()
            self.error("Open the Buds case and try again." if name == "connect"
                       else "Couldn’t disconnect the Buds.")
        self.schedule()

    def _done(self, result):
        if self.closed:
            return False
        self._systemd_dirty = True
        self._full_refresh = True
        self._finish()
        if result is None:
            self.error("Couldn’t apply that change. Try again.")
        return False

    def action(self, name, value=None):
        if name == "refresh":
            if not self.closed:
                self._systemd_dirty = True
                self._full_refresh = True
                self.phone_center.refresh()
                self.smart_home.recheck()  # file metadata only: never signs in or lists
                self.schedule()
            return
        if name in features.TOGGLES:
            # Local only, so never blocked by a device command in flight.
            if not self.closed and self.toggles.set(name, value):
                if name == "showPopup" and not self.toggles[name]:
                    self._cancel_popup()
                if name == "pauseOnRemove" and not self.toggles[name] and self.pause_timer:
                    GLib.source_remove(self.pause_timer)
                    self.pause_timer = 0
                self.emit()
            elif not self.closed:
                self.error("Couldn’t save this Buds preference.")
            return
        if name == "lowAlertPreset":
            if not self.closed and self.toggles.set_preset(value):
                self.alerts.set_preset(value)
                self.emit()
            elif not self.closed:
                self.error("Couldn’t save this Buds preference.")
            return
        if name == "testPopup":
            if not self.closed and value is None:
                self._reap()
                data = (features.popup_data(self.link.settings.values, self._combined())
                        if (self.buds and self.link.connected)
                        else features.popup_data({}, None))
                if self.shell:
                    self.publish(dict(event="connected", **data))
                elif self.popup is None:
                    self.popup = features.launch_popup(data)
            return
        if self.closed:
            return
        if self.smart_home.handle_action(name, value):
            return
        if self.quick_share.handle_action(name, value) or self.phone_center.handle_action(name, value):
            return
        if self.busy or self.link.pending:
            return
        if name in COMMANDS:
            self.link.apply(name, value)
            return
        if name == "profile":
            self.link.refresh()
            self.schedule()
            return
        if name in ("connect", "disconnect"):
            if not self.link.powered or not self.link.paired or self.link.status != "ready":
                self.error("Check Bluetooth settings.")
                return
            if (name == "connect") == bool(self.buds):
                return
            self.busy = name
            self.action_timer = GLib.timeout_add_seconds(15, self._timed_out)
            self.link.request_audio(name == "connect", lambda ok: self._audio_done(name, ok))
            self.emit()
            return
        if name == "output" and value in ("speaker", "buds"):
            sink = self.speaker if value == "speaker" else self.buds
            if not sink:
                return
            args = ("pactl", "set-default-sink", sink)
        elif name == "auto" and type(value) is bool and self._bound() and self.auto.get("installed"):
            args = ("systemctl", "--user", "enable" if value else "disable", "--now", UNIT)
        elif name == "retry" and self._bound() and self.auto.get("canRetry"):
            args = ("systemctl", "--user", "kill", "--signal=USR1", "--kill-whom=main", UNIT)
        else:
            return
        self.busy = name
        self.emit()
        background(lambda: run(*args), self._done)

    def _bound(self):
        """Seuil's config names exactly this target, as last read for this target."""
        return (self.link.status == "ready" and bool(self.binding.get("bound"))
                and self.target_generation == self.link.generation)

    def _end_subscription(self):
        if self.sub is not None:
            self.sub.stdout.close()
            self.sub.terminate()
            try:
                self.sub.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.sub.kill()
                self.sub.wait()

    def stop(self):
        self.closed = True
        for match in self.matches:
            match.remove()
        for timer in (self.sub_watch, self.sub_retry, self.timer, self.action_timer,
                      self.notice_timer, self.periodic, self.pause_timer, self.popup_timer):
            if timer:
                GLib.source_remove(timer)
        self.link.stop()
        self.quick_share.stop()
        self.phone_center.stop()
        self.smart_home.stop()
        self._end_subscription()
        self._end_popup()
        self.history.offline()


def main():
    DBusGMainLoop(set_as_default=True)
    loop = GLib.MainLoop()
    controller = Controller(lambda state: print(json.dumps(state, separators=(",", ":")), flush=True),
                            shell="--shell" in sys.argv[1:])
    lines = bytearray()

    def receive(fd, condition, *_):
        data = os.read(fd, 2048)
        if not data:
            loop.quit()
            return False
        lines.extend(data)
        while b"\n" in lines:
            line, _, rest = lines.partition(b"\n")
            lines[:] = rest
            try:
                cmd = json.loads(line)
                if isinstance(cmd, dict) and isinstance(cmd.get("action"), str):
                    controller.action(cmd["action"], cmd.get("value"))
            except (UnicodeError, ValueError, TypeError):
                continue
        if len(lines) > 4096:
            lines.clear()
        return True

    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, sys.stdin.fileno(), WATCH, receive)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, loop.quit)
    try:
        loop.run()
    finally:
        controller.stop()


if __name__ == "__main__":
    main()
