# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure tests for auto-pause, alerts, history, toggles and the popup launcher. No D-Bus."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

import test_protocol  # noqa: F401  (puts the extension on sys.path)
import buds_features as F


class Removal(unittest.TestCase):
    def setUp(self):
        self.d = F.RemovalDetector()

    def test_first_reading_is_only_a_baseline(self):
        self.assertEqual(self.d.update(1, "idle", "idle"), "cancel")
        self.assertEqual(self.d.update(1, "idle", "idle"), "cancel")

    def test_genuine_removal_arms_and_confirms_once(self):
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "idle", "wearing"), "arm")
        self.assertTrue(self.d.confirm(1, "idle", "wearing"))
        self.assertFalse(self.d.confirm(1, "idle", "wearing"), "One pause per removal")
        self.assertEqual(self.d.update(1, "case", "wearing"), "cancel", "No re-arm without wearing")

    def test_flicker_cancels(self):
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "wearing", "idle"), "arm")
        self.assertEqual(self.d.update(1, "wearing", "wearing"), "cancel")
        self.assertFalse(self.d.confirm(1, "wearing", "wearing"))

    def test_straight_to_case_and_closed_count(self):
        self.d.update(1, "wearing", "case")
        self.assertEqual(self.d.update(1, "case", "case"), "arm")
        self.assertIsNone(self.d.update(1, "closed", "case"))
        self.assertTrue(self.d.confirm(1, "closed", "case"))

    def test_earbud_dropping_off_link_is_not_removal(self):
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "disconnected", "wearing"), "cancel")
        self.assertEqual(self.d.update(1, "wearing", "wearing"), "cancel")
        self.assertFalse(self.d.confirm(1, "disconnected", "wearing"))

    def test_removed_then_lid_closed_still_counts(self):
        # Taken out, dropped in the case and the lid closed before the debounce ends:
        # the earbud leaves the link, but it was removed.
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "case", "wearing"), "arm")
        self.assertTrue(self.d.into_case)
        self.assertIsNone(self.d.update(1, "disconnected", "wearing"))
        self.assertTrue(self.d.confirm(1, "disconnected", "wearing"))
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "idle", "wearing"), "arm")
        self.assertFalse(self.d.into_case, "Idle can be an adjustment: full debounce")
        self.assertIsNone(self.d.update(1, "disconnected", "wearing"))
        self.assertEqual(self.d.update(1, "wearing", "wearing"), "cancel", "Back in the ear")
        self.assertFalse(self.d.confirm(1, "wearing", "wearing"))

    def test_link_loss_and_new_session_reset_baseline(self):
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(1, "unknown", "unknown"), "cancel")
        self.assertEqual(self.d.update(1, "idle", "idle"), "cancel", "Post-loss reading is a baseline")
        self.d.update(1, "wearing", "wearing")
        self.assertEqual(self.d.update(2, "idle", "idle"), "cancel", "New SPP session is a baseline")
        self.d.update(2, "wearing", "idle")
        self.assertEqual(self.d.update(2, "idle", "idle"), "arm")
        self.assertFalse(self.d.confirm(3, "idle", "idle"))


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="buds-feat-")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class Alerts(Folder):
    def test_combined_alert_stays_with_the_low_ear_on_source_change(self):
        for low, high in (("left", "right"), ("right", "left")):
            with self.subTest(low=low):
                path = self.dir / (low + ".json")
                alerts = F.LowBattery(path)
                self.assertEqual(alerts.observe({"buds": 17}), [("buds", 17)])
                self.assertEqual(alerts.observe({low: 17, high: 79}), [])
                alerts = F.LowBattery(path)
                self.assertEqual(alerts.observe({low: 16, high: 80}), [])
                self.assertEqual(alerts.observe({"buds": 15}), [])
                self.assertEqual(alerts.observe({low: 9, high: 78}), [(low, 9)])
                self.assertEqual(alerts.observe({low: 8, high: 19}), [(high, 19)])

    def test_once_per_level_per_discharge(self):
        path = self.dir / "a" / "alerts.json"
        alerts = F.LowBattery(path)
        v = dict(left=50, right=50, case=80, charging=0)
        self.assertEqual(alerts.observe(v), [])
        self.assertEqual(alerts.observe(v | {"left": 20}), [("left", 20)])
        self.assertEqual(alerts.observe(v | {"left": 19}), [])
        self.assertEqual(alerts.observe(v | {"left": 21}), [], "Noise above level stays deduped")
        self.assertEqual(alerts.observe(v | {"left": 9, "right": 8}), [("left", 9), ("right", 8)])
        self.assertEqual(F.LowBattery(path).observe(v | {"left": 9, "right": 8}), [],
                         "Dedup survives a restart")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(alerts.observe(v | {"left": 9, "charging": 0x10}), [])
        self.assertEqual(alerts.observe(v | {"left": 9}), [("left", 9)], "Charging re-arms")
        self.assertEqual(alerts.observe(v | {"left": 25}), [], "Charged elsewhere re-arms")
        self.assertEqual(alerts.observe(v | {"left": 18}), [("left", 18)])

    def test_case_only_at_ten_and_disabled_stays_quiet(self):
        alerts = F.LowBattery(self.dir / "alerts.json")
        v = dict(left=None, right=None, case=15, charging=0)
        self.assertEqual(alerts.observe(v), [])
        self.assertEqual(alerts.observe(v | {"case": 10}, enabled=False), [])
        self.assertEqual(alerts.observe(v | {"case": 10}), [("case", 10)])
        self.assertEqual(alerts.observe(v | {"case": 10, "charging": 1}), [])
        self.assertEqual(F.alert_text([("left", 9), ("case", 10)]),
                         ("Galaxy Buds4 Pro battery low", "Left earbud 9% · Case 10%"))

    def test_undelivered_alert_is_retried(self):
        path = self.dir / "alerts.json"
        alerts = F.LowBattery(path)
        v = dict(left=50, right=50, case=None, charging=0)
        before = dict(alerts.alerted)
        due = alerts.observe(v | {"left": 18})
        self.assertEqual(due, [("left", 18)])
        alerts.retract(due, before)
        self.assertIsNone(alerts.alerted["left"])
        self.assertIsNone(F.LowBattery(path).alerted["left"], "Retraction is saved")
        self.assertEqual(alerts.observe(v | {"left": 17}), [("left", 17)], "Retried")
        # Retracting a second-level alert falls back to the level already delivered.
        before = dict(alerts.alerted)
        due = alerts.observe(v | {"left": 9})
        alerts.retract(due, before)
        self.assertEqual(alerts.alerted["left"], 20)
        self.assertEqual(alerts.observe(v | {"left": 9}), [("left", 9)])

    def test_missing_readings_never_alert(self):
        # A disconnected earbud reads None, never a fake 0%.
        alerts = F.LowBattery(self.dir / "alerts.json")
        self.assertEqual(alerts.observe(dict(left=None, right=None, case=None, charging=0)), [])
        self.assertEqual(alerts.alerted, dict(left=None, right=None, case=None, buds=None))

    def test_none_charging_value_does_not_raise(self):
        alerts = F.LowBattery(self.dir / "alerts.json")
        self.assertEqual(alerts.observe(dict(left=50, right=50, case=80, charging=None)), [])
        self.assertEqual(alerts.observe(dict(left=18, charging=None)), [("left", 18)])

    def test_retract_after_combined_alert_split_preserves_prior_level(self):
        path = self.dir / "split.json"
        alerts = F.LowBattery(path)
        self.assertEqual(alerts.observe({"buds": 18}), [("buds", 18)])
        before = dict(alerts.alerted)
        due = alerts.observe({"left": 9, "right": 80})
        self.assertEqual(due, [("left", 9)])
        alerts.retract(due, before)
        self.assertEqual(alerts.alerted["left"], 20)
        self.assertEqual(F.LowBattery(path).alerted["left"], 20)
        self.assertEqual(alerts.observe({"left": 18, "right": 80}), [])
        self.assertEqual(alerts.observe({"left": 9, "right": 80}), [("left", 9)])

    def test_corrupt_file_is_ignored(self):
        path = self.dir / "alerts.json"
        path.write_text("{nope")
        self.assertEqual(F.LowBattery(path).observe(dict(left=5, charging=0)), [("left", 5)])
        path.write_text('{"left": 13}')
        self.assertIsNone(F.LowBattery(path).alerted["left"])


