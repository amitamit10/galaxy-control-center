# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end feature test: private bus, fake BlueZ/MPRIS/notifications, socketpair earbuds.

Nothing reaches real players, notifications, earbuds, audio or services. The controller
runs with the synthetic protocol double (test_buds_target.install_protocol_double): this
keeps the isolated coverage of pop-up, pause, alert and history rules, including the
legacy gesture controls the double still offers. The target is the synthetic paired
Galaxy Buds4 Pro, found through the fake BlueZ ObjectManager.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from test_protocol import ADDRESS, CAPTURE, ROOT
from test_bridge import Adapter, Device, ProfileManager, OUTPUT
from test_buds_target import expect_handshake
from buds2 import encode
import buds_features

PLAYER = "org.mpris.MediaPlayer2.fake"


class Player(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, "/org/mpris/MediaPlayer2")
        self.pauses = []

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
    def Get(self, iface, prop):
        assert (iface, prop) == ("org.mpris.MediaPlayer2.Player", "PlaybackStatus")
        return "Playing"

    @dbus.service.method("org.mpris.MediaPlayer2.Player", in_signature="", out_signature="")
    def Pause(self):
        self.pauses.append(time.monotonic())

    @dbus.service.method("org.mpris.MediaPlayer2.Player", in_signature="", out_signature="")
    def PlayPause(self):
        raise AssertionError("Only Pause is allowed")


class Notifications(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, "/org/freedesktop/Notifications")
        self.sent = []
        self.refused = []
        self.failures = 0

    @dbus.service.method("org.freedesktop.Notifications", in_signature="susssasa{sv}i",
                         out_signature="u")
    def Notify(self, app, replaces, icon, summary, body, actions, hints, timeout):
        if self.failures:
            self.failures -= 1
            self.refused.append(str(body))
            raise dbus.DBusException("Notification service unavailable")
        self.sent.append((int(replaces), str(summary), str(body)))
        return dbus.UInt32(len(self.sent))


PACTL = """#!/usr/bin/python3
import sys, os, json, signal
from pathlib import Path
home=Path.home()
opts=sys.argv[1:]
sinks=[{"index":1,"name":"built-in","active_port":"analog-output-speaker","properties":{"device.api":"alsa"}}]
if (home/"connected").exists() and not (home/"nosink").exists():
    sinks.append({"index":5,"name":os.environ["TEST_SINK"]})
if opts==['subscribe']:signal.pause()
elif opts==['-f','json','list','sinks']:print(json.dumps(sinks))
elif opts==['-f','json','list','sink-inputs']:print(json.dumps([{"index":9,"sink":5,"corked":False}]))
elif opts==['get-default-sink']:print((home/"sink").read_text())
elif opts[0]=='set-default-sink':(home/"sink").write_text(opts[1])
else:sys.exit(2)
"""

SYSTEMCTL = """#!/usr/bin/python3
import sys
args=sys.argv[1:]
if args[:2]==['--user','show']:
    print("LoadState=loaded");print("UnitFileState=enabled");print("ActiveState=inactive")
else:sys.exit(2)
"""


def status(left=100, right=100, place=0x11, case=51, charging=0):
    return encode(0x60, [10, left, right, 1, 1, place, case, charging])


