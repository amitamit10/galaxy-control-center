# SPDX-License-Identifier: GPL-3.0-or-later
"""BlueZ Battery1 fallback, capped settings-channel retries and fixed-code diagnostics.

Private D-Bus session standing in for the system bus, fake BlueZ, simulated pactl and a
socketpair for the earbuds. Nothing reaches real Bluetooth, audio, players or services.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from test_protocol import ADDRESS, CAPTURE
from test_bridge import Adapter, ProfileManager, OUTPUT
from test_buds_target import PRO_NAME, expect_handshake, fakes
from test_buds_bridge import Notifications
from buds2 import A2DP, SPP, Settings, encode
import bluetooth_link
from bluetooth_link import BATTERY, DEVICE, battery_level, issue
import buds_features

OBJECTS = "org.freedesktop.DBus.ObjectManager"


def status(left=100, right=100, place=0x11, case=51, charging=0):
    return encode(0x60, [10, left, right, 1, 1, place, case, charging])


def Device(bus, directory, manager):
    """The synthetic paired Galaxy Buds4 Pro, with Battery1; the settings channel refused."""
    return fakes().Device(bus, ADDRESS, PRO_NAME, directory / "connected", manager, spp="fail")


class Other(dbus.service.Object):
    """A different Bluetooth device that also reports a battery: never ours."""

    @dbus.service.signal(dbus.PROPERTIES_IFACE, signature="sa{sv}as")
    def PropertiesChanged(self, iface, changed, invalid):
        pass


PACTL = """#!/usr/bin/python3
import sys, os, json, signal
from pathlib import Path
home=Path.home()
opts=sys.argv[1:]
sinks=[{"index":1,"name":"built-in","active_port":"analog-output-speaker","properties":{"device.api":"alsa"}}]
if (home/"connected").exists():
    sinks.append({"index":5,"name":os.environ["TEST_SINK"]})
if opts==['subscribe']:signal.pause()
elif (home/"pactlfail").exists():sys.exit(1)
elif opts==['-f','json','list','sinks']:print(json.dumps(sinks))
elif opts==['get-default-sink']:print((home/"sink").read_text())
elif opts[0]=='set-default-sink':(home/"sink").write_text(opts[1])
else:sys.exit(2)
"""

SYSTEMCTL = """#!/usr/bin/python3
import sys
args=sys.argv[1:]
if args[:2]==['--user','show']:
    print("LoadState=loaded");print("UnitFileState=disabled");print("ActiveState=inactive")