class HistoryLog(Folder):
    def test_offline_marker_once_after_readings(self):
        path = self.dir / "history.json"
        h = F.History(path)
        v = dict(left=90, right=80, case=40, charging=1)
        self.assertFalse(h.offline(now=900), "Nothing logged yet")
        self.assertTrue(h.observe(1, v, now=1000))
        self.assertTrue(h.offline(now=1100))
        self.assertFalse(h.offline(now=1200), "One marker per disconnect")
        self.assertTrue(h.observe(2, v, now=1300), "Same levels after reconnecting are logged")
        rows = F.read_history(path)
        self.assertEqual(rows[1], dict(time=1100, left=None, right=None, case=None, charging=0))
        self.assertEqual([r["time"] for r in rows], [1000, 1100, 1300])
        self.assertTrue(F.History(path).offline(now=1400), "A restart after a crash closes the run")
        self.assertEqual(F.read_history(path)[-1]["left"], None)
        # A marker never goes back in time.
        h = F.History(self.dir / "skew.json")
        h.observe(1, v, now=5000)
        h.offline(now=4000)
        self.assertEqual(h.entries[-1]["time"], 5000)

    def test_rate_limited_bounded_private_log(self):
        path = self.dir / "h" / "history.json"
        h = F.History(path)
        v = dict(left=90, right=80, case=None, charging=0, noise=1)
        self.assertTrue(h.observe(1, v, now=1000))
        self.assertFalse(h.observe(1, v, now=1010), "Unchanged")
        self.assertFalse(h.observe(1, v | {"left": 89}, now=1100), "Too soon")
        self.assertTrue(h.observe(1, v | {"left": 89}, now=1300), "Pending change lands later")
        self.assertTrue(h.observe(1, v | {"left": 89, "charging": 0x10}, now=1310), "Charging edge")
        self.assertTrue(h.observe(2, v, now=1320), "New connection")
        self.assertFalse(h.observe(2, dict(left=None, right=None, case=None, charging=0), now=9999))
        self.assertTrue(h.observe(2, v, now=1320 + F.HISTORY_HEARTBEAT), "Heartbeat")
        rows = F.read_history(path)
        self.assertEqual([r["time"] for r in rows], [1000, 1300, 1310, 1320, 1320 + 3600])
        self.assertEqual(rows[2], dict(time=1310, left=89, right=80, case=None, charging=16))
        self.assertEqual(set(json.loads(path.read_text())[0]), {"time", "left", "right", "case", "charging"})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["history.json"], "No temp leftovers")

    def test_old_and_excess_entries_drop(self):
        path = self.dir / "history.json"
        day = 86400
        path.write_text(json.dumps([dict(time=i, left=50, right=50, case=50, charging=0)
                                    for i in range(F.HISTORY_LIMIT + 50)]))
        h = F.History(path)
        self.assertEqual(len(h.entries), F.HISTORY_LIMIT)
        h.observe(1, dict(left=1, right=2, case=3, charging=0), now=40 * day)
        self.assertEqual([r["time"] for r in F.read_history(path)], [40 * day])

    def test_read_history_tolerates_garbage(self):
        path = self.dir / "history.json"
        self.assertEqual(F.read_history(path), [])
        path.write_text("[1")
        self.assertEqual(F.read_history(path), [])
        path.write_text(json.dumps([{"time": 5, "left": 101, "right": "x", "case": 3, "charging": -1},
                                    {"time": "1"}, None, {"time": 2, "left": 7}]))
        self.assertEqual(F.read_history(path), [
            dict(time=2, left=7, right=None, case=None, charging=0),
            dict(time=5, left=None, right=None, case=3, charging=0)])

    def test_clear_history_and_export_text_safety(self):
        path = self.dir / "history.json"
        h = F.History(path)
        h.observe(1, dict(left=80, right=75, case=60, charging=0), now=1000)
        self.assertEqual(len(F.read_history(path)), 1)
        self.assertTrue(F.clear_history(path))
        self.assertEqual(F.read_history(path), [])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        # Running History instance notices external clear instead of re-writing stale rows.
        self.assertTrue(h.observe(1, dict(left=70, right=65, case=55, charging=0), now=1010))
        self.assertEqual([r["time"] for r in F.read_history(path)], [1010])

        out = self.dir / "export.csv"
        self.assertTrue(F.export_text(out, "a,b\n1,2\n"))
        self.assertEqual(out.read_text(), "a,b\n1,2\n")
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        # Symlink target is refused and left untouched.
        target = self.dir / "keep.txt"
        target.write_text("keep")
        link = self.dir / "link.csv"
        link.symlink_to(target)
        self.assertFalse(F.export_text(link, "overwrite"))
        self.assertEqual(target.read_text(), "keep")

    def test_default_location_follows_xdg(self):
        old_state = os.environ.get("XDG_STATE_HOME")
        old_cfg = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_STATE_HOME"] = str(self.dir)
        os.environ["XDG_CONFIG_HOME"] = str(self.dir / "cfg")
        try:
            state_root = self.dir / "galaxy-buds-seuil"
            pro_dir = state_root / "buds4-pro"
            self.assertEqual(F.history_path(), pro_dir / "history.json")
            self.assertEqual(F.alerts_path(), pro_dir / "alerts.json")
            self.assertEqual(F.LowBattery().path, pro_dir / "alerts.json")
            self.assertEqual(F.Toggles().path, self.dir / "cfg" / "galaxy-buds-seuil" / "features.json")
            # Legacy model state files are never read, overwritten, or moved.
            state_root.mkdir(parents=True, exist_ok=True)
            legacy_history = state_root / "history.json"
            legacy_alerts = state_root / "alerts.json"
            legacy_history.write_text('[{"time": 1000, "left": 42}]')
            legacy_alerts.write_text('{"left": 20}')
            self.assertEqual(F.read_history(), [])
            self.assertIsNone(F.LowBattery().alerted["left"])
            h = F.History()
            h.observe(1, dict(left=99, right=98, case=97, charging=0), now=2000)
            a = F.LowBattery()
            self.assertEqual(a.observe(dict(left=15, charging=0)), [("left", 15)])
            self.assertEqual(legacy_history.read_text(), '[{"time": 1000, "left": 42}]')
            self.assertEqual(legacy_alerts.read_text(), '{"left": 20}')
            self.assertTrue((pro_dir / "history.json").is_file())
            self.assertTrue((pro_dir / "alerts.json").is_file())
            os.environ["XDG_STATE_HOME"] = "relative/ignored"
            self.assertEqual(F.history_path(), Path.home() / ".local/state/galaxy-buds-seuil/buds4-pro/history.json")
            self.assertEqual(F.alerts_path(), Path.home() / ".local/state/galaxy-buds-seuil/buds4-pro/alerts.json")
        finally:
            if old_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_state
            if old_cfg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_cfg


