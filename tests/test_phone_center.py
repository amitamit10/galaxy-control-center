# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated unit and private D-Bus tests for phone_center.py and ZorinConnectClient guards."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from gi.repository import Gio, GLib

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS_DIR))

import phone_center as pc  # noqa: E402
import phone_service as ps  # noqa: E402
from test_phone_app import MockZorinConnectServer, pump_until  # noqa: E402
from test_phone_service import make_device  # noqa: E402

EXPECTED_GALAXY_KEYS = {
    "status",
    "battery",
    "charging",
    "network",
    "signal",
    "clipboardSend",
    "clipboardReceive",
    "clipboardPush",
    "share",
    "packet",
    "messages",
    "gallery",
    "galleryMounted",
    "canUnmount",
    "keyboard",
    "galleryBusy",
    "callPause",
    "ringVolume",
    "talkPause",
    "talkVolume",
    "talkMic",
    "ring",
    "reconnecting",
    "batteryTime",
    "batteryFull",
    "batteryLow",
    "laptopAlerts",
    "link",
    "sent",
    "media",
}


class _StubClient:
    """In-memory stub implementing the ZorinConnectClient surface used by PhoneCenter."""

    def __init__(self, settings_map=None, service_active=True, objects_error=False):
        self._devices = []
        self._service_active = service_active
        self._objects_error = objects_error
        self._settings_map = dict(settings_map or {})
        self._on_update = lambda: None
        self.started = False
        self.stopped = False
        self.refreshed = 0
        self.activated = []
        self.activate_result = (True, "")

    @property
    def service_active(self):
        return self._service_active

    @property
    def objects_error(self):
        return self._objects_error

    @property
    def selection(self):
        return ps.select_s26_ultra(self._devices, service_active=self._service_active)

    def get_settings(self, device_id=None):
        did = device_id or (self.selection.device.device_id if self.selection.device else None)
        return self._settings_map.get(did)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def refresh_objects(self):
        self.refreshed += 1

    def activate_app_action(self, action_name, parameter=None, callback=None):
        self.activate_device_action(f"app.{action_name}", parameter, callback)

    def start_service(self, callback=None):
        self.activate_device_action("start", None, callback)

    def activate_device_action(self, action_name, parameter=None, callback=None):
        self.activated.append((action_name, parameter))
        if callback:
            ok, msg = self.activate_result
            callback(ok, msg)


class _SpySettings(ps.DeviceSettings):
    """DeviceSettings subclass that counts writes and can simulate partial write failures."""

    def __init__(self, device_id, backend, *, fail_send=False, fail_recv=False):
        super().__init__(device_id, backend=backend)
        self.writes = []
        self.fail_send = fail_send
        self.fail_recv = fail_recv

    def set_clipboard_send(self, enabled):
        self.writes.append(("send-content", bool(enabled)))
        if self.fail_send:
            return False
        return super().set_clipboard_send(enabled)

    def set_clipboard_receive(self, enabled):
        self.writes.append(("receive-content", bool(enabled)))
        if self.fail_recv:
            return False
        return super().set_clipboard_receive(enabled)

    def set_telephony_key(self, key, value):
        self.writes.append((key, value))
        return super().set_telephony_key(key, value)


class _EmptyVolumeMonitor:
    """Isolated Gio.VolumeMonitor stub so unit tests never inspect host mounts."""

    def __init__(self):
        self._callbacks = {}
        self._next_id = 1

    def get_mounts(self):
        return []

    def connect(self, signal_name, callback):
        sid = self._next_id
        self._next_id += 1
        self._callbacks[sid] = (signal_name, callback)
        return sid

    def disconnect(self, sid):
        self._callbacks.pop(sid, None)

    def emit_change(self):
        for _sid, (_sig, cb) in list(self._callbacks.items()):
            cb()


class PhoneCenterUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pc-unit-")
        self.runtime_dir = Path(self._tmp.name) / "run"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.vm = _EmptyVolumeMonitor()

    def tearDown(self):
        self._tmp.cleanup()

    def _make_center(self, client, **kwargs):
        updates = []
        errors = []
        center = pc.PhoneCenter(
            lambda: updates.append(center.state),
            lambda msg: errors.append(msg),
            client=client,
            runtime_dir=kwargs.pop("runtime_dir", self.runtime_dir),
            volume_monitor=kwargs.pop("volume_monitor", self.vm),
            packet_installed=kwargs.pop("packet_installed", True),
            **kwargs,
        )
        return center, updates, errors

    def test_schema_keys_statuses_and_decoy_isolation(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_main_00000000000000000000000"
        decoy_id = "pixel8_decoy_0000000000000000000"
        s26_settings = _SpySettings(s26_id, mem)
        decoy_settings = _SpySettings(decoy_id, mem)
        decoy_settings.set_clipboard_send(True)
        decoy_settings.set_clipboard_receive(True)

        decoy = make_device(
            decoy_id,
            "Pixel 8",
            paired=True,
            connected=True,
            actions={
                "battery": ps.ActionState(True, "(bsii)", (True, "bat", 19, 100)),
                "connectivityReport": ps.ActionState(True, "(ssis)", ("5G", "net", 4, "sig")),
                "sms": ps.ActionState(True, "", None),
            },
        )
        client = _StubClient({s26_id: s26_settings, decoy_id: decoy_settings})
        client._devices = [decoy]
        center, updates, errors = self._make_center(client)
        center.start()

        # Only decoy present -> unpaired, no decoy telemetry, no writes
        st = center.state
        self.assertEqual(set(st.keys()), EXPECTED_GALAXY_KEYS)
        self.assertEqual(st["status"], "unpaired")
        self.assertIsNone(st["battery"])
        self.assertFalse(st["charging"])
        self.assertEqual(st["network"], "")
        self.assertIsNone(st["signal"])
        self.assertIsNone(st["clipboardSend"])
        self.assertIsNone(st["clipboardReceive"])
        self.assertIsNone(st["callPause"])
        self.assertIsNone(st["ringVolume"])
        self.assertFalse(st["messages"])
        self.assertFalse(st["gallery"])
        self.assertFalse(st["keyboard"])
        self.assertFalse(st["ring"])
        self.assertTrue(st["packet"])
        self.assertEqual(s26_settings.writes, [])
        self.assertEqual(errors, [])

        # Two paired S26 Ultras -> ambiguous
        s26_a = make_device(s26_id, "Galaxy S26 Ultra", paired=True, connected=True)
        s26_b = make_device("s26_other_0000000000000000000000", "Work S26 Ultra", paired=True, connected=True)
        client._devices = [decoy, s26_a, s26_b]
        client._on_update()
        self.assertEqual(center.state["status"], "ambiguous")
        self.assertIsNone(center.state["battery"])

        # Service error -> unavailable
        client._devices = [s26_a]
        client._objects_error = True
        client._on_update()
        self.assertEqual(center.state["status"], "unavailable")

        # Single paired S26 Ultra offline -> offline, settings readable, no stale telemetry
        client._objects_error = False
        s26_off = make_device(
            s26_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=False,
            actions={"battery": ps.ActionState(True, "(bsii)", (True, "bat", 91, 600))},
        )
        client._devices = [decoy, s26_off]
        client._on_update()
        st_off = center.state
        self.assertEqual(st_off["status"], "offline")
        self.assertIsNone(st_off["battery"])
        self.assertFalse(st_off["charging"])
        self.assertEqual(st_off["network"], "")
        self.assertIsNone(st_off["signal"])
        self.assertIs(st_off["clipboardSend"], False)
        self.assertIs(st_off["clipboardReceive"], True)
        self.assertIs(st_off["callPause"], False)
        self.assertEqual(st_off["ringVolume"], "lower")
        self.assertFalse(st_off["messages"])
        self.assertFalse(st_off["gallery"])
        self.assertFalse(st_off["keyboard"])
        self.assertFalse(st_off["ring"])

        # Service down -> unavailable
        client._service_active = False
        client._on_update()
        self.assertEqual(center.state["status"], "unavailable")
        self.assertIsNone(center.state["clipboardSend"])
        center.stop()

    def test_independent_telemetry_validation_and_disabled_plugins(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_tel_000000000000000000000000"
        s = _SpySettings(s26_id, mem)
        s.device.set_strv("supported-plugins", ["battery", "connectivity_report", "clipboard", "telephony", "sms", "sftp", "mousepad"])
        dev = make_device(
            s26_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={
                "battery": ps.ActionState(True, "(bsii)", (False, "bat", 67, 1200)),
                "connectivityReport": ps.ActionState(True, "(ssis)", ("LTE", "net", 3, "sig")),
                "sms": ps.ActionState(True, "", None),
                "mount": ps.ActionState(True, "", None),
                "keyboard": ps.ActionState(True, "", None),
            },
        )
        client = _StubClient({s26_id: s})
        client._devices = [dev]
        center, _, _ = self._make_center(client)
        center.start()

        st = center.state
        self.assertEqual(st["status"], "ready")
        self.assertEqual(st["battery"], 67)
        self.assertFalse(st["charging"])
        self.assertEqual(st["network"], "LTE")
        self.assertEqual(st["signal"], 3)
        self.assertTrue(st["messages"])
        self.assertTrue(st["gallery"])
        self.assertTrue(st["keyboard"])

        # Disabled battery action or invalid fallback -1 does NOT break connectivityReport
        dev.actions["battery"] = ps.ActionState(False, "(bsii)", (True, "bat", 80, 100))
        client._on_update()
        self.assertIsNone(center.state["battery"])
        self.assertFalse(center.state["charging"])
        self.assertEqual(center.state["network"], "LTE")
        self.assertEqual(center.state["signal"], 3)

        dev.actions["battery"] = ps.ActionState(True, "(bsii)", (True, "bat", -1, 0))
        client._on_update()
        self.assertIsNone(center.state["battery"])
        self.assertFalse(center.state["charging"])

        # Out-of-range / bool battery rejected
        for bad_level in (101, -5, True, "50"):
            dev.actions["battery"] = ps.ActionState(True, "(bsii)", (True, "bat", bad_level, 0))
            client._on_update()
            self.assertIsNone(center.state["battery"])
            self.assertFalse(center.state["charging"])

        # Restore valid battery, test bad/disabled connectivityReport independently
        dev.actions["battery"] = ps.ActionState(True, "(bsii)", (True, "bat", 100, 0))
        # Untrusted/non-canonical network strings rejected
        for bad_conn in (
            ps.ActionState(False, "(ssis)", ("5G", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("LTE", "n", -1, "s")),
            ps.ActionState(True, "(ssis)", ("LTE", "n", 5, "s")),
            ps.ActionState(True, "(ssis)", ("LTE", "n", True, "s")),
            ps.ActionState(True, "(ssis)", ("FOO", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("MYWIFI", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("<script>5G</script>", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("192.168.1.50", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("My Carrier Name", "n", 4, "s")),
            ps.ActionState(True, "(ssis)", ("A" * 20, "n", 4, "s")),
        ):
            dev.actions["connectivityReport"] = bad_conn
            client._on_update()
            self.assertEqual(center.state["battery"], 100)
            self.assertTrue(center.state["charging"])
            self.assertEqual(center.state["network"], "")
            self.assertIsNone(center.state["signal"])

        # Canonical mobile network names and Unknown/empty with valid 0..4 signal
        for raw_net, exp_net in (("5G", "5G"), ("LTE", "LTE"), ("HSPA", "HSPA"), ("iDEN", "iDEN"), ("Unknown", ""), ("", "")):
            dev.actions["connectivityReport"] = ps.ActionState(True, "(ssis)", (raw_net, "n", 2, "s"))
            client._on_update()
            self.assertEqual(center.state["network"], exp_net)
            self.assertEqual(center.state["signal"], 2)

        # Disabling connectivity_report plugin hides cellular while keeping battery
        dev.actions["connectivityReport"] = ps.ActionState(True, "(ssis)", ("5G", "n", 4, "s"))
        s.device.set_strv("disabled-plugins", ["connectivity_report", "sms"])
        client._on_update()
        self.assertEqual(center.state["battery"], 100)
        self.assertEqual(center.state["network"], "")
        self.assertIsNone(center.state["signal"])
        self.assertFalse(center.state["messages"])

        # Disabling battery plugin hides battery while keeping connectivityReport
        s.device.set_strv("disabled-plugins", ["battery"])
        client._on_update()
        self.assertIsNone(center.state["battery"])
        self.assertFalse(center.state["charging"])
        self.assertEqual(center.state["network"], "5G")
        self.assertEqual(center.state["signal"], 4)
        center.stop()

    def test_clipboard_directions_no_cross_device_and_write_failures(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_clip_00000000000000000000000"
        decoy_id = "decoy_clip_000000000000000000000"
        s26 = _SpySettings(s26_id, mem)
        decoy = _SpySettings(decoy_id, mem)
        decoy.set_clipboard_send(True)
        decoy.set_clipboard_receive(True)
        decoy.writes.clear()

        # Offline paired S26 Ultra still supports clipboard/telephony configuration
        dev = make_device(s26_id, "Galaxy S26 Ultra", paired=True, connected=False)
        client = _StubClient({s26_id: s26, decoy_id: decoy})
        client._devices = [dev]
        center, _, errors = self._make_center(client)
        center.start()

        self.assertEqual(center.state["status"], "offline")
        self.assertIs(center.state["clipboardSend"], False)
        self.assertIs(center.state["clipboardReceive"], True)

        # Unchanged values do NOT trigger writes
        self.assertTrue(center.handle_action("phoneClipboardSend", False))
        self.assertTrue(center.handle_action("phoneClipboardReceive", True))
        self.assertEqual(s26.writes, [])

        # Strict boolean validation rejects non-bool values
        for bad in (None, 0, 1, "false", "true", []):
            self.assertTrue(center.handle_action("phoneClipboard", bad))
            self.assertTrue(center.handle_action("phoneClipboardSend", bad))
            self.assertTrue(center.handle_action("phoneClipboardReceive", bad))
        self.assertEqual(len(errors), 18)
        self.assertEqual(s26.writes, [])
        errors.clear()

        # phoneClipboard(False) disables only receive-content (send already False)
        self.assertTrue(center.handle_action("phoneClipboard", False))
        self.assertEqual(s26.writes, [("receive-content", False)])
        self.assertIs(center.state["clipboardSend"], False)
        self.assertIs(center.state["clipboardReceive"], False)
        self.assertEqual(errors, [])

        # phoneClipboard(True) enables both
        s26.writes.clear()
        self.assertTrue(center.handle_action("phoneClipboard", True))
        self.assertIs(center.state["clipboardSend"], True)
        self.assertIs(center.state["clipboardReceive"], True)
        self.assertEqual(set(s26.writes), {("receive-content", True), ("send-content", True)})

        # Individual toggles
        s26.writes.clear()
        self.assertTrue(center.handle_action("phoneClipboardSend", False))
        self.assertIs(center.state["clipboardSend"], False)
        self.assertIs(center.state["clipboardReceive"], True)
        self.assertEqual(s26.writes, [("send-content", False)])

        # Partial dual-write failure on phoneClipboard(True): rolls back opt-in & reports error
        s26.set_clipboard_receive(False)
        s26.fail_send = True
        s26.writes.clear()
        client._on_update()
        self.assertTrue(center.handle_action("phoneClipboard", True))
        self.assertEqual(len(errors), 1)
        self.assertIs(center.state["clipboardSend"], False)
        self.assertIs(center.state["clipboardReceive"], False)
        errors.clear()

        # Partial dual-write failure on phoneClipboard(False): keeps successful OFF, never re-enables!
        s26.fail_send = False
        s26.set_clipboard_send(True)
        s26.set_clipboard_receive(True)
        s26.fail_recv = True
        client._on_update()
        self.assertTrue(center.handle_action("phoneClipboard", False))
        self.assertEqual(len(errors), 1)
        self.assertIs(center.state["clipboardSend"], False)
        self.assertIs(center.state["clipboardReceive"], True)
        errors.clear()

        # Read-only null backend rejects all settings writes cleanly
        ro = ps.DeviceSettings(s26_id, backend=Gio.null_settings_backend_new())
        client._settings_map[s26_id] = ro
        client._on_update()
        self.assertTrue(center.handle_action("phoneClipboard", True))
        self.assertTrue(center.handle_action("phoneClipboardSend", True))
        self.assertTrue(center.handle_action("phoneClipboardReceive", False))
        self.assertEqual(len(errors), 3)
        errors.clear()

        # Unavailable/disabled clipboard plugin rejected without mutating disabled-plugins
        s26.fail_recv = False
        client._settings_map[s26_id] = s26
        s26.device.set_strv("disabled-plugins", ["clipboard"])
        client._on_update()
        self.assertIsNone(center.state["clipboardSend"])
        self.assertIsNone(center.state["clipboardReceive"])
        self.assertTrue(center.handle_action("phoneClipboard", False))
        self.assertEqual(len(errors), 1)
        self.assertEqual(s26.disabled_plugins(), ["clipboard"])

        # Decoy settings remained completely untouched
        self.assertEqual(decoy.writes, [])
        self.assertTrue(decoy.get_clipboard_send())
        self.assertTrue(decoy.get_clipboard_receive())
        center.stop()

    def test_telephony_dispatch_and_missing_schemas(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_call_00000000000000000000000"
        s26 = _SpySettings(s26_id, mem)
        dev = make_device(s26_id, "Galaxy S26 Ultra", paired=True, connected=True)
        client = _StubClient({s26_id: s26})
        client._devices = [dev]
        center, _, errors = self._make_center(client)
        center.start()

        self.assertIs(center.state["callPause"], False)
        self.assertEqual(center.state["ringVolume"], "lower")

        self.assertTrue(center.handle_action("phoneCallPause", True))
        self.assertIs(center.state["callPause"], True)
        self.assertTrue(center.handle_action("phoneRingVolume", "mute"))
        self.assertEqual(center.state["ringVolume"], "mute")

        # Unchanged telephony values do not write
        s26.writes.clear()
        self.assertTrue(center.handle_action("phoneCallPause", True))
        self.assertTrue(center.handle_action("phoneRingVolume", "mute"))
        self.assertEqual(s26.writes, [])

        # Other telephony preferences remain untouched
        tel = s26.get_telephony_state()
        self.assertTrue(tel["talking_pause"])
        self.assertEqual(tel["talking_volume"], "mute")
        self.assertTrue(tel["talking_microphone"])

        # Invalid values rejected
        for bad in (None, 1, "yes"):
            self.assertTrue(center.handle_action("phoneCallPause", bad))
            self.assertTrue(center.handle_action("phoneTalkPause", bad))
            self.assertTrue(center.handle_action("phoneTalkMic", bad))
        for bad_vol in (None, 1, "loud", "", "LOWER"):
            self.assertTrue(center.handle_action("phoneRingVolume", bad_vol))
            self.assertTrue(center.handle_action("phoneTalkVolume", bad_vol))
        self.assertEqual(len(errors), 19)
        errors.clear()

        # In-call settings dispatch and no-op suppression
        self.assertIs(center.state["talkPause"], True)
        self.assertEqual(center.state["talkVolume"], "mute")
        self.assertIs(center.state["talkMic"], True)
        self.assertTrue(center.handle_action("phoneTalkPause", False))
        self.assertTrue(center.handle_action("phoneTalkVolume", "lower"))
        self.assertTrue(center.handle_action("phoneTalkMic", False))
        self.assertIs(center.state["talkPause"], False)
        self.assertEqual(center.state["talkVolume"], "lower")
        self.assertIs(center.state["talkMic"], False)
        s26.writes.clear()
        self.assertTrue(center.handle_action("phoneTalkPause", False))
        self.assertTrue(center.handle_action("phoneTalkVolume", "lower"))
        self.assertTrue(center.handle_action("phoneTalkMic", False))
        self.assertEqual(s26.writes, [])

        # Missing GSettings schemas -> graceful None values, no crash
        empty_src = Gio.SettingsSchemaSource.get_default()  # test missing via non-existent schema wrapper
        broken = ps.DeviceSettings(s26_id, backend=mem, schema_source=None)
        broken._schema_source = None
        client._settings_map[s26_id] = broken
        client._on_update()
        self.assertFalse(broken.available())
        self.assertIsNone(center.state["clipboardSend"])
        self.assertIsNone(center.state["callPause"])
        self.assertIsNone(center.state["ringVolume"])
        self.assertIsNone(center.state["talkPause"])
        self.assertIsNone(center.state["talkVolume"])
        self.assertIsNone(center.state["talkMic"])
        self.assertTrue(center.handle_action("phoneCallPause", True))
        self.assertTrue(center.handle_action("phoneTalkPause", True))
        self.assertTrue(center.handle_action("phoneTalkVolume", "mute"))
        self.assertTrue(center.handle_action("phoneTalkMic", True))
        self.assertEqual(len(errors), 4)
        center.stop()
        _ = empty_src

    def test_manual_clipboard_push_share_and_unmount_actions(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_extra_0000000000000000000000"
        s26 = _SpySettings(s26_id, mem)

        class _MountGallery:
            def __init__(self):
                self.mounted = True
                self.busy = False
                self.unmounts = 0
                self.unmount_result = (True, "Requested storage unmount.")

            def connect_mount_signals(self, _cb):
                pass

            def close(self):
                pass

            def abort_if_stale(self):
                return False

            def is_mounted(self):
                return self.mounted

            def unmount(self, on_done):
                self.unmounts += 1
                ok, msg = self.unmount_result
                if ok:
                    self.mounted = False
                on_done(ok, msg)

        gallery = _MountGallery()
        dev = make_device(
            s26_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={
                "clipboardPush": ps.ActionState(True, "", None),
                "share": ps.ActionState(True, "", None),
                "mount": ps.ActionState(True, "", None),
                "unmount": ps.ActionState(True, "", None),
            },
        )
        client = _StubClient({s26_id: s26})
        client._devices = [dev]
        center, _, errors = self._make_center(client, gallery=gallery)
        center.start()

        # Starting never triggers clipboard push, share, or unmount automatically.
        self.assertEqual(client.activated, [])
        self.assertEqual(gallery.unmounts, 0)
        self.assertTrue(center.state["clipboardPush"])
        self.assertTrue(center.state["share"])
        self.assertTrue(center.state["galleryMounted"])
        self.assertTrue(center.state["canUnmount"])

        # Bad parameters rejected without side effects.
        self.assertTrue(center.handle_action("phoneClipboardPush", "text"))
        self.assertTrue(center.handle_action("phoneShare", "/tmp/a"))
        self.assertTrue(center.handle_action("phoneUnmount", True))
        self.assertEqual(len(errors), 3)
        self.assertEqual(client.activated, [])
        self.assertEqual(gallery.unmounts, 0)
        errors.clear()

        # Explicit clicks dispatch once.
        self.assertTrue(center.handle_action("phoneClipboardPush", None))
        self.assertTrue(center.handle_action("phoneShare", None))
        self.assertEqual(client.activated, [("clipboardPush", None), ("share", None)])

        # Unmount failure emits safe message; success refreshes galleryMounted to False.
        gallery.unmount_result = (False, "raw internal traceback")
        self.assertTrue(center.handle_action("phoneUnmount", None))
        self.assertEqual(errors, ["Couldn’t unmount phone storage."])
        self.assertTrue(center.state["galleryMounted"])
        errors.clear()

        gallery.unmount_result = (True, "Requested storage unmount.")
        self.assertTrue(center.handle_action("phoneUnmount", None))
        self.assertEqual(gallery.unmounts, 2)
        self.assertFalse(center.state["galleryMounted"])
        self.assertEqual(errors, [])

        # Repeating unmount while unmounted is refused cleanly.
        self.assertTrue(center.handle_action("phoneUnmount", None))
        self.assertEqual(gallery.unmounts, 2)
        self.assertEqual(len(errors), 1)
        errors.clear()

        # Disabled plugins suppress capabilities and block actions.
        s26.device.set_strv("disabled-plugins", ["clipboard", "share", "sftp"])
        client._on_update()
        self.assertFalse(center.state["clipboardPush"])
        self.assertFalse(center.state["share"])
        self.assertFalse(center.state["canUnmount"])
        self.assertFalse(center.state["galleryMounted"])
        self.assertTrue(center.handle_action("phoneClipboardPush", None))
        self.assertTrue(center.handle_action("phoneShare", None))
        self.assertEqual(len(errors), 2)
        center.stop()

    def _phone(self, **kwargs):
        """A connected S26 Ultra that can do everything, with its settings and stub client."""
        s26_id = "s26_new_000000000000000000000000"
        settings = _SpySettings(s26_id, Gio.memory_settings_backend_new())
        actions = {"battery": ps.ActionState(True, "(bsii)", (False, "bat", 82, 46740)),
                   **{name: ps.ActionState(True, "", None) for name in ("clipboardPush", "shareUri", "mount")}}
        client = _StubClient({s26_id: settings}, **kwargs)
        client._devices = [make_device(s26_id, "Galaxy S26 Ultra", actions=actions)]
        return client, settings, actions

    def test_battery_time_is_an_estimate_or_nothing(self):
        client, _settings, actions = self._phone()
        center, _, _ = self._make_center(client)
        center.start()
        for reading, expected in (((False, "bat", 82, 46740), 46800), ((False, "bat", 82, 46790), 46800),
                                  ((True, "bat", 82, 100), 300), ((False, "bat", 82, 0), None),
                                  ((False, "bat", 82, -1), None), ((False, "bat", 82, 10 ** 8), None),
                                  ((True, "bat", 100, 600), None), ((False, "bat", 100, 90000), 90000),
                                  ((False, "bat", -1, 600), None)):
            actions["battery"] = ps.ActionState(True, "(bsii)", reading)
            client._on_update()
            self.assertEqual(center.state["batteryTime"], expected, reading)
        center.stop()

    def test_links_and_clipboard_confirm_each_send(self):
        client, settings, _actions = self._phone()
        center, _, errors = self._make_center(client)
        center.start()
        self.assertTrue(center.state["link"])
        self.assertEqual(center.state["sent"], "")
        for bad in (None, "", 5, "example.com", "ftp://example.com/a", "file:///etc/passwd", "javascript:alert(1)",
                    "https://", "https://a.b/c d", "https://a.b/\nx", "tel:123", "https://a.b/" + "x" * 2048):
            self.assertTrue(center.handle_action("phoneLink", bad))
            self.assertEqual(errors, ["Only web links can be opened on the phone."], bad)
            errors.clear()
        self.assertEqual(client.activated, [])

        link = "https://example.com/a?b=c#d"
        center.handle_action("phoneLink", link)
        self.assertEqual([(n, v.unpack()) for n, v in client.activated], [("shareUri", link)])
        self.assertEqual(center.state["sent"], "link:1")
        center.handle_action("phoneClipboardPush", None)
        self.assertEqual(center.state["sent"], "clipboard:2")
        center.handle_action("phoneClipboardPush", None)
        self.assertEqual(center.state["sent"], "clipboard:3", "the same thing again is a new confirmation")

        # What failed is never confirmed.
        client.activate_result = (False, "raw internal traceback")
        center.handle_action("phoneLink", link)
        center.handle_action("phoneClipboardPush", None)
        self.assertEqual(center.state["sent"], "clipboard:3")
        self.assertEqual(errors[0], "Couldn’t open the link on the phone.")
        self.assertNotIn("traceback", " ".join(errors))
        errors.clear()

        settings.device.set_strv("disabled-plugins", ["share"])
        client._on_update()
        self.assertFalse(center.state["link"])
        client.activated.clear()
        center.handle_action("phoneLink", link)
        self.assertEqual((client.activated, len(errors)), ([], 1))
        center.stop()

    def test_reconnect_looks_again_or_starts_the_service(self):
        client, _settings, actions = self._phone()
        center, _, errors = self._make_center(client)
        center.start()
        center.handle_action("phoneReconnect", None)
        self.assertEqual(client.activated, [], "nothing to do while connected")

        phone = client._devices
        client._devices = [make_device(phone[0].device_id, "Galaxy S26 Ultra", connected=False)]
        client._on_update()
        self.assertFalse(center.state["reconnecting"])
        center.handle_action("phoneReconnect", "now")
        self.assertEqual((client.activated, len(errors)), ([], 1))
        center.handle_action("phoneReconnect", None)
        center.handle_action("phoneReconnect", None)  # a second click while looking
        self.assertEqual(client.activated, [("app.refresh", None)])
        self.assertTrue(center.state["reconnecting"])
        client._devices = phone
        client._on_update()
        self.assertEqual((center.state["status"], center.state["reconnecting"]), ("ready", False))
        center.stop()
        self.assertEqual(center._reconnect_timer, 0)

        client, _settings, _actions = self._phone(service_active=False)
        center, _, errors = self._make_center(client)
        center.start()
        client.activate_result = (False, "no such unit")
        with mock.patch.object(pc, "RECONNECT_SECONDS", 0):
            center.handle_action("phoneReconnect", None)
        self.assertEqual(client.activated, [("start", None)])
        self.assertEqual(errors, ["Couldn’t reach Zorin Connect."])
        self.assertTrue(center.state["reconnecting"])
        while center._reconnect_timer:
            GLib.MainContext.default().iteration(True)
        self.assertFalse(center.state["reconnecting"], "gives up by itself")
        center.stop()

    def test_alert_switches_change_only_their_own_setting(self):
        client, settings, _actions = self._phone()
        center, _, errors = self._make_center(client)
        center.start()
        for action, (plugin, key, name) in pc.ALERTS.items():
            before = {n: center.state[n] for _p, _k, n in pc.ALERTS.values()}
            self.assertIs(type(before[name]), bool, name)
            center.handle_action(action, not before[name])
            self.assertEqual({n: center.state[n] for n in before}, before | {name: not before[name]})
            self.assertEqual(settings.plugin(plugin).get_boolean(key), not before[name])
            for bad in (None, 1, "on"):
                center.handle_action(action, bad)
            self.assertEqual(center.state[name], not before[name])
            self.assertEqual(len(errors), 3)
            errors.clear()
        settings.device.set_strv("disabled-plugins", ["battery"])
        client._on_update()
        self.assertIsNone(center.state["batteryFull"])
        self.assertIsNotNone(center.state["laptopAlerts"])
        center.handle_action("phoneBatteryFull", True)
        self.assertEqual(errors, ["Phone alert settings are unavailable."])
        center.stop()

    def test_files_open_the_whole_storage(self):
        gallery = mock.Mock(busy=False, abort_if_stale=lambda: False, is_mounted=lambda: False)
        client, _settings, _actions = self._phone()
        center, _, errors = self._make_center(client, gallery=gallery)
        center.start()
        center.handle_action("phoneFiles", "x")
        self.assertEqual((gallery.browse_gallery.call_count, len(errors)), (0, 1))
        for action, root in (("phoneFiles", True), ("phoneGallery", False)):
            center.handle_action(action, None)
            self.assertEqual(gallery.browse_gallery.call_args.kwargs, {"root_only": root})
        center.stop()

    def test_music_comes_from_the_selected_phone_only(self):
        song = {"title": "Song", "artist": "", "playing": True, "next": True, "previous": True, "toggle": True}
        media = mock.Mock()
        media.state.side_effect = lambda name: dict(song) if name == "Galaxy S26 Ultra" else None
        client, settings, _actions = self._phone()
        center, _, errors = self._make_center(client, media=media)
        center.start()
        media.start.assert_called_once_with()
        self.assertEqual(center.state["media"], song)
        center.handle_action("phoneMediaNext", None)
        self.assertEqual(media.control.call_args.args[:2], ("Galaxy S26 Ultra", "phoneMediaNext"))
        media.control.call_args.args[2]()
        self.assertEqual(errors, ["Couldn’t control the phone’s player."])
        errors.clear()
        center.handle_action("phoneMediaNext", 3)
        settings.device.set_strv("disabled-plugins", ["mpris"])
        client._on_update()
        self.assertIsNone(center.state["media"])
        center.handle_action("phoneMediaToggle", None)
        self.assertEqual((media.control.call_count, len(errors)), (1, 2))
        center.stop()
        media.stop.assert_called_once_with()

    def test_actions_dispatch_validation_and_stop_disconnects(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_act_000000000000000000000000"
        s26 = _SpySettings(s26_id, mem)
        dev = make_device(
            s26_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={
                "sms": ps.ActionState(True, "", None),
                "keyboard": ps.ActionState(True, "", None),
                "mount": ps.ActionState(False, "", None),
            },
        )
        client = _StubClient({s26_id: s26})
        client._devices = [dev]
        spawns = []
        center, updates, errors = self._make_center(
            client,
            packet_spawner=lambda argv: spawns.append(argv),
            packet_installed=True,
        )
        center.start()

        # No actions on start
        self.assertEqual(spawns, [])
        self.assertEqual(client.activated, [])

        # Unknown action returns False
        self.assertFalse(center.handle_action("noise", 2))

        # Malformed payloads rejected
        for name in ("quickShare", "phoneMessages", "phoneKeyboard", "phoneGallery"):
            self.assertTrue(center.handle_action(name, "bad"))
        self.assertEqual(len(errors), 4)
        self.assertEqual(spawns, [])
        self.assertEqual(client.activated, [])
        errors.clear()

        # Valid clicks
        self.assertTrue(center.handle_action("quickShare", None))
        self.assertEqual(spawns, [["/usr/bin/flatpak", "run", "io.github.nozwock.Packet"]])

        self.assertTrue(center.handle_action("phoneMessages", None))
        self.assertTrue(center.handle_action("phoneKeyboard", None))
        self.assertEqual(client.activated, [("sms", None), ("keyboard", None)])

        # Unavailable gallery rejected cleanly without sensitive text
        self.assertTrue(center.handle_action("phoneGallery", None))
        self.assertEqual(len(errors), 1)
        self.assertNotIn(s26_id, errors[0])
        errors.clear()

        # quickShare failure when Packet missing or spawner fails
        center_no_pkt, _, err_no_pkt = self._make_center(client, packet_installed=False)
        center_no_pkt.start()
        self.assertFalse(center_no_pkt.state["packet"])
        self.assertTrue(center_no_pkt.handle_action("quickShare", None))
        self.assertEqual(len(err_no_pkt), 1)
        center_no_pkt.stop()

        def _boom(_argv):
            raise FileNotFoundError("no flatpak")

        center_fail_pkt, _, err_fail_pkt = self._make_center(
            client, packet_spawner=_boom, packet_installed=True
        )
        center_fail_pkt.start()
        self.assertTrue(center_fail_pkt.handle_action("quickShare", None))
        self.assertEqual(len(err_fail_pkt), 1)
        center_fail_pkt.stop()

        # After stop, updates and errors are ignored
        count_before = len(updates)
        center.stop()
        self.assertTrue(client.stopped)
        client._on_update()
        self.assertEqual(len(updates), count_before)
        self.assertFalse(center.handle_action("quickShare", None))
        self.assertEqual(len(spawns), 1)

    def test_samsung_find_web_and_ring_eligibility_and_actions(self):
        mem = Gio.memory_settings_backend_new()
        s26_id = "s26_find_00000000000000000000000"
        decoy_id = "decoy_find_000000000000000000000"
        s26 = _SpySettings(s26_id, mem)
        decoy = make_device(
            decoy_id,
            "Pixel 8",
            paired=True,
            connected=True,
            actions={"ring": ps.ActionState(True, "", None)},
        )
        s26_dev = make_device(
            s26_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={"ring": ps.ActionState(True, "", None)},
        )
        client = _StubClient({s26_id: s26})
        client._devices = [decoy, s26_dev]

        # 1. findWeb uses Gio.AppInfo.launch_default_for_uri_async with fixed official URL regardless of phone state
        launched = []

        def fake_launch_async(uri, ctx, cancel, cb):
            launched.append((uri, ctx, cancel, cb))
            cb(None, "ok-res")

        offline_client = _StubClient({}, service_active=False)
        center_web, _, err_web = self._make_center(offline_client)
        center_web.start()
        with mock.patch.object(pc.Gio.AppInfo, "launch_default_for_uri_async", side_effect=fake_launch_async), \
                mock.patch.object(pc.Gio.AppInfo, "launch_default_for_uri_finish", return_value=True):
            self.assertTrue(center_web.handle_action("findWeb", None))
            self.assertEqual(len(launched), 1)
            self.assertEqual(launched[0][0], "https://smartthingsfind.samsung.com/")
            self.assertEqual(err_web, [])

            # Non-None value rejected, no URL launched
            self.assertTrue(center_web.handle_action("findWeb", "https://evil.example/"))
            self.assertEqual(len(launched), 1)
            self.assertEqual(len(err_web), 1)
            err_web.clear()

        # Async error surfaces safe message
        with mock.patch.object(pc.Gio.AppInfo, "launch_default_for_uri_async", side_effect=fake_launch_async), \
                mock.patch.object(pc.Gio.AppInfo, "launch_default_for_uri_finish", side_effect=GLib.Error("nope")):
            self.assertTrue(center_web.handle_action("findWeb", None))
            self.assertEqual(err_web, ["Couldn’t open Samsung Find."])
        center_web.stop()

        # 2. Positive ring eligibility & action
        center, _, errors = self._make_center(client)
        center.start()
        self.assertTrue(center.state["ring"])
        self.assertTrue(center.handle_action("phoneRing", None))
        self.assertEqual(client.activated, [("ring", None)])
        self.assertEqual(errors, [])

        # Non-None value rejected
        client.activated.clear()
        self.assertTrue(center.handle_action("phoneRing", True))
        self.assertEqual(client.activated, [])
        self.assertEqual(len(errors), 1)
        errors.clear()

        # Activation failure emits safe error without leaking device ID
        client.activate_result = (False, f"D-Bus error on {s26_id}")
        self.assertTrue(center.handle_action("phoneRing", None))
        self.assertEqual(len(errors), 1)
        self.assertNotIn(s26_id, errors[0])
        errors.clear()
        client.activate_result = (True, "")

        # 3. Negative cases for state["ring"] and action-time re-check
        # Parameterized ring rejected
        s26_dev.actions["ring"] = ps.ActionState(True, "s", None)
        client._on_update()
        self.assertFalse(center.state["ring"])
        self.assertTrue(center.handle_action("phoneRing", None))
        self.assertEqual(len(errors), 1)
        errors.clear()

        # Disabled ring action rejected
        s26_dev.actions["ring"] = ps.ActionState(False, "", None)
        client._on_update()
        self.assertFalse(center.state["ring"])

        # Missing ring action rejected
        s26_dev.actions.pop("ring")
        client._on_update()
        self.assertFalse(center.state["ring"])

        # Disabled findmyphone plugin rejected (even when action enabled)
        s26_dev.actions["ring"] = ps.ActionState(True, "", None)
        s26.device.set_strv("disabled-plugins", ["findmyphone"])
        client._on_update()
        self.assertFalse(center.state["ring"])
        # Re-check at action time even if cached _state["ring"] were stale True
        center._state["ring"] = True
        client.activated.clear()
        self.assertTrue(center.handle_action("phoneRing", None))
        self.assertEqual(client.activated, [])
        self.assertEqual(len(errors), 1)
        self.assertFalse(center.state["ring"])
        errors.clear()

        # Offline, unpaired, ambiguous, and service down -> ring is False and phoneRing refused
        s26.device.set_strv("disabled-plugins", [])
        s26_dev.connected = False
        client._on_update()
        self.assertFalse(center.state["ring"])

        s26_dev.connected = True
        s26_dev.paired = False
        client._on_update()
        self.assertFalse(center.state["ring"])

        s26_dev.paired = True
        s26_other = make_device(
            "s26_other_find_000000000000000000",
            "Work S26 Ultra",
            paired=True,
            connected=True,
            actions={"ring": ps.ActionState(True, "", None)},
        )
        client._devices = [decoy, s26_dev, s26_other]
        client._on_update()
        self.assertEqual(center.state["status"], "ambiguous")
        self.assertFalse(center.state["ring"])

        # Only decoy paired -> unpaired, ring False
        client._devices = [decoy]
        client._on_update()
        self.assertEqual(center.state["status"], "unpaired")
        self.assertFalse(center.state["ring"])
        self.assertTrue(center.handle_action("phoneRing", None))
        self.assertEqual(len(errors), 1)
        center.stop()

    def test_zorin_client_clears_actions_and_rejects_stale_async_replies(self):
        class _FakeBus:
            def __init__(self):
                self.next_sub = 1
                self.calls = []

            def signal_subscribe(self, *_args):
                sid = self.next_sub
                self.next_sub += 1
                return sid

            def signal_unsubscribe(self, _sid):
                pass

            def call(self, _bus, obj_path, iface, method, _params, _rtype, _flags, _timeout, _cancel, cb):
                self.calls.append((obj_path, iface, method, cb))

            def call_finish(self, res):
                return res

        bus = _FakeBus()
        updates = []
        client = ps.ZorinConnectClient(lambda: updates.append(True), bus=bus)
        client._name_owner = ":1.10"
        client._service_epoch = 1

        s26_path = f"{ps.DEVICE_PATH_PREFIX}s26_guard_000000000000000000000"
        props = {
            "Id": "s26_guard_000000000000000000000",
            "Name": "Galaxy S26 Ultra",
            "Paired": True,
            "Connected": True,
            "Type": "smartphone",
            "IconName": "smartphone-symbolic",
        }
        client._on_interfaces_added(
            None,
            ":1.10",
            "/",
            ps.OBJECT_MANAGER_IFACE,
            "InterfacesAdded",
            GLib.Variant("(oa{sa{sv}})", (s26_path, {ps.DEVICE_IFACE: {k: GLib.Variant("b" if isinstance(v, bool) else "s", v) for k, v in props.items()}})),
        )
        # First DescribeAll is in flight
        self.assertEqual(len(bus.calls), 1)
        _path, _iface, _method, cb1 = bus.calls.pop(0)

        # Complete DescribeAll #1 with battery=80
        cb1(
            None,
            GLib.Variant(
                "(a{s(bgav)})",
                ({"battery": (True, "(bsii)", [GLib.Variant("(bsii)", (False, "bat", 80, 100))])},),
            ),
        )
        self.assertEqual(client.selection.device.battery.level, 80)

        # Disconnect via PropertiesChanged -> actions MUST clear immediately (no stale 80)
        client._on_properties_changed(
            None,
            ":1.10",
            s26_path,
            ps.PROPS_IFACE,
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (ps.DEVICE_IFACE, {"Connected": GLib.Variant("b", False)}, [])),
        )
        self.assertEqual(client.selection.status, "offline")
        self.assertEqual(client.selection.device.actions, {})
        self.assertFalse(client.selection.device.actions_loaded)
        self.assertEqual(bus.calls, [])

        # Reconnect -> clears any stale actions and issues DescribeAll #2
        client._on_properties_changed(
            None,
            ":1.10",
            s26_path,
            ps.PROPS_IFACE,
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (ps.DEVICE_IFACE, {"Connected": GLib.Variant("b", True)}, [])),
        )
        self.assertEqual(len(bus.calls), 1)
        _, _, _, cb2 = bus.calls.pop(0)

        # Disconnect again before cb2 finishes -> cb2 MUST be rejected on arrival!
        client._on_properties_changed(
            None,
            ":1.10",
            s26_path,
            ps.PROPS_IFACE,
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (ps.DEVICE_IFACE, {"Connected": GLib.Variant("b", False)}, [])),
        )
        cb2(
            None,
            GLib.Variant(
                "(a{s(bgav)})",
                ({"battery": (True, "(bsii)", [GLib.Variant("(bsii)", (False, "bat", 55, 100))])},),
            ),
        )
        self.assertEqual(client.selection.device.actions, {})

        # Service restarts on same path with new owner -> old ManagedObjects/DescribeAll ignored
        client._on_service_appeared(None, ps.ZORIN_BUS, ":1.20")
        self.assertEqual(len(bus.calls), 1)
        _, _, method, mo_cb = bus.calls.pop(0)
        self.assertEqual(method, "GetManagedObjects")
        client._on_service_appeared(None, ps.ZORIN_BUS, ":1.21")
        self.assertEqual(len(bus.calls), 1)
        _, _, _, mo_cb_new = bus.calls.pop(0)

        # Old GetManagedObjects from :1.20 ignored
        mo_cb(
            None,
            GLib.Variant(
                "(a{oa{sa{sv}}})",
                ({s26_path: {ps.DEVICE_IFACE: {k: GLib.Variant("b" if isinstance(v, bool) else "s", v) for k, v in props.items()}}},),
            ),
        )
        self.assertEqual(client._devices, {})
        # New GetManagedObjects from :1.21 accepted
        mo_cb_new(
            None,
            GLib.Variant(
                "(a{oa{sa{sv}}})",
                ({s26_path: {ps.DEVICE_IFACE: {k: GLib.Variant("b" if isinstance(v, bool) else "s", v) for k, v in props.items()}}},),
            ),
        )
        self.assertIn(s26_path, client._devices)
        client.stop()

    def test_fail_closed_on_invalid_ids_uris_and_skips_mount_probe_when_mount_enabled(self):
        mem = Gio.memory_settings_backend_new()
        good_id = "s26_uri_000000000000000000000000"
        good_settings = _SpySettings(good_id, mem)
        good_settings.device.set_string("last-connection", "lan://[::bad")
        self.assertIsNone(good_settings.connection_host())

        bad_dev = make_device(
            "bad/device/id",
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={"battery": ps.ActionState(True, "(bsii)", (False, "bat", 88, 100))},
        )
        real_client = ps.ZorinConnectClient(lambda: None, bus=None, settings_backend=mem) if False else None
        _ = real_client

        class _ExplodingGallery:
            def __init__(self):
                self.is_mounted_calls = 0
                self.raise_on_mount = False

            @property
            def busy(self):
                return False

            def connect_mount_signals(self, _cb):
                pass

            def close(self):
                pass

            def abort_if_stale(self):
                return False

            def is_mounted(self):
                self.is_mounted_calls += 1
                if self.raise_on_mount:
                    raise GLib.Error("mount failed")
                return False

        client = _StubClient({good_id: good_settings})
        bad_client = _StubClient({})
        bad_client._devices = [bad_dev]
        bad_client.get_settings = lambda did=None: ps.DeviceSettings(did, backend=mem)

        # Invalid device ID fails closed without crashing updates
        gallery_ctrl = ps.GalleryController(bad_client, runtime_dir=self.runtime_dir, volume_monitor=self.vm)
        center, _, _ = self._make_center(bad_client, gallery=gallery_ctrl)
        center.start()
        self.assertEqual(center.state["status"], "ready")
        self.assertEqual(center.state["battery"], 88)
        self.assertIsNone(center.state["clipboardSend"])
        self.assertFalse(center.state["gallery"])
        center.stop()

        # When mount action is enabled, is_mounted() is NOT probed synchronously
        probe_gallery = _ExplodingGallery()
        good_dev = make_device(
            good_id,
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={"mount": ps.ActionState(True, "", None)},
        )
        client._devices = [good_dev]
        center2, _, _ = self._make_center(client, gallery=probe_gallery)
        center2.start()
        self.assertTrue(center2.state["gallery"])
        self.assertEqual(probe_gallery.is_mounted_calls, 0)

        # When mount action is disabled and is_mounted() raises, fail closed to gallery=False
        probe_gallery.raise_on_mount = True
        good_dev.actions["mount"] = ps.ActionState(False, "", None)
        client._on_update()
        self.assertEqual(probe_gallery.is_mounted_calls, 1)
        self.assertFalse(center2.state["gallery"])
        center2.stop()


def run_private_dbus_lifecycle_tests(tmpdir: Path) -> None:
    """Test real ZorinConnectClient + PhoneCenter over a private session bus."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    runtime_dir = tmpdir / "run"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    mem = Gio.memory_settings_backend_new()
    server = MockZorinConnectServer(bus, runtime_dir)
    server.devices[server.s26_path]["Paired"] = True
    server.devices[server.s26_path]["Connected"] = True
    server.start()

    updates = []
    errors = []
    opened = []
    spawns = []
    center = pc.PhoneCenter(
        lambda: updates.append(center.state),
        lambda msg: errors.append(msg),
        bus=bus,
        settings_backend=mem,
        runtime_dir=runtime_dir,
        uri_opener=lambda u: opened.append(u),
        packet_spawner=lambda argv: spawns.append(argv),
        packet_installed=True,
    )
    try:
        center.start()
        # 1. Fresh DescribeAll populates valid connected battery & connectivity immediately
        pump_until(lambda: center.state["status"] == "ready" and center.state["battery"] == 84)
        st = center.state
        assert st["charging"] is True
        assert st["network"] == "5G"
        assert st["signal"] == 4
        assert st["messages"] and st["gallery"] and st["keyboard"] and st["ring"]
        assert not spawns and not server.activated_actions

        # Ring via private D-Bus
        assert center.handle_action("phoneRing", None)
        pump_until(lambda: any(a == (server.s26_path, "ring", []) for a in server.activated_actions))
        server.activated_actions.clear()

        # Disabling findmyphone plugin blocks ring immediately
        ds_find = ps.DeviceSettings(server.s26_id, backend=mem)
        ds_find.device.set_strv("disabled-plugins", ["findmyphone"])
        pump_until(lambda: center.state["ring"] is False)
        assert center.handle_action("phoneRing", None)
        assert not server.activated_actions
        assert errors
        errors.clear()
        ds_find.device.set_strv("disabled-plugins", [])
        pump_until(lambda: center.state["ring"] is True)

        # 2. Live battery update & external GSettings update
        server.update_s26_battery(52)
        pump_until(lambda: center.state["battery"] == 52)
        ds = ps.DeviceSettings(server.s26_id, backend=mem)
        ds.set_clipboard_send(True)
        pump_until(lambda: center.state["clipboardSend"] is True)

        # 3. Gallery async flow -> galleryBusy True -> opens DCIM/Camera -> galleryBusy False
        assert center.handle_action("phoneGallery", None)
        assert center.state["galleryBusy"] is True
        pump_until(lambda: not center.state["galleryBusy"] and bool(opened))
        assert opened[0].endswith("/DCIM/Camera")

        # 4. Disconnect clears stale telemetry & actions immediately (never kept across offline)
        server.update_s26_props(Connected=False)
        pump_until(lambda: center.state["status"] == "offline")
        assert center.state["battery"] is None
        assert center.state["charging"] is False
        assert center.state["network"] == ""
        assert center.state["signal"] is None
        assert not center.state["messages"] and not center.state["gallery"] and not center.state["keyboard"]
        assert center.state["ring"] is False

        # 5. Real async in-flight DescribeAll from before disconnect must be dropped on reconnect
        pending_invs = []

        class _DelayedServer(MockZorinConnectServer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.defer_describe = False

            def _on_actions_call(self, conn, sender, path, iface, method, params, inv):
                if method == "DescribeAll" and path == self.s26_path and self.defer_describe:
                    pending_invs.append(inv)
                    return
                super()._on_actions_call(conn, sender, path, iface, method, params, inv)

        server.stop()
        pump_until(lambda: center.state["status"] == "unavailable")

        d_server = _DelayedServer(bus, runtime_dir)
        d_server.devices[d_server.s26_path]["Paired"] = True
        d_server.devices[d_server.s26_path]["Connected"] = True
        d_server.s26_actions["battery"] = (True, "(bsii)", [GLib.Variant("(bsii)", (True, "bat", 22, 100))])
        d_server.defer_describe = True
        d_server.start()
        try:
            # Wait for DescribeAll #1 (with stale 22%) to be queued on server
            pump_until(lambda: len(pending_invs) == 1)
            # Phone disconnects and reconnects with 77% before DescribeAll #1 replies
            d_server.defer_describe = False
            d_server.update_s26_props(Connected=False)
            pump_until(lambda: center.state["status"] == "offline")
            d_server.s26_actions["battery"] = (True, "(bsii)", [GLib.Variant("(bsii)", (False, "bat", 77, 900))])
            d_server.update_s26_props(Connected=True)
            pump_until(lambda: center.state["status"] == "ready" and center.state["battery"] == 77)

            # Now release stale DescribeAll #1 (22%): client MUST ignore it!
            pending_invs.pop().return_value(GLib.Variant("(a{s(bgav)})", (
                {"battery": (True, "(bsii)", [GLib.Variant("(bsii)", (True, "bat", 22, 100))])},
            )))
            for _ in range(10):
                GLib.MainContext.default().iteration(False)
            assert center.state["battery"] == 77

            # Gallery async disconnect abort: clear prior mock mount so mount stays in flight
            import shutil

            for sub in ("gvfs", "zorin-connect"):
                shutil.rmtree(runtime_dir / sub, ignore_errors=True)
            opened.clear()
            assert center.handle_action("phoneGallery", None)
            assert center.state["galleryBusy"] is True
            d_server.update_s26_props(Connected=False)
            pump_until(lambda: center.state["status"] == "offline" and not center.state["galleryBusy"])
            assert not opened
            assert errors and "disconnected" in errors[-1].lower()
            errors.clear()
        finally:
            d_server.stop()

        # 6. Service vanish & restart on the same object path recovers cleanly
        pump_until(lambda: center.state["status"] == "unavailable")
        assert center.state["battery"] is None
        assert center.state["network"] == ""

        server2 = MockZorinConnectServer(bus, runtime_dir)
        server2.devices[server2.s26_path]["Paired"] = True
        server2.devices[server2.s26_path]["Connected"] = True
        server2.s26_actions["battery"] = (True, "(bsii)", [GLib.Variant("(bsii)", (True, "bat", 63, 500))])
        server2.start()
        try:
            pump_until(lambda: center.state["status"] == "ready" and center.state["battery"] == 63)
        finally:
            server2.stop()

        assert not errors
    finally:
        center.stop()
        server.stop()


class PhoneCenterDBusTests(unittest.TestCase):
    def test_private_dbus_lifecycle_and_restart(self):
        with tempfile.TemporaryDirectory(prefix="phone-center-") as tmp:
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": tmp,
                "XDG_RUNTIME_DIR": f"{tmp}/run",
                "GSETTINGS_BACKEND": "memory",
                "GIO_USE_VFS": "local",
                "GIO_USE_VOLUME_MONITOR": "unix",
            }
            Path(env["XDG_RUNTIME_DIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
            proc = subprocess.run(
                [
                    "dbus-run-session",
                    "--config-file",
                    str(TESTS_DIR / "session.conf"),
                    "--",
                    sys.executable,
                    "-B",
                    __file__,
                    "--private",
                    tmp,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        run_private_dbus_lifecycle_tests(Path(sys.argv[2]))
    else:
        unittest.main()
