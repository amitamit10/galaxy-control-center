# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end bridge.py integration test for unified Galaxy Control Center state & actions."""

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
from gi.repository import Gio, GLib

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS_DIR))

from buds4pro import encode  # noqa: E402
from test_bridge import Adapter, Device, ProfileManager, OUTPUT  # noqa: E402
from test_phone_app import MockZorinConnectServer  # noqa: E402
from test_phone_center import EXPECTED_GALAXY_KEYS  # noqa: E402
from test_protocol import ADDRESS  # noqa: E402
from test_buds_target import extended_status  # noqa: E402
import phone_service as ps  # noqa: E402


def _write_fake_bins(directory: Path) -> None:
    pulse = directory / "pactl"
    pulse.write_text(
        """#!/usr/bin/python3
import json, os, signal, sys
from pathlib import Path
home = Path.home()
opts = sys.argv[1:]
data = [{"name": "built-in", "active_port": "analog-output-speaker", "properties": {"device.api": "alsa"}}]
if (home / "connected").exists():
    data.append({"name": os.environ["TEST_SINK"]})
if opts == ["subscribe"]:
    signal.pause()
elif opts == ["-f", "json", "list", "sinks"]:
    print(json.dumps(data))
elif opts == ["get-default-sink"]:
    print((home / "sink").read_text())
elif opts[0] == "set-default-sink":
    (home / "sink").write_text(opts[1])
else:
    sys.exit(2)
"""
    )
    (directory / "sink").write_text("built-in")

    ctl = directory / "systemctl"
    ctl.write_text(
        """#!/usr/bin/python3
from pathlib import Path
import sys
args = sys.argv[1:]
flag = Path.home() / "switch"
assert args[0] == "--user"
if args[1] == "show":
    print("LoadState=loaded")
    print("UnitFileState=enabled" if flag.exists() else "UnitFileState=disabled")
    print("ActiveState=active" if flag.exists() else "ActiveState=inactive")
    print("StatusText=Samsung Auto Switch connected")
elif args[1] == "enable":
    flag.touch()
elif args[1] == "disable":
    flag.unlink()
else:
    sys.exit(2)
"""
    )
    for script in (ctl, pulse):
        script.chmod(0o700)