class TogglesFile(Folder):
    def test_defaults_set_flip_and_persist(self):
        path = self.dir / "features.json"
        t = F.Toggles(path)
        self.assertEqual(t.values, dict(pauseOnRemove=True, lowAlerts=True, showPopup=True))
        self.assertTrue(t.set("lowAlerts", None))
        self.assertTrue(t.set("lowAlerts", None))
        self.assertTrue(t["lowAlerts"])
        self.assertTrue(t.set("showPopup", False))
        self.assertTrue(t.set("showPopup", False), "Repeating a value is fine")
        for name, value in [("showPopup", 0), ("auto", True), ("lowAlerts", "no")]:
            self.assertFalse(t.set(name, value))
        self.assertEqual(F.Toggles(path).values, dict(pauseOnRemove=True, lowAlerts=True, showPopup=False))
        path.write_text('{"pauseOnRemove": "off", "extra": 1, "lowAlerts": false}')
        self.assertEqual(F.Toggles(path).values, dict(pauseOnRemove=True, lowAlerts=False, showPopup=True))

    def test_alert_presets_persist_and_drive_thresholds(self):
        path = self.dir / "features.json"
        t = F.Toggles(path)
        self.assertEqual(t.preset, "standard")
        self.assertFalse(t.set_preset("loud"))
        self.assertTrue(t.set_preset("early"))
        self.assertEqual(F.Toggles(path).preset, "early")
        self.assertEqual(t.values, dict(pauseOnRemove=True, lowAlerts=True, showPopup=True))

        alert_path = self.dir / "alerts.json"
        a = F.LowBattery(alert_path, preset="early")
        self.assertEqual(a.observe(dict(left=28, right=50, case=14, charging=0)),
                         [("left", 28), ("case", 14)])
        self.assertTrue(a.set_preset("low"))
        # Thresholds not in "low" (30/15 ear, 15 case) are cleared cleanly.
        self.assertIsNone(a.alerted["left"])
        self.assertIsNone(a.alerted["case"])
        self.assertEqual(a.observe(dict(left=18, case=12, charging=0)), [])
        self.assertEqual(a.observe(dict(left=15, case=10, charging=0)), [("left", 15), ("case", 10)])
        self.assertFalse(a.set_preset("invalid"))


