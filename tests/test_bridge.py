# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end test using a private bus, fake BlueZ, simulated Pulse and socketpair.

The controller runs with the synthetic protocol double (test_buds_target): this is the
isolated, protocol-independent coverage of commands, acknowledgements, timeouts, output
and service actions. Buds4 Pro wire handling is covered with the real buds4pro.py in
test_buds_target and test_phone_center_bridge.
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

from test_protocol import ADDRESS, CAPTURE, ROOT
from test_buds_target import PRO_NAME, expect_handshake, fakes
from buds2 import A2DP, SPP, encode
from bluetooth_link import PROFILE

DEVICE_PATH = "/org/bluez/hci0/dev_" + ADDRESS.replace(":", "_")
OUTPUT = "bluez_output." + ADDRESS.replace(":", "_") + ".1"


class ProfileManager(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, "/org/bluez")
        self.client = None
        self.registration = None

    @dbus.service.method("org.bluez.ProfileManager1", in_signature="osa{sv}", out_signature="",
                         sender_keyword="sender")
    def RegisterProfile(self, path, uuid, options, sender=None):
        self.registration = (str(uuid), bool(options["AutoConnect"]), bool(options["RequireAuthentication"]))
        self.client = dbus.Interface(self.connection.get_object(sender, path, introspect=False), PROFILE)

    @dbus.service.method("org.bluez.ProfileManager1", in_signature="o", out_signature="")
    def UnregisterProfile(self, path):
        self.client = None


def Device(bus, directory, manager):
    """The synthetic, paired Galaxy Buds4 Pro; connected while directory/"connected" exists."""
    return fakes().Device(bus, ADDRESS, PRO_NAME, directory / "connected", manager)


def Adapter(bus, path="/org/bluez/hci0"):
    return fakes().Adapter(bus, path)