else:sys.exit(2)
"""


def scenario(directory):
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    bus.request_name("org.bluez", dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
    bus.request_name("org.freedesktop.Notifications", dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
    notes = Notifications(bus)
    Adapter(bus, "/org/bluez/hci0")
    manager = ProfileManager(bus)
    device = Device(bus, directory, manager)
    other = Other(bus, "/org/bluez/hci0/dev_02_99_88_77_66_55")
    config = directory / ".config/seuil"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f'buds_mac="{ADDRESS}"\n')
    for name, text in (("pactl", PACTL), ("systemctl", SYSTEMCTL)):
        (directory / name).write_text(text)
        (directory / name).chmod(0o700)
    (directory / "sink").write_text("built-in")
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK=OUTPUT,
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("test_buds_target.py")),
                             "--bridge", "--shell"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)
    state, events, logs = {}, [], bytearray()
    data = bytearray()
    history = buds_features.history_path()

    def pump():
        GLib.MainContext.default().iteration(False)
        if device.error:
            raise device.error
        assert proc.poll() is None, "Bridge exited early"
        data.extend(proc.stdout.read() or b"")
        logs.extend(proc.stderr.read() or b"")
        while b"\n" in data:
            line, _, rest = data.partition(b"\n")
            data[:] = rest
            message = json.loads(line)
            if "event" in message:
                events.append(message)
            else:
                state.clear()
                state.update(message)

    def wait_for(predicate, duration=6):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            pump()
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError((state, events, device.attempts, bytes(logs), notes.sent,
                              history.read_text() if history.exists() else None))

    def idle(seconds):
        until = time.monotonic() + seconds
        wait_for(lambda: time.monotonic() >= until, seconds + 1)

    def action(key, value=None):
        proc.stdin.write((json.dumps({"action": key, "value": value}) + "\n").encode())
        proc.stdin.flush()

    def spp_attempts():
        return device.attempts.count(SPP)

    def rows():
        return buds_features.read_history(history)

    def battery_only(level):
        """Only the combined level: no per-part, charging, wear or controls from it."""
        return (state.get("budsBattery") == level and state["left"] is None
                and state["right"] is None and state["case"] is None and not state["charging"]
                and not state["ready"] and state["wearL"] == "unknown"
                and state["wearR"] == "unknown" and state["holdL"] is None
                and state["noise"] is None and state["edgeVolume"] is None)

    try:
        wait_for(lambda: state.get("paired") is True and "budsBattery" in state)
        assert state["budsBattery"] is None and not state["linked"]

        # Connected to this laptop, Battery1 at a genuine 0 %, the settings channel refused.
        device.battery = 0
        action("connect")
        wait_for(lambda: state["connected"] and state["output"] == "buds")
        wait_for(lambda: battery_only(0))

        # Retries are capped for this connection, and each failure is a fixed category.
        wait_for(lambda: spp_attempts() == bluetooth_link.MAX_DIALS, 8)
        idle(2.5)
        assert spp_attempts() == bluetooth_link.MAX_DIALS, device.attempts
        text = logs.decode()
        assert text.count("galaxy-buds: settings channel connect:NotAvailable") == 1, text
        assert ADDRESS not in text and "br-connection" not in text, text
        for _ in range(3):
            action("refresh")          # Periodic/pactl refreshes never restart the loop.
        idle(.6)
        assert spp_attempts() == bluetooth_link.MAX_DIALS, device.attempts

        # The connection card carries the combined level while it applies.
        wait_for(lambda: events)
        assert events[0] == dict(event="connected", left=None, right=None, case=None,
                                 charging=0, budsBattery=0), events

        # History: a combined row (0 % is a reading), never as a side or charging.
        wait_for(lambda: history.exists() and rows())
        assert [r | {"time": 0} for r in rows()] == [dict(
            time=0, left=None, right=None, case=None, charging=0, budsBattery=0)], rows()
        # Low battery once, as "Buds", only from the combined level.
        wait_for(lambda: notes.sent)
        assert notes.sent == [(0, "Galaxy Buds4 Pro battery low", "Buds 0%")], notes.sent
        # Without the settings channel no "offline" row appears on each refresh.
        for _ in range(3):
            action("refresh")
            idle(.3)
        assert len(rows()) == 1, rows()

        # Battery1 changes, invalidation, removal and addition follow without stale values.
        device.set_battery(57)
        wait_for(lambda: battery_only(57))
        other.PropertiesChanged(BATTERY, {"Percentage": dbus.Byte(5)}, [])
        idle(.3)
        assert state["budsBattery"] == 57, "Another device's battery"
        assert len(rows()) == 1, "A change inside the interval waits"
        device.invalidate_battery()
        wait_for(lambda: state["budsBattery"] is None)
        assert rows()[-1] | {"time": 0} == dict(time=0, left=None, right=None, case=None,
                                                charging=0), "End of readings, without the key"
        device.set_battery(56)
        wait_for(lambda: state["budsBattery"] == 56)
        assert rows()[-1].get("budsBattery") == 56, "Readings back: logged at once"
        device.remove_battery()
        wait_for(lambda: state["budsBattery"] is None)
        device.add_battery(55)
        wait_for(lambda: battery_only(55))
        assert [r.get("budsBattery") for r in rows()] == [0, None, 56, None, 55], rows()
        assert len(notes.sent) == 1, notes.sent
        # Recharged (57) and down again: a new cycle, one alert at the next level only.
        device.set_battery(9)
        wait_for(lambda: len(notes.sent) == 2)
        assert notes.sent[1][2] == "Buds 9%", notes.sent
        device.set_battery(8)
        wait_for(lambda: state["budsBattery"] == 8)

        # A failed pactl reading keeps the outputs and does not drop or redial anything.
        (directory / "pactlfail").touch()
        action("refresh")
        idle(.6)
        assert state["connected"] and state["output"] == "buds" and state["budsBattery"] == 8
        (directory / "pactlfail").unlink()

        # Explicit Retry: a new set of attempts; the socket arrives, real data wins.
        device.spp = "ok"
        before = spp_attempts()
        action("profile")
        wait_for(lambda: device.earbud is not None)
        assert spp_attempts() == before + 1
        expect_handshake(device.earbud, wait_for)
        # Only the status update (0x60), no extended status (0x61): levels still show,
        # and the switch of source is logged at once, inside the rate limit.
        device.earbud.sendall(status(left=8, right=9, case=40))
        wait_for(lambda: state["left"] == 8 and state["right"] == 9)
        assert state["budsBattery"] is None and not state["ready"], state
        assert state["noise"] is None and state["holdL"] is None, "No controls without 0x61"
        wait_for(lambda: rows()[-1]["left"] == 8)
        assert rows()[-1] | {"time": 0} == dict(time=0, left=8, right=9, case=40, charging=0)
        idle(.3)
        assert len(notes.sent) == 2, "Handover repeated the 10 % alert"
        device.earbud.sendall(status(left=81, right=79, case=40))
        wait_for(lambda: state["left"] == 81 and state["right"] == 79)

        # A failed pactl reading now must not close the live settings link.
        earbud = device.earbud
        (directory / "pactlfail").touch()
        action("refresh")
        idle(.6)
        try:
            assert earbud.recv(16) != b"", "Settings link closed by a failed audio reading"
        except BlockingIOError:
            pass
        assert state["left"] == 81
        (directory / "pactlfail").unlink()

        # Both earbud levels unknown on a live link: back to the combined fallback.
        device.earbud.sendall(status(left=0, right=0, place=0x00, case=0))
        wait_for(lambda: state["left"] is None and state["budsBattery"] == 8)
        device.earbud.sendall(CAPTURE)
        wait_for(lambda: state["ready"] and state["left"] == 100)
        assert state["budsBattery"] is None

        # Disconnection: nothing stale is left, the settings link closes.
        action("disconnect")
        wait_for(lambda: not state["connected"] and not state["linked"] and not state["busy"])
        assert state["budsBattery"] is None and state["left"] is None
        rows = buds_features.read_history(history)
        assert rows[-1]["left"] is None and rows[-1]["right"] is None

        # A silent BlueZ (success, but no socket): its own fixed category, still capped.
        device.spp = "silent"
        before = spp_attempts()
        device.battery = 64
        action("connect")
        wait_for(lambda: state["connected"] and state["budsBattery"] == 64)
        wait_for(lambda: spp_attempts() == before + bluetooth_link.MAX_DIALS, 8)
        idle(2.5)
        assert spp_attempts() == before + bluetooth_link.MAX_DIALS, "Cap resets per connection"
        assert "galaxy-buds: settings channel connect:NoSocket" in logs.decode()

        # BlueZ restarts: no stale level while it is gone, the new one is read afterwards.
        bus.release_name("org.bluez")
        wait_for(lambda: state["budsBattery"] is None and not state["linked"])
        device.battery = 63
        bus.request_name("org.bluez", dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
        wait_for(lambda: state["budsBattery"] == 63 and state["linked"], 8)
        text = logs.decode()
        assert ADDRESS not in text and ADDRESS.replace(":", "_") not in text, text
        assert all(line.startswith("galaxy-buds: settings channel ")
                   for line in text.splitlines()), text
    finally:
        proc.stdin.close()
        until = time.monotonic() + 3
        while proc.poll() is None and time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.stderr.close()
        assert proc.wait() == 0
        if device.earbud:
            device.earbud.close()


class Helpers(unittest.TestCase):
    def test_battery_level_keeps_zero_and_rejects_the_rest(self):
        self.assertEqual(battery_level(dbus.Byte(0)), 0)
        self.assertEqual(battery_level(dbus.Byte(100)), 100)
        self.assertEqual(battery_level(42), 42)
        for value in (None, dbus.Byte(101), -1, True, dbus.Boolean(True), "50", 50.0):
            self.assertIsNone(battery_level(value), value)

    def test_issue_is_a_fixed_category(self):
        def error(name, text="device 02:11:22:33:44:55 said no"):
            return dbus.DBusException(text, name=name)
        self.assertEqual(issue("connect", error("org.bluez.Error.AlreadyConnected")),
                         "connect:AlreadyConnected")
        self.assertEqual(issue("connect", error("org.bluez.Error.NotAvailable")),
                         "connect:NotAvailable")
        self.assertEqual(issue("connect", error("org.freedesktop.DBus.Error.NoReply")),
                         "connect:Timeout")
        self.assertEqual(issue("register", error("org.bluez.Error.Made.Up")), "register:unknown")
        self.assertEqual(issue("register", error("com.example.Error.Failed")), "register:unknown")
        self.assertEqual(issue("connect", dbus.DBusException("no name")), "connect:unknown")
        self.assertEqual(issue("connect"), "connect:unknown")
        self.assertEqual(issue("connect", "NoSocket"), "connect:NoSocket")

    def test_popup_payload(self):
        values = Settings().values
        self.assertEqual(buds_features.popup_data(values),
                         dict(left=None, right=None, case=None, charging=0))
        self.assertEqual(buds_features.popup_data(values, 0),
                         dict(left=None, right=None, case=None, charging=0, budsBattery=0))
        detailed = dict(values, left=80, right=None, case=None, charging=4)
        self.assertEqual(buds_features.popup_data(detailed, 70),
                         dict(left=80, right=None, case=None, charging=4),
                         "A real earbud level wins over the combined one")
        for bad in (101, -1, True, "70"):
            self.assertNotIn("budsBattery", buds_features.popup_data(values, bad))


class CombinedHistory(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "history.json"

    def tearDown(self):
        self.folder.cleanup()

    def test_rows_sources_and_offline(self):
        h = buds_features.History(self.path)
        none = dict(left=None, right=None, case=None, charging=0)
        self.assertFalse(h.observe(1, {}, now=1000))
        self.assertFalse(h.observe(1, {}, now=1000, combined=None))
        self.assertTrue(h.observe(1, {}, now=1000, combined=0), "0 % is a reading")
        self.assertEqual(h.entries[-1], dict(none, time=1000, budsBattery=0))
        self.assertFalse(h.observe(1, {}, now=1060, combined=0), "Unchanged")
        self.assertFalse(h.observe(1, {}, now=1100, combined=5), "Within the interval")
        self.assertTrue(h.observe(1, {}, now=1000 + buds_features.HISTORY_INTERVAL, combined=5))
        # Source switch inside the interval: logged at once, without the key.
        detailed = dict(left=80, right=None, case=None, charging=0x10)
        self.assertTrue(h.observe(1, detailed, now=1310, combined=40))
        self.assertEqual(h.entries[-1], dict(detailed, time=1310), "A real side wins")
        self.assertTrue(h.observe(1, {}, now=1320, combined=41), "And back again")
        self.assertNotIn("left", {k for k, v in h.entries[-1].items() if v is not None})
        self.assertEqual(h.entries[-1]["charging"], 0, "Never fake charging")
        # Case only from the settings channel: kept, with the combined level beside it.
        self.assertTrue(h.observe(1, dict(case=30, charging=1), now=1330, combined=41))
        self.assertEqual(h.entries[-1], dict(time=1330, left=None, right=None, case=30,
                                             charging=1, budsBattery=41))
        count = len(h.entries)
        for bad in (101, -1, True, "50", 50.0):
            self.assertFalse(h.observe(1, {}, now=1340, combined=bad), bad)
        self.assertEqual(len(h.entries), count)
        self.assertTrue(h.offline(now=1400))
        self.assertEqual(h.entries[-1], dict(none, time=1400), "End row has no key")
        self.assertFalse(h.offline(now=1410), "Only one end row while nothing is read")
        self.assertFalse(h.offline(now=1420))
        self.assertEqual(len(h.entries), count + 1)
        self.assertTrue(h.observe(None, {}, now=1430, combined=41), "Back: logged at once")

    def test_read_history_keeps_only_valid_combined(self):
        self.path.write_text(json.dumps([
            dict(time=1, left=None, right=None, case=None, charging=0, budsBattery=0),
            dict(time=2, left=50, right=None, case=None, charging=0, budsBattery=40),
            dict(time=3, left=None, right=None, case=None, charging=0, budsBattery=101),
            dict(time=4, left=None, right=None, case=None, charging=0, budsBattery=True),
            dict(time=5, left=None, right=None, case=20, charging=0),
        ]))
        rows = buds_features.read_history(self.path)
        self.assertEqual(rows[0]["budsBattery"], 0)
        self.assertEqual(["budsBattery" in r for r in rows], [True, False, False, False, False])


class CombinedAlerts(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "alerts.json"

    def tearDown(self):
        self.folder.cleanup()

    def test_once_per_threshold_and_toggle(self):
        a = buds_features.LowBattery(self.path)
        self.assertEqual(a.observe(dict(buds=30)), [])
        self.assertEqual(a.observe(dict(buds=19)), [("buds", 19)])
        self.assertEqual(a.observe(dict(buds=18)), [])
        self.assertEqual(a.observe(dict(buds=9)), [("buds", 9)])
        self.assertEqual(a.observe(dict(buds=0)), [])
        self.assertEqual(buds_features.alert_text([("buds", 9)]),
                         ("Galaxy Buds4 Pro battery low", "Buds 9%"))
        off = buds_features.LowBattery(Path(self.folder.name) / "off.json")
        self.assertEqual(off.observe(dict(buds=5), enabled=False), [])
        self.assertEqual(buds_features.LowBattery(self.path).alerted["buds"], 10, "Persisted")

    def test_no_repeat_when_the_source_changes(self):
        a = buds_features.LowBattery(self.path)
        self.assertEqual(a.observe(dict(buds=19)), [("buds", 19)])
        self.assertEqual(a.observe(dict(left=18, right=19, case=None, charging=0)), [])
        self.assertEqual(a.observe(dict(left=9, right=15, charging=0)), [("left", 9)])
        self.assertEqual(a.observe(dict(buds=8)), [], "Already alerted at 10 by an earbud")
        # Charging an earbud starts a new cycle for the combined level too.
        self.assertEqual(a.observe(dict(left=9, right=15, charging=0x14)), [])
        self.assertEqual(a.observe(dict(buds=18)), [("buds", 18)])
        # A combined reading well above the last alert re-arms both earbuds.
        self.assertEqual(a.observe(dict(buds=60)), [])
        self.assertEqual(a.observe(dict(left=19, right=40, charging=0)), [("left", 19)])


class Combined(unittest.TestCase):
    """bridge.Controller._combined and _live without a bus."""

    def controller(self, connected=True, battery=50, fd=None, **values):
        import bridge as real
        c = real.Controller.__new__(real.Controller)
        settings = Settings()
        settings.values.update(values)
        c.link = type("Link", (), dict(connected=connected, battery=battery, fd=fd,
                                       settings=settings))()
        return c

    def test_only_while_connected_and_without_earbud_levels(self):
        self.assertEqual(self.controller()._combined(), 50)
        self.assertEqual(self.controller(battery=0)._combined(), 0)
        self.assertIsNone(self.controller(connected=False)._combined())
        self.assertIsNone(self.controller(battery=None)._combined())
        self.assertIsNone(self.controller(left=70)._combined())
        self.assertIsNone(self.controller(right=0)._combined())
        self.assertEqual(self.controller(case=40)._combined(), 50, "Case alone is not L/R")

    def test_live_status_without_extended_status(self):
        self.assertTrue(self.controller(fd=7, left=80)._live())
        self.assertFalse(self.controller(fd=None, left=80)._live())
        self.assertFalse(self.controller(fd=7)._live())


class BatteryIntegration(unittest.TestCase):
    def test_battery1_fallback_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="buds-battery-e2e-") as folder:
            subprocess.run(["dbus-run-session", "--", sys.executable, "-B", __file__,
                            "--private", folder],
                           env={"PATH": "/usr/bin:/bin", "HOME": folder}, check=True, timeout=90)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        scenario(Path(sys.argv[2]))
    else:
        unittest.main()