def scenario(directory):
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    names = [dbus.service.BusName(n, bus, do_not_queue=True)
             for n in ("org.bluez", PLAYER, "org.freedesktop.Notifications")]
    Adapter(bus, "/org/bluez/hci0")
    manager = ProfileManager(bus)
    device = Device(bus, directory, manager)
    player = Player(bus)
    notes = Notifications(bus)
    config = directory / ".config/seuil"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f'buds_mac="{ADDRESS}"\n')
    for name, text in (("pactl", PACTL), ("systemctl", SYSTEMCTL)):
        (directory / name).write_text(text)
        (directory / name).chmod(0o700)
    (directory / "sink").write_text("built-in")
    popups = directory / "popups.jsonl"
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK=OUTPUT,
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("test_buds_target.py")),
                             "--bridge", "--popups", str(popups)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    state = {}
    data = bytearray()

    def wait_for(predicate, duration=5):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            assert proc.poll() is None, "Bridge exited early"
            data.extend(proc.stdout.read() or b"")
            while b"\n" in data:
                line, _, rest = data.partition(b"\n")
                data[:] = rest
                state.update(json.loads(line))
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError((state, player.pauses, notes.sent))

    def idle(seconds):
        until = time.monotonic() + seconds
        wait_for(lambda: time.monotonic() >= until, seconds + 1)

    def action(key, value=None):
        proc.stdin.write((json.dumps({"action": key, "value": value}) + "\n").encode())
        proc.stdin.flush()

    def command(key, value, frame, ack):
        action(key, value)
        buf = bytearray()
        def received():
            try:
                buf.extend(device.earbud.recv(128))
            except BlockingIOError:
                pass
            return len(buf) >= len(frame) and state.get("busy") == key
        wait_for(received)
        assert bytes(buf) == frame, (buf, frame)
        assert state[key] != value, "State changed without a reply"
        device.earbud.sendall(ack)
        wait_for(lambda: not state["busy"] and state[key] == value)

    def popup_lines():
        return popups.read_text().splitlines() if popups.exists() else []

    try:
        wait_for(lambda: state.get("paired") is True and "pauseOnRemove" in state)
        assert (state["pauseOnRemove"], state["lowAlerts"], state["showPopup"]) == (True, True, True)
        assert state["wearL"] == "unknown" and state["holdL"] is None and state["edgeVolume"] is None
        assert [v for v, _ in state["holdOptions"]] == ["noise", "assistant", "volume", "spotify"]
        action("connect")
        wait_for(lambda: device.earbud is not None and state["output"] == "buds")
        expect_handshake(device.earbud, wait_for)
        device.earbud.sendall(CAPTURE)
        wait_for(lambda: state["ready"] and state["wearL"] == "wearing")
        wait_for(lambda: popup_lines())
        assert json.loads(popup_lines()[0]) == dict(left=100, right=100, case=51, charging=0)
        assert (state["holdL"], state["holdR"], state["edgeVolume"]) == ("noise", "noise", True)

        command("holdL", "volume", encode(0x92, [3, 2]), encode(0x42, [0x92, 3, 2]))
        command("holdR", "spotify", encode(0x92, [3, 4]), encode(0x42, [0x92, 3, 4]))
        command("edgeVolume", False, encode(0x95, [0]), encode(0x42, [0x95, 0]))
        # The capture has touch off: hold actions above were still applied. The separate
        # touch-and-hold switch keeps touch off and every other gesture as it was.
        assert state["touch"] == 0 and state["holdGesture"] is True
        command("holdGesture", False, encode(0x90, [0, 1, 1, 1, 0, 1, 1]),
                encode(0x42, [0x90, 0, 1, 1, 1, 0, 1, 1]))
        assert state["touch"] == 0

        # Both hold actions set elsewhere to codes the panel doesn't offer: shown as
        # "other" (not hidden), and changing one side keeps the other side's raw code.
        custom = bytearray(CAPTURE[4:-3])
        custom[11] = 0x56
        device.earbud.sendall(encode(0x61, custom))
        wait_for(lambda: (state["holdL"], state["holdR"]) == ("other", "other"))
        assert "other" not in [v for v, _ in state["holdOptions"]]
        command("holdL", "volume", encode(0x92, [3, 6]), encode(0x42, [0x92, 3, 6]))
        assert state["holdR"] == "other"
        device.earbud.sendall(CAPTURE)
        wait_for(lambda: state["holdL"] == "noise")

        action("lowAlerts")
        wait_for(lambda: state["lowAlerts"] is False)
        action("lowAlerts")
        wait_for(lambda: state["lowAlerts"] is True)
        action("showPopup", False)
        wait_for(lambda: state["showPopup"] is False)
        action("showPopup", True)
        wait_for(lambda: state["showPopup"] is True)
        saved = json.loads((directory / ".config/galaxy-buds-seuil/features.json").read_text())
        assert saved == dict(pauseOnRemove=True, lowAlerts=True, showPopup=True,
                             lowAlertPreset="standard")

        # Adjusting an earbud: back in the ear inside the debounce window.
        device.earbud.sendall(status(place=0x21))
        wait_for(lambda: state["wearL"] == "idle")
        idle(.3)
        device.earbud.sendall(status(place=0x11))
        wait_for(lambda: state["wearL"] == "wearing")
        idle(2)
        assert not player.pauses, "Flicker paused playback"

        # Genuine removal of the left earbud.
        removed = time.monotonic()
        device.earbud.sendall(status(place=0x21))
        wait_for(lambda: player.pauses, 5)
        assert player.pauses[0] - removed >= 1.4, "Not debounced"
        idle(1)
        assert len(player.pauses) == 1

        # An earbud off the link reports 0%: that is no reading, never an alert.
        device.earbud.sendall(status(right=0, place=0x10, case=0))
        wait_for(lambda: state["right"] is None and state["case"] is None)
        idle(.3)
        assert not notes.sent and not notes.refused

        # Low battery, once per level. The first attempt fails and is retried.
        notes.failures = 1
        device.earbud.sendall(status(left=15, place=0x11))
        wait_for(lambda: notes.refused)
        idle(.2)
        device.earbud.sendall(status(left=15, place=0x11, case=50))
        idle(.2)
        assert not notes.sent, "Retried before the back-off"
        idle(.4)
        device.earbud.sendall(status(left=14, place=0x11))
        wait_for(lambda: notes.sent)
        assert notes.sent[0] == (0, buds_features.alert_text([("left", 14)])[0],
                                 "Left earbud 14%"), notes.sent
        assert "Buds4 Pro" in notes.sent[0][1] and "Buds2" not in notes.sent[0][1]
        device.earbud.sendall(status(left=13, place=0x11))
        idle(.5)
        assert len(notes.sent) == 1

        # Turned off: no pause.
        action("pauseOnRemove", False)
        wait_for(lambda: state["pauseOnRemove"] is False)
        device.earbud.sendall(status(left=14, place=0x22))
        idle(2)
        assert len(player.pauses) == 1, "Paused while turned off"
        action("pauseOnRemove", True)
        wait_for(lambda: state["pauseOnRemove"] is True)

        # The audio output drops and returns while the Buds stay linked (a profile change
        # or an Auto Switch handoff): no connection pop-up, the controls come
        # back on the same settings channel, without a new request.
        before = device.earbud
        (directory / "nosink").touch()
        action("refresh")
        wait_for(lambda: not state["connected"] and not state["ready"])
        (directory / "nosink").unlink()
        action("refresh")
        wait_for(lambda: state["connected"] and state["ready"])
        assert device.earbud is before and state["left"] == 14
        try:
            assert False, ("Written or closed", before.recv(128))
        except BlockingIOError:
            pass
        idle(3.5)
        assert len(popup_lines()) == 1, "Pop-up without the Buds reconnecting"
        assert not player.pauses[1:], "Paused by the output change"

        # Plain disconnect while worn: no pause, wear goes unknown.
        device.earbud.sendall(status(left=14, place=0x11))
        wait_for(lambda: state["wearL"] == "wearing")
        action("disconnect")
        wait_for(lambda: not state["connected"] and not state["busy"])
        assert state["wearL"] == "unknown" and state["holdL"] is None
        idle(2)
        assert len(player.pauses) == 1, "Paused on disconnect"
        assert len(popup_lines()) == 1

        history = buds_features.read_history(buds_features.history_path())
        assert history and history[0]["left"] == 100, history
        assert history[-1] | {"time": 0} == dict(time=0, left=None, right=None, case=None, charging=0), \
            "Disconnect leaves an end-of-readings row"
        raw = buds_features.history_path().read_text()
        assert ADDRESS not in raw and ADDRESS.replace(":", "_") not in raw
    finally:
        proc.stdin.close()
        until = time.monotonic() + 3
        while proc.poll() is None and time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        assert proc.wait() == 0
        if device.earbud:
            device.earbud.close()
        del names