def scenario(directory):
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName("org.bluez", bus, do_not_queue=True)
    adapter = Adapter(bus, "/org/bluez/hci0")
    manager = ProfileManager(bus)
    device = Device(bus, directory, manager)
    config = directory / ".config/seuil"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f'buds_mac="{ADDRESS}"\n')
    pulse = directory / "pactl"
    pulse.write_text("""#!/usr/bin/python3
import sys, os, json, signal
from pathlib import Path
home=Path.home()
opts=sys.argv[1:]
data=[{"name":"built-in","active_port":"analog-output-speaker","properties":{"device.api":"alsa"}}]
if (home/"odd").exists():
    data=[{"name":"built-in","properties":None}]
if (home/"connected").exists() and not (home/"nosink").exists():
    data.append({"name":os.environ["TEST_SINK"]})
if opts==['subscribe']:signal.pause()
elif opts==['-f','json','list','sinks']:print(json.dumps(data))
elif opts==['get-default-sink']:print((home/"sink").read_text())
elif opts[0]=='set-default-sink':(home/"sink").write_text(opts[1])
else:sys.exit(2)
""")
    (directory / "sink").write_text("built-in")
    ctl = directory / "systemctl"
    ctl.write_text("""#!/usr/bin/python3
from pathlib import Path
import sys
args=sys.argv[1:]
flag=Path.home()/"switch"
assert args[0]=='--user'
if args[1]=="show":
    print("LoadState=loaded")
    print("UnitFileState=enabled" if flag.exists() else "UnitFileState=disabled")
    print("ActiveState=active" if flag.exists() else "ActiveState=inactive")
    print("StatusText=Samsung Auto Switch connected")
elif args[1]=="enable":flag.touch()
elif args[1]=="disable":flag.unlink()
else:sys.exit(2)
""")
    for script in (ctl, pulse):
        script.chmod(0o700)
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK=OUTPUT,
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("test_buds_target.py")),
                             "--bridge"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    state = {}
    data = bytearray()

    def wait_for(predicate, duration=5):
        until = time.monotonic()+duration
        while time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            if device.error:
                raise device.error
            assert proc.poll() is None, "Bridge exited early"
            data.extend(proc.stdout.read() or b"")
            while b"\n" in data:
                line, _, remaining = data.partition(b"\n")
                data[:] = remaining
                state.update(json.loads(line))
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError((state, device.attempts, manager.registration))

    def action(key, value=None):
        proc.stdin.write((json.dumps({"action":key, "value": value})+"\n").encode())
        proc.stdin.flush()

    def check_command(key, value, opcode, params):
        action(key, value)
        buf = bytearray()
        expected = encode(opcode,params)
        def received():
            try:
                buf.extend(device.earbud.recv(128))
            except BlockingIOError:
                pass
            return len(buf) >= len(expected) and state.get("busy")==key
        wait_for(received)
        assert bytes(buf)==expected, (buf,expected)
        assert state[key]!=value, "State changed without a reply"
        device.earbud.sendall(encode(0x42, [opcode, *params]))
        wait_for(lambda: not state["busy"] and state[key]==value)

    try:
        wait_for(lambda: state.get("paired") and not state["auto"])
        assert not device.attempts and not manager.registration
        assert state["output"]=="speaker"
        action("connect")
        wait_for(lambda: device.earbud is not None and state["output"]=="buds")
        assert device.attempts==[A2DP,SPP]
        assert manager.registration==(SPP,False,True)
        assert state["left"] is None and not state["ready"]
        # The status request comes first and alone; the earbud answers only then.
        expect_handshake(device.earbud, wait_for)
        device.earbud.sendall(CAPTURE[:7])
        device.earbud.sendall(CAPTURE[7:])
        wait_for(lambda: state["ready"] and state["left"]==100 and state["case"]==51)
        check_command("noise",2,0x78,[2])
        check_command("ambient",2,0x84,[2])
        check_command("eq",4,0x86,[4])
        check_command("touch",1,0x90,[1]*7)
        # A profile change takes the output away while the Buds stay connected: no reading
        # or control is shown meanwhile, and the same settings channel carries on after.
        (directory/"nosink").touch()
        action("refresh")
        wait_for(lambda: not state["connected"])
        assert state["linked"] and not state["ready"] and state["left"] is None
        assert state["noise"] is None and state["wearL"]=="unknown", state
        action("noise",0)
        action("profile")
        device.earbud.sendall(CAPTURE)
        until=time.monotonic()+.5
        wait_for(lambda: time.monotonic()>=until)
        assert not state["ready"] and state["left"] is None and not state["busy"], state
        (directory/"nosink").unlink()
        action("refresh")
        wait_for(lambda: state["connected"] and state["ready"] and state["left"]==100)
        try:
            assert False, ("Written or closed", device.earbud.recv(128))
        except BlockingIOError:
            pass
        assert device.attempts==[A2DP,SPP], device.attempts
        check_command("noise",2,0x78,[2])
        action("noise",0)
        wait_for(lambda: state["busy"]=="noise")
        wait_for(lambda: "confirm" in state["error"] and not state["busy"])
        assert state["noise"]==2
        action("auto",True)
        wait_for(lambda: state["auto"] and state["phone"]=="Connected")
        action("auto",False)
        wait_for(lambda: not state["auto"])
        action("output","speaker")
        wait_for(lambda: state["output"]=="speaker")
        # Unexpected audio data must cost one reading, not every later refresh.
        (directory/"odd").touch()
        action("refresh")
        until=time.monotonic()+.8
        wait_for(lambda: time.monotonic()>=until)
        (directory/"odd").unlink()
        action("output","buds")
        wait_for(lambda: state["output"]=="buds")
        action("disconnect")
        wait_for(lambda: not state["connected"] and not state["busy"])
        assert state["case"] is None and not state["ready"]
        assert device.attempts==[A2DP,SPP]
    finally:
        proc.stdin.close()
        until=time.monotonic()+3
        while proc.poll() is None and time.monotonic()<until:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        assert proc.wait()==0
        if device.earbud:
            device.earbud.close()