class Popup(Folder):
    def test_launch_detached_with_json_argument(self):
        script = self.dir / "buds_popup.py"
        script.write_text("")
        calls = []
        data = F.popup_data(dict(left=90, right=None, case=40, charging=0x10, noise=1))
        self.assertEqual(data, dict(left=90, right=None, case=40, charging=16))
        proc = F.launch_popup(data, script, {"WAYLAND_DISPLAY": "wayland-0"},
                              lambda argv, **kw: calls.append((argv, kw)) or "proc")
        self.assertEqual(proc, "proc")
        argv, kw = calls[0]
        self.assertEqual(argv[:3], ["/usr/bin/python3", "-B", str(script)])
        self.assertEqual(json.loads(argv[3]), data)
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(kw[stream], subprocess.DEVNULL)
        self.assertTrue(kw["close_fds"] and kw["start_new_session"])

    def test_no_display_missing_script_or_spawn_error(self):
        script = self.dir / "buds_popup.py"
        boom = lambda *a, **k: (_ for _ in ()).throw(OSError())
        self.assertIsNone(F.launch_popup({}, script, {"DISPLAY": ":0"}, boom))
        script.write_text("")
        self.assertIsNone(F.launch_popup({}, script, {}, boom))
        self.assertIsNone(F.launch_popup({}, script, {"DISPLAY": ":0"}, boom))