def scenario(directory: Path) -> None:
    DBusGMainLoop(set_as_default=True)
    bus_dbus = dbus.SessionBus()
    _bluez_name = dbus.service.BusName("org.bluez", bus_dbus, do_not_queue=True)
    Adapter(bus_dbus, "/org/bluez/hci0")
    manager = ProfileManager(bus_dbus)
    device = Device(bus_dbus, directory, manager)

    gio_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    runtime_dir = directory / "run"
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    server = MockZorinConnectServer(gio_bus, runtime_dir)
    server.devices[server.s26_path]["Paired"] = True
    server.devices[server.s26_path]["Connected"] = True
    server.start()

    config = directory / ".config/seuil"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f'buds_mac="{ADDRESS}"\n')
    _write_fake_bins(directory)

    env = dict(
        HOME=str(directory),
        PATH=str(directory),
        TEST_SINK=OUTPUT,
        DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
        DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
        XDG_RUNTIME_DIR=str(runtime_dir),
        GSETTINGS_BACKEND="memory",
        GIO_USE_VFS="local",
        GIO_USE_VOLUME_MONITOR="unix",
    )
    proc = subprocess.Popen(
        [sys.executable, "-B", str(ROOT / "bridge.py"), "--shell"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
    )
    os.set_blocking(proc.stdout.fileno(), False)

    state = {}
    all_states = []
    data = bytearray()

    def wait_for(predicate, duration=6.0):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            assert proc.poll() is None, "Bridge exited early"
            data.extend(proc.stdout.read() or b"")
            while b"\n" in data:
                line, _, remaining = data.partition(b"\n")
                data[:] = remaining
                msg = json.loads(line)
                if msg.get("event") != "connected":
                    all_states.append(msg)
                    state.update(msg)
            if predicate():
                return
            time.sleep(0.005)
        raise AssertionError((state, server.activated_actions))

    def action(key, value=None):
        proc.stdin.write((json.dumps({"action": key, "value": value}) + "\n").encode())
        proc.stdin.flush()

    try:
        # 1. Every regular state carries complete galaxy dict while Buds & Auto Switch stay unchanged
        wait_for(lambda: state.get("galaxy", {}).get("status") == "ready" and state["galaxy"].get("battery") == 84)
        for st in all_states:
            assert set(st["galaxy"].keys()) == EXPECTED_GALAXY_KEYS, st["galaxy"]
        assert state["phone"] == "Off"
        assert state["galaxy"]["charging"] is True
        assert state["galaxy"]["network"] == "5G"
        assert state["galaxy"]["signal"] == 4
        assert state["galaxy"]["messages"] is True
        assert state["galaxy"]["gallery"] is True
        assert state["galaxy"]["keyboard"] is True
        assert state["galaxy"]["galleryBusy"] is False
        assert state["galaxy"]["ring"] is True
        assert not server.activated_actions, "No actions triggered on startup"

        # 2. Phone updates & actions remain independent while Buds is busy (noise command in flight)
        action("connect")
        wait_for(lambda: device.earbud is not None and state["output"] == "buds")
        device.earbud.sendall(extended_status(left=100, right=100))
        wait_for(lambda: state["ready"])

        # Start Buds noise command and DO NOT ack yet -> Buds is busy!
        action("noise", 2)
        wait_for(lambda: state.get("busy") == "noise")

        # While Buds is busy, Zorin battery update and phoneActions still work immediately!
        server.update_s26_battery(41)
        wait_for(lambda: state["galaxy"]["battery"] == 41)
        assert state["busy"] == "noise"

        action("phoneMessages", None)
        wait_for(lambda: any(a[1] == "sms" for a in server.activated_actions))
        action("phoneKeyboard", None)
        wait_for(lambda: any(a[1] == "keyboard" for a in server.activated_actions))
        assert not any(a[1] in ("sendSms", "sendNotification", "ring") for a in server.activated_actions)
        action("phoneRing", None)
        wait_for(lambda: any(a[1] == "ring" for a in server.activated_actions))

        # Finish Buds command (the Buds4 Pro acknowledge a noise mode with result code 0)
        device.earbud.sendall(encode(0x42, [0x78, 0]))
        wait_for(lambda: not state["busy"] and state["noise"] == 2)

        # 3. Malformed phone action surfaces Controller error without sensitive IDs
        action("phoneRingVolume", "loud")
        wait_for(lambda: bool(state.get("error")))
        assert server.s26_id not in state["error"]

        # 4. Phone disconnects -> stale battery/network cleared cleanly without affecting Buds
        server.update_s26_props(Connected=False)
        wait_for(lambda: state["galaxy"]["status"] == "offline")
        assert state["galaxy"]["battery"] is None
        assert state["galaxy"]["network"] == ""
        assert state["galaxy"]["signal"] is None
        assert state["galaxy"]["ring"] is False
        assert state["connected"] is True and state["ready"] is True

        # 5. Service stops -> unavailable
        server.stop()
        wait_for(lambda: state["galaxy"]["status"] == "unavailable")
        assert state["galaxy"]["ring"] is False
    finally:
        proc.stdin.close()
        until = time.monotonic() + 3
        while proc.poll() is None and time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.005)
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        assert proc.wait() == 0
        if device.earbud:
            device.earbud.close()
        server.stop()


class PhoneCenterBridgeIntegrationTest(unittest.TestCase):
    def test_bridge_galaxy_contract_and_buds_independence(self):
        with tempfile.TemporaryDirectory(prefix="phone-bridge-") as tmp:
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
                env={"PATH": "/usr/bin:/bin", "HOME": tmp},
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        scenario(Path(sys.argv[2]))
    else:
        unittest.main()
