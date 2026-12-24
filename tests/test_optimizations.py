# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for topbar performance optimizations."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "galaxy-buds@seuil.local"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bridge
import buds4pro
import buds_history as bh
import buds_target
import phone_center


class ConfigCacheTest(unittest.TestCase):
    def test_caches_unchanged_config_and_returns_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text('adapter = "hci0"\nbuds_mac = "02:11:22:33:44:55"\n', encoding="utf-8")
            time.sleep(0.07)  # older than _RACY_NS (mtime and ctime)
            with patch.object(buds_target.tomllib, "loads", wraps=buds_target.tomllib.loads) as loads:
                first, sig1 = buds_target.read_config(cfg)
                self.assertEqual(loads.call_count, 1)
                first["adapter"] = "mutated"
                second, sig2 = buds_target.read_config(cfg)
                self.assertEqual(loads.call_count, 1)
                self.assertEqual(sig1, sig2)
                self.assertEqual(second["adapter"], "hci0")
                cfg.write_text('adapter = "hci1"\nbuds_mac = "02:11:22:33:44:55"\n', encoding="utf-8")
                time.sleep(0.07)
                third, sig3 = buds_target.read_config(cfg)
                self.assertEqual(loads.call_count, 2)
                self.assertNotEqual(sig1, sig3)
                self.assertEqual(third["adapter"], "hci1")


class BridgeSnapshotOptimizationTest(unittest.TestCase):
    def _controller(self):
        c = bridge.Controller.__new__(bridge.Controller)
        c.closed = c.again = False
        c.target_generation = 1
        c.buds = "bluez_output.02_11_22_33_44_55.1"
        c.speaker = "built-in"
        c.selected = "buds"
        c.busy = ""
        c.link_seen = True
        c.auto = {"auto": False, "phone": "Off", "canRetry": False, "installed": False}
        c.binding = {"bound": False, "config": None, "idle": True, "hasMac": False}
        c.link = Mock(generation=1, status="ready", connected=True, pending=None)
        c.emit, c._bind, c._connection = Mock(), Mock(), Mock()
        return c

    def test_audio_event_with_unchanged_outputs_skips_bluez_query(self):
        c = self._controller()
        outputs = (c.buds, c.speaker, c.selected)
        c._snapshot((outputs, dict(c.auto), True, dict(c.binding)), 1, full=False)
        c.link.query.assert_not_called()
        c.emit.assert_not_called()
        c._bind.assert_not_called()

    def test_full_refresh_still_queries_bluez_and_emits(self):
        c = self._controller()
        c.sink_seen = True
        outputs = (c.buds, c.speaker, c.selected)
        c._snapshot((outputs, dict(c.auto), True, dict(c.binding)), 1, full=True)
        c.link.query.assert_called_once()
        c.emit.assert_called_once()

    def test_audio_event_with_changed_output_queries_bluez(self):
        c = self._controller()
        c.sink_seen = True
        outputs = (None, c.speaker, "speaker")
        c._snapshot((outputs, dict(c.auto), True, dict(c.binding)), 1, full=False)
        c.link.query.assert_called_once()
        c.emit.assert_called_once()

    def _refresh(self, c, meanwhile=None, fields=None):
        """One refresh through the systemctl fallback, with `meanwhile` during the reading."""
        c._query_systemd_dbus = lambda: None
        c.timer = 0
        c.refreshing = False
        c.schedule = Mock()
        c._snapshot = Mock()

        def background(work, done):
            result = work()
            if meanwhile:
                meanwhile()
            done(result)

        with patch.object(bridge, "background", side_effect=background), \
                patch.object(bridge, "snapshot", return_value=("data",)), \
                patch.object(bridge, "_read_systemd_subprocess", return_value=fields) as read:
            c._refresh()
        return read.call_count

    def test_service_change_during_the_fallback_reading_is_read_again(self):
        c = self._controller()
        c._full_refresh, c._systemd_dirty, c._service_fields = False, True, None
        fields = {"LoadState": "loaded"}
        self.assertEqual(self._refresh(c, c._systemd_changed, fields), 1)
        self.assertTrue(c._systemd_dirty)
        self.assertEqual(self._refresh(c, None, fields), 1)
        self.assertFalse(c._systemd_dirty)
        self.assertEqual(self._refresh(c, None, fields), 0)

    def test_empty_fallback_reading_is_not_kept(self):
        c = self._controller()
        c._full_refresh, c._systemd_dirty, c._service_fields = False, True, None
        self._refresh(c, None, {})
        self.assertIsNone(c._service_fields)
        self.assertTrue(c._systemd_dirty)

    def test_snapshot_with_cached_service_skips_systemctl(self):
        calls = []

        def fake_run(*args):
            calls.append(args)
            if args == ("pactl", "-f", "json", "list", "sinks"):
                return "[]"
            if args == ("pactl", "get-default-sink"):
                return ""
            raise AssertionError(f"unexpected subprocess: {args}")

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text('adapter = "hci0"\n', encoding="utf-8")
            with patch.object(bridge, "run", side_effect=fake_run):
                _, auto, known, _ = bridge.snapshot(
                    None, config=cfg,
                    service={"LoadState": "loaded", "UnitFileState": "disabled",
                             "ActiveState": "inactive", "StatusText": ""})
        self.assertTrue(known)
        self.assertFalse(auto["auto"])
        self.assertEqual(len(calls), 2)


class PacketCacheTest(unittest.TestCase):
    def test_caches_packet_check_until_refresh(self):
        with patch.object(phone_center, "is_packet_installed", return_value=False) as check:
            pc = phone_center.PhoneCenter(lambda: None, lambda _m: None)
            self.assertEqual(check.call_count, 1)
            self.assertFalse(pc._build_state()["packet"])
            self.assertFalse(pc._build_state()["packet"])
            self.assertEqual(check.call_count, 1)
            check.return_value = True
            pc.refresh()
            self.assertEqual(check.call_count, 2)
            self.assertTrue(pc.state["packet"])
            pc.stop()


class FrameResyncTest(unittest.TestCase):
    def test_resync_finds_valid_frame_after_noisy_som(self):
        payload = bytes([0x01, 0x02, 0x03])
        frame = buds4pro.encode(0x77, payload)
        # Noisy SOM claiming a huge frame length, followed by stray SOMs, then the real frame.
        noise = b"\xfd\xff\x03" + b"x" * 200 + b"\xfd\x00\x00" + b"y" * 50
        frames = list(buds4pro.Frames().feed(noise + frame))
        self.assertEqual(frames, [(0x77, payload)])


class HistoryModelCacheTest(unittest.TestCase):
    def test_model_caches_times_and_supports_legacy_3_tuple(self):
        rows = [
            {"time": 100, "left": 80, "right": 80, "case": 50, "charging": 0},
            {"time": 200, "left": 75, "right": 75, "case": 50, "charging": 0},
            {"time": 400, "left": 60, "right": 60, "case": 50, "charging": 0},
        ]
        model = bh.build_model(rows, 500)
        self.assertEqual(model.times, (100.0, 200.0, 400.0))
        self.assertEqual(bh.nearest_reading(model, 149).left, 80)
        self.assertEqual(bh.nearest_reading(model, 151).left, 75)
        legacy = bh.Model(model.rows, 0, 900)
        self.assertEqual(bh.nearest_reading(legacy, 390).left, 60)


if __name__ == "__main__":
    unittest.main()