class Streaming(unittest.TestCase):
    def test_ignores_notifications_and_records_simultaneous_outputs(self):
        def run(*args):
            if args[-1] == "sinks":
                return '[{"index":4,"name":"buds"}]'
            return json.dumps([
                {"sink": 4, "corked": False, "properties": {"media.role": "event"}},
                {"sink": 4, "corked": False, "properties": {"application.process.id": "10000001"}},
                {"sink": 1, "corked": False, "properties": {"application.process.id": "10000002"}},
                {"sink": 1, "corked": False, "mute": True, "properties": {"application.process.id": "10000003"}},
            ])
        result = F.buds_streaming(run, "buds")
        self.assertEqual(result, F.Playback({10000001}, {10000002}, True))

    def test_only_uncorked_input_on_buds_sink(self):
        sinks = [{"index": 1, "name": "alsa"}, {"index": 4, "name": "bluez_output.X.1"}]
        def runner(inputs):
            return lambda *argv: json.dumps(sinks if argv[-1] == "sinks" else inputs)
        self.assertTrue(F.buds_streaming(runner([{"sink": 4, "corked": False}]), "bluez_output.X.1"))
        self.assertFalse(F.buds_streaming(runner([{"sink": 4, "corked": True}]), "bluez_output.X.1"))
        self.assertFalse(F.buds_streaming(runner([{"sink": 1, "corked": False}]), "bluez_output.X.1"))
        self.assertFalse(F.buds_streaming(runner([{"sink": 4}]), "bluez_output.X.1"))
        self.assertFalse(F.buds_streaming(runner([1, "x"]), "bluez_output.X.1"))
        self.assertFalse(F.buds_streaming(runner([]), "missing"))