class PopupRules(unittest.TestCase):
    def controller(self, folder):
        import bridge as real
        c = real.Controller.__new__(real.Controller)
        c.shell = False
        c.toggles = buds_features.Toggles(Path(folder) / "features.json")
        c.was_connected = c.popup = None
        c.popup_timer, c.popup_wanted, c.closed, c.buds = 0, False, False, OUTPUT
        c.link = type("Link", (), {"connected": False, "battery": None, "settings": type("S", (), {"values": dict(
            left=80, right=None, case=None, charging=4)})()})()
        c.link_dropped = False
        return c

    def test_stopping_never_leaves_a_popup_process(self):
        with tempfile.TemporaryDirectory() as folder:
            c = self.controller(folder)
            c.popup = subprocess.Popen(["/bin/sleep", "30"])
            started = time.monotonic()
            c._end_popup()
            self.assertIsNone(c.popup)
            self.assertLess(time.monotonic() - started, 2)
            c.popup = subprocess.Popen(["/bin/true"])
            c.popup.wait()
            c._end_popup()   # Already finished: nothing to do.
            self.assertIsNone(c.popup)

    def test_popup_only_when_the_buds_link_was_down(self):
        events = []
        with tempfile.TemporaryDirectory() as folder:
            c = self.controller(folder)
            c.shell, c.publish = True, events.append
            c.link.connected = True
            c._connection(True)       # Baseline: already connected at startup.
            c._connection(False)      # Output gone, Bluetooth link still up.
            c._connection(True)
            self.assertFalse(c.popup_wanted, "Profile change or handoff is not a connection")
            c._connection(False)
            c.link.connected = False  # Case closed: the Buds left.
            c._connection(False)
            c.link.connected = True   # Case opened.
            c._connection(True)
            self.assertTrue(c.popup_wanted)
            c._show_popup()
            self.assertEqual(len(events), 1)
            c._connection(False)
            c._connection(True)
            self.assertFalse(c.popup_wanted, "Each pop-up needs a new link drop")
            if c.popup_timer:
                GLib.source_remove(c.popup_timer)

    def test_shell_receives_one_popup_event_instead_of_a_window(self):
        with tempfile.TemporaryDirectory() as folder:
            events = []
            c = self.controller(folder)
            c.shell = True
            c.publish = events.append
            c._connection(False)
            c._connection(True)
            c._show_popup()
            c._show_popup()
            self.assertEqual(events, [dict(event="connected", left=80, right=None,
                                           case=None, charging=4)])
            self.assertIsNone(c.popup)

    def test_baseline_reconnect_disabled_and_running(self):
        launched = []
        original = buds_features.launch_popup
        buds_features.launch_popup = lambda data: launched.append(data) or FakeProc()
        try:
            with tempfile.TemporaryDirectory() as folder:
                c = self.controller(folder)
                c._connection(True)
                self.assertFalse(c.popup_wanted, "Already connected when the bridge started")
                c._connection(True)
                self.assertFalse(c.popup_wanted)
                c._connection(False)
                c._connection(True)
                self.assertTrue(c.popup_wanted and c.popup_timer)
                c._connection(False)
                self.assertFalse(c.popup_wanted or c.popup_timer, "Gone before data arrived")
                c._connection(True)
                c._show_popup()
                self.assertEqual(launched, [dict(left=80, right=None, case=None, charging=4)])
                self.assertFalse(c.popup_timer)
                c._connection(False)
                c._connection(True)
                c._show_popup()
                self.assertEqual(len(launched), 1, "Previous popup still open")
                c.popup.done = True
                c._connection(False)
                c.toggles.set("showPopup", False)
                c._connection(True)
                self.assertFalse(c.popup_wanted)
                c._show_popup()
                self.assertEqual(len(launched), 1)
        finally:
            buds_features.launch_popup = original


class FakeProc:
    done = False

    def poll(self):
        return 0 if self.done else None


class FeatureIntegration(unittest.TestCase):
    def test_features_end_to_end(self):
        with tempfile.TemporaryDirectory(prefix="buds-feat-e2e-") as folder:
            subprocess.run(["dbus-run-session", "--", sys.executable, "-B", __file__, "--private", folder],
                           env={"PATH": "/usr/bin:/bin", "HOME": folder}, check=True, timeout=45)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        scenario(Path(sys.argv[2]))
    else:
        unittest.main()