class AudioCodecTests(unittest.TestCase):
    def test_codec_labels_and_fallbacks(self):
        import bridge

        sink = "bluez_output.AA_BB_CC_DD_EE_FF.1"
        cases = (
            ({"api.bluez5.codec": "aac"}, "AAC"),
            ({"api.bluez5.codec": "sbc-xq"}, "SBC-XQ"),
            ({"api.bluez5.codec": "sbc_xq"}, "SBC-XQ"),
            ({"api.bluez5.codec": "ldac"}, "LDAC"),
            ({"api.bluez5.codec": "aptx"}, "aptX"),
            ({"api.bluez5.codec": "aptx_hd"}, "aptX HD"),
            ({"api.bluez5.codec": "lc3"}, "LC3"),
            ({"api.bluez5.codec": "msbc"}, "mSBC · Call"),
            ({"api.bluez5.codec": "cvsd"}, "CVSD · Call"),
            ({"device.profile.description": "High Fidelity Playback (A2DP Sink, codec SBC-XQ)"}, "SBC-XQ"),
            ({"device.profile.name": "headset-head-unit-msbc"}, "mSBC · Call"),
            ({"media.name": "Galaxy Buds4 Pro AAC"}, "AAC"),
            ({"media.name": "Isaac's Buds4 Pro"}, ""),
            ({"api.bluez5.codec": "unknown_codec"}, ""),
            ({}, ""),
        )
        for props, expected in cases:
            self.assertEqual(bridge.audio_codec([{"name": sink, "properties": props}], sink), expected, props)
        self.assertEqual(bridge.audio_codec([{"name": sink, "properties": None}], sink), "")
        self.assertEqual(bridge.audio_codec([], sink), "")
        self.assertEqual(bridge.audio_codec([{"name": sink, "properties": {"api.bluez5.codec": "aac"}}], None), "")


class ControllerFeatureActionsTests(unittest.TestCase):
    def _controller(self, tmp):
        import bridge
        import buds_features as features

        c = bridge.Controller.__new__(bridge.Controller)
        c.closed = False
        c.shell = True
        c.buds = "bluez_output.AA_BB_CC_DD_EE_FF.1"
        c.popup = None
        c.published = []
        c.errors = []
        c.emitted = 0
        c.toggles = features.Toggles(Path(tmp) / "features.json")
        c.alerts = features.LowBattery(Path(tmp) / "alerts.json", preset=c.toggles.preset)
        c.link = type("Link", (), {"connected": True, "battery": None,
                                   "settings": type("S", (), {"values": {"left": 88, "right": 90, "case": 60, "charging": 1}})()})()
        c.publish = c.published.append
        c.error = c.errors.append
        c.emit = lambda: setattr(c, "emitted", c.emitted + 1)
        return c

    def test_low_alert_preset_and_popup_preview(self):
        with tempfile.TemporaryDirectory(prefix="bridge-feat-") as tmp:
            c = self._controller(tmp)
            c.action("lowAlertPreset", "early")
            self.assertEqual(c.toggles.preset, "early")
            self.assertEqual(c.alerts.preset, "early")
            self.assertEqual(c.emitted, 1)

            c.action("lowAlertPreset", "bogus")
            self.assertEqual(c.toggles.preset, "early")
            self.assertEqual(len(c.errors), 1)

            # Preview ignores non-None values.
            c.action("testPopup", {"left": 99})
            self.assertEqual(c.published, [])

            # Connected preview sends real readings.
            c.action("testPopup", None)
            self.assertEqual(c.published[-1], {"event": "connected", "left": 88, "right": 90,
                                             "case": 60, "charging": 1})

            # Disconnected preview sends empty readings (no guessed values).
            c.buds = None
            c.link.connected = False
            c.action("testPopup", None)
            self.assertEqual(c.published[-1], {"event": "connected", "left": None, "right": None,
                                             "case": None, "charging": 0})


class BridgeIntegration(unittest.TestCase):
    def test_isolated_audio_and_device_session(self):
        with tempfile.TemporaryDirectory(prefix="buds-test-") as folder:
            subprocess.run(["dbus-run-session","--",sys.executable,"-B",__file__,"--private",folder],
                           env={"PATH":"/usr/bin:/bin", "HOME":folder},check=True,timeout=24)


if __name__ == "__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--private":
        scenario(Path(sys.argv[2]))
    else:
        unittest.main()
