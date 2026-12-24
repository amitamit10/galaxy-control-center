# SPDX-License-Identifier: GPL-3.0-or-later
"""bridge.py end to end with SmartThings: private D-Bus, mock portal, fake CLI and services."""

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

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS_DIR))

from test_bridge import Adapter, Device, ProfileManager, OUTPUT  # noqa: E402
from test_phone_center import EXPECTED_GALAXY_KEYS  # noqa: E402
from test_phone_center_bridge import _write_fake_bins  # noqa: E402
from test_protocol import ADDRESS  # noqa: E402
from test_smartthings import DEVICES, SCENES, SECRET, U, install_fake, alive  # noqa: E402

SMART_KEYS = {"status", "devices", "scenes", "pending", "message", "pinned"}


class Portal(dbus.service.Object):
    """org.freedesktop.portal.OpenURI: records the page and plays the user signing in."""

    def __init__(self, bus, install: Path):
        super().__init__(bus, "/org/freedesktop/portal/desktop")
        self.install = install
        self.opened = []

    @dbus.service.method("org.freedesktop.portal.OpenURI", in_signature="ssa{sv}",
                         out_signature="o")
    def OpenURI(self, parent, uri, options):
        self.opened.append((str(parent), str(uri), dict(options)))
        (self.install / "approved").touch()
        return dbus.ObjectPath("/org/freedesktop/portal/desktop/request/1_1/t")


def scenario(directory: Path) -> None:
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    _names = [dbus.service.BusName("org.bluez", bus, do_not_queue=True),
              dbus.service.BusName("org.freedesktop.portal.Desktop", bus, do_not_queue=True)]
    Adapter(bus, "/org/bluez/hci0")
    manager = ProfileManager(bus)
    Device(bus, directory, manager)
    paths = install_fake(directory, {"devices": {"items": DEVICES}, "scenes": {"items": SCENES},
                                     "secret": SECRET})
    portal = Portal(bus, paths.install)

    config = directory / ".config/seuil"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(f'buds_mac="{ADDRESS}"\n')
    _write_fake_bins(directory)
    runtime = directory / "run"
    runtime.mkdir(mode=0o700)
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK=OUTPUT,
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               XDG_RUNTIME_DIR=str(runtime), GSETTINGS_BACKEND="memory", GIO_USE_VFS="local",
               GIO_USE_VOLUME_MONITOR="unix", DISPLAY=":99", WAYLAND_DISPLAY="wayland-test",
               SMARTTHINGS_TOKEN="must-not-pass", NODE_OPTIONS="--must-not-pass")
    proc = subprocess.Popen([sys.executable, "-B", str(ROOT / "bridge.py"), "--shell"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    state, states, data = {}, [], bytearray()

    def calls():
        log = paths.install / "fake-log.jsonl"
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    def wait_for(predicate, duration=15.0):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            assert proc.poll() is None, "bridge exited early"
            data.extend(proc.stdout.read() or b"")
            while b"\n" in data:
                line, _, rest = data.partition(b"\n")
                data[:] = rest
                message = json.loads(line)
                if message.get("event") is None:
                    states.append(message)
                    state.clear()
                    state.update(message)
            if state and predicate():
                return
            time.sleep(0.005)
        raise AssertionError(state.get("smartHome"))

    def action(name, value=None):
        proc.stdin.write((json.dumps({"action": name, "value": value}) + "\n").encode())
        proc.stdin.flush()

    def smart():
        return state["smartHome"]

    hung = None
    try:
        wait_for(lambda: "smartHome" in state)
        assert smart() == {"status": "signedOut", "devices": [], "scenes": [], "pending": None,
                           "message": "", "pinned": []}, smart()
        # Startup, the menu's refresh and polling never run the CLI.
        action("refresh")
        wait_for(lambda: True)
        time.sleep(1.0)
        wait_for(lambda: True)
        assert calls() == [] and portal.opened == []

        action("smartRefresh")
        wait_for(lambda: smart()["status"] == "ready")
        assert [uri for _, uri, _ in portal.opened] == ["http://localhost:61973/start"]
        assert len(smart()["devices"]) == 8 and len(smart()["scenes"]) == 2
        for call in calls():
            for name in ("DISPLAY", "WAYLAND_DISPLAY", "SMARTTHINGS_TOKEN", "NODE_OPTIONS",
                         "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
                assert name not in call["env"], name

        light = next(d["key"] for d in smart()["devices"] if d["label"] == "Hall light")
        action("smartPrepare", {"key": light, "action": "off"})
        wait_for(lambda: smart()["pending"] is not None)
        assert not [c for c in calls() if c.get("executed")]
        action("smartCancel")
        wait_for(lambda: smart()["pending"] is None and smart()["message"] == "Canceled.")
        assert not [c for c in calls() if c.get("executed")]
        action("smartPrepare", {"key": light, "action": "off"})
        wait_for(lambda: smart()["pending"] is not None)
        action("smartConfirm", smart()["pending"]["nonce"])
        wait_for(lambda: smart()["status"] == "ready" and smart()["message"] == "Request sent.")
        assert [c["args"] for c in calls() if c.get("executed")] == [
            ["devices:commands", U[0], "main:switch:off"]]
        assert portal.opened[0][0] == "" and "handle_token" in portal.opened[0][2]

        # Malformed input is answered in smartHome only; Buds/phone errors stay clear.
        action("smartConfirm", "x" * 30)
        action("smartPrepare", "nope")
        wait_for(lambda: smart()["message"] == "That SmartThings action isn’t available.")
        assert state["error"] == ""

        for st_ in states:
            assert set(st_["smartHome"]) == SMART_KEYS
            assert set(st_["galaxy"]) == EXPECTED_GALAXY_KEYS
            text = json.dumps(st_["smartHome"])
            assert SECRET not in text and not any(u in text for u in U)
        assert state["phone"] == "Off" and "noise" in state

        # Teardown during a sign-in: closing the pipe stops the CLI and its listener.
        paths.credentials.unlink()
        cfg = json.loads((paths.install / "fake.json").read_text())
        cfg["login"] = "hang"
        (paths.install / "fake.json").write_text(json.dumps(cfg))
        count = len(calls())
        action("smartRefresh")
        wait_for(lambda: len(calls()) > count)
        hung = calls()[-1]
        assert alive(hung["pid"])
    finally:
        proc.stdin.close()
        until = time.monotonic() + 8
        while proc.poll() is None and time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.005)
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        assert proc.wait() == 0
    until = time.monotonic() + 3
    while hung and (alive(hung["pid"]) or alive(hung["listener"])) and time.monotonic() < until:
        time.sleep(0.05)
    assert hung and not alive(hung["pid"]) and not alive(hung["listener"])
    assert not list(paths.run.glob("login-*"))


class SmartThingsBridgeTest(unittest.TestCase):
    def test_bridge_smart_home_contract(self):
        with tempfile.TemporaryDirectory(prefix="smartthings-bridge-") as tmp:
            proc = subprocess.run(
                ["dbus-run-session", "--config-file", str(TESTS_DIR / "session.conf"), "--",
                 sys.executable, "-B", __file__, "--private", tmp],
                env={"PATH": "/usr/bin:/bin", "HOME": tmp}, capture_output=True, text=True,
                check=False, timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        scenario(Path(sys.argv[2]))
    else:
        unittest.main()