class FakeProxy:
    def __init__(self, bus, name):
        self.bus, self.name = bus, name

    def __getattr__(self, method):
        def call(*args, reply_handler, error_handler, **kw):
            self.bus.calls.append((self.name, method, args, kw.get("dbus_interface")))
            answer = self.bus.answers.get((self.name, method))
            if callable(answer):
                answer = answer(*args)
            if isinstance(answer, Exception):
                error_handler(answer)
            else:
                reply_handler(*([] if answer is None else [answer]))
        return call


class FakeBus:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get_object(self, name, path, introspect=True):
        assert introspect is False
        return FakeProxy(self, name)


class FakeDBus:
    BUS_DAEMON_NAME = "org.freedesktop.DBus"
    BUS_DAEMON_PATH = "/org/freedesktop/DBus"
    BUS_DAEMON_IFACE = "org.freedesktop.DBus"
    UInt32 = Byte = String = int
    String = str

    @staticmethod
    def Dictionary(value, signature):
        return dict(value)

    @staticmethod
    def Array(value, signature):
        return list(value)


class Bus(unittest.TestCase):
    def test_never_pause_a_mirrored_phone_or_another_output(self):
        daemon = "org.freedesktop.DBus"
        a, b = F.PLAYER_PREFIX + "a", F.PLAYER_PREFIX + "b"
        for other in (b, F.PLAYER_PREFIX + "ZorinConnect.phone", F.PLAYER_PREFIX + "playerctld"):
            bus = FakeBus({
                (daemon, "ListNames"): [a, other],
                (daemon, "GetConnectionUnixProcessID"): lambda name: 42 if name == a else 43,
                (a, "Get"): "Playing", (other, "Get"): "Playing",
            })
            F.pause_players(bus, FakeDBus, F.Playback({42}, {43}, True), lambda: True)
            self.assertEqual([name for name, op, *_ in bus.calls if op == "Pause"], [a])
            if other != b:
                self.assertFalse(any(name == other for name, op, *_ in bus.calls))
            bus.calls.clear()
            F.pause_players(bus, FakeDBus, F.Playback({42}, {43}, True), lambda: False)
            self.assertFalse(any(op == "Pause" for name, op, *_ in bus.calls))

    def test_pause_only_playing_players(self):
        bus = FakeBus({
            ("org.freedesktop.DBus", "ListNames"): ["org.mpris.MediaPlayer2.a", ":1.4",
                                                    "org.mpris.MediaPlayer2.b", "org.other"],
            ("org.mpris.MediaPlayer2.a", "Get"): "Playing",
            ("org.mpris.MediaPlayer2.b", "Get"): "Paused",
            ("org.freedesktop.DBus", "GetConnectionUnixProcessID"): 42,
        })
        F.pause_players(bus, FakeDBus, F.Playback({42}, set(), False), lambda: True)
        pauses = [c for c in bus.calls if c[1] in ("Pause", "PlayPause", "Stop")]
        self.assertEqual(pauses, [("org.mpris.MediaPlayer2.a", "Pause", (), F.PLAYER_IFACE)])

    def test_notify_reports_id_or_zero(self):
        got = []
        bus = FakeBus({(F.NOTIFY_NAME, "Notify"): 42})
        F.notify(bus, FakeDBus, "S", "B", 7, got.append)
        name, method, args, iface = bus.calls[0]
        self.assertEqual((name, method, iface), (F.NOTIFY_NAME, "Notify", F.NOTIFY_NAME))
        self.assertEqual(args[:5], ("Galaxy Buds", 7, "audio-headphones", "S", "B"))
        bus.answers[(F.NOTIFY_NAME, "Notify")] = RuntimeError()
        F.notify(bus, FakeDBus, "S", "B", 0, got.append)
        self.assertEqual(got, [42, 0])


if __name__ == "__main__":
    unittest.main()
