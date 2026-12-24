# SPDX-License-Identifier: GPL-3.0-or-later
"""Galaxy Buds4 Pro target selection, config binding, and the controller following it.

Also the shared test doubles for the controller tests:

* FakeBlueZ objects (Root ObjectManager, Adapter, Device) on a private bus. Only synthetic
  addresses and names; nothing touches the real BlueZ, audio, services or user files.
* install_protocol_double(): a synthetic `buds4pro` module for controller tests. The
  controller is protocol-agnostic; it only needs buds4pro's interface (SPP, A2DP, Settings,
  Frames, COMMANDS, HOLD_OPTIONS, NOISE_NAMES, EQ_NAMES, LEVELS). The double reuses a
  known, public status framing (0x60/0x61, GalaxyBudsClient test data) so the controller
  can be driven with deterministic frames. It is never used by production code; the real
  buds4pro.py is checked against the same interface below when it is present.
"""
import importlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import buds_target  # noqa: E402
from buds_target import resolve, matches, rewrite, bind  # noqa: E402

NEW = "02:11:22:33:44:55"     # The synthetic Buds4 Pro (same as test_protocol.ADDRESS).
OLD = "02:66:77:88:99:AA"     # The synthetic, previously used Buds2.
STRANGER = "02:99:88:77:66:55"
A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
PRO_NAME = "Galaxy Buds4 Pro (A1B2)"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
DEVICE = "org.bluez.Device1"
ADAPTER = "org.bluez.Adapter1"
BATTERY = "org.bluez.Battery1"


def install_protocol_double():
    """sys.modules['buds4pro'] = a synthetic protocol with buds4pro's interface."""
    import buds2 as wire
    double = types.ModuleType("buds4pro")
    for name in ("SPP", "A2DP", "Frames", "COMMANDS", "HOLD_OPTIONS", "encode"):
        setattr(double, name, getattr(wire, name))

    class Settings(wire.Settings):
        """The legacy readout, plus the one flag the link reads from buds4pro.Settings."""
        foreign = False

    double.Settings = Settings
    # The link's one unprompted frame is protocol-independent wire data, the same here.
    double.HANDSHAKE = wire.encode(0x88, [0x01, 0x01, 0x22])
    double.NOISE_NAMES = ("Off", "Noise cancelling", "Ambient sound", None)
    double.EQ_NAMES = ("Normal", "Bass boost", "Soft", "Dynamic", "Clear", "Treble boost")
    double.LEVELS = ("Low", "Medium", "High")
    double.SYNTHETIC = True
    sys.modules["buds4pro"] = double
    # Modules that already imported the real protocol use the double from now on.
    link = sys.modules.get("bluetooth_link")
    if link is not None:
        link.A2DP, link.SPP, link.Frames, link.Settings, link.HANDSHAKE = (
            double.A2DP, double.SPP, double.Frames, double.Settings, double.HANDSHAKE)
    return double


def run_bridge(argv=(), real_protocol=False):
    """Run the real bridge.main(), with the protocol double unless real_protocol."""
    if not real_protocol:
        install_protocol_double()
    assert "bridge" not in sys.modules, "bridge must import the protocol chosen here"
    import bluetooth_link
    import bridge as real
    import buds_features
    argv = list(argv)
    if "--popups" in argv:
        # Record the pop-up window's data instead of showing it.
        index = argv.index("--popups")
        popups = argv[index + 1]
        del argv[index:index + 2]

        def record(data, *_, **__):
            with open(popups, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(data) + "\n")
        buds_features.launch_popup = record
    bluetooth_link.RETRY_DELAY = 1
    real.POPUP_WAIT = 1
    real.ALERT_RETRY = .5
    sys.argv = [sys.argv[0], *argv]
    real.main()


def expect_handshake(earbud, wait_for):
    """A fake earbud's first incoming bytes: exactly the one status request, nothing more.

    Reads only that many bytes, so whatever the controller sends next stays queued for
    the test's own checks.
    """
    from buds4pro import HANDSHAKE
    got = bytearray()

    def arrived():
        try:
            chunk = earbud.recv(len(HANDSHAKE) - len(got))
        except BlockingIOError:
            return False
        assert chunk, ("Closed before the status request", bytes(got))
        got.extend(chunk)
        return len(got) == len(HANDSHAKE)
    wait_for(arrived)
    assert bytes(got) == HANDSHAKE, bytes(got).hex()


def device_props(address, name, paired=True, connected=False, **extra):
    props = {"Address": address, "AddressType": "public", "Name": name, "Alias": name,
             "Paired": paired, "Connected": connected, "Adapter": "/org/bluez/hci0",
             "UUIDs": [A2DP_SINK], "Class": 0x240404}
    props.update(extra)
    return props


def base_uuid(short):
    return f"0000{short}-0000-1000-8000-00805f9b34fb"


# What BlueZ lists for real earbuds, redacted: synthetic addresses and owner names, and only
# standard services plus Samsung's settings channel. One set of Buds4 Pro is two paired
# BlueZ devices with the same name, and the classic one has the Buds2's Modalias.
SETTINGS_SPP = "2e73a4ad-332d-41fc-90e2-16bef06523f2"
SHARED_MODALIAS = "bluetooth:v0075pA013d0001"
SHORT_PRO_NAME = "Dana's Buds4 Pro"
PRO_CLASSIC = dict(Class=0x244404, Modalias=SHARED_MODALIAS, UUIDs=[
    *map(base_uuid, ("1101", "110b", "110c", "110e", "111e", "1200", "1844", "184d", "184e",
                     "184f", "1850", "1853", "2b51")), SETTINGS_SPP])
PRO_LE = dict(Modalias="bluetooth:v0075pA013d0100", UUIDs=[
    *map(base_uuid, ("1800", "1801", "180a", "180f", "1844", "1846", "184d", "184e", "184f",
                     "1850", "1853", "1855", "2b51"))])
BUDS2_CLASSIC = dict(Class=0x240404, Modalias=SHARED_MODALIAS, UUIDs=[
    *map(base_uuid, ("1101", "110b", "110c", "110d", "110e", "111e", "1200")), SETTINGS_SPP])


def le_peer(address, name, **extra):
    """The earbuds' LE-only device: public address, no Class property at all."""
    props = device_props(address, name, **{**PRO_LE, **extra})
    del props["Class"]
    return props


def objects(*devices, adapter=True):
    found = {"/org/bluez": {"org.bluez.ProfileManager1": {}}}
    if adapter:
        found["/org/bluez/hci0"] = {ADAPTER: {"Powered": True}}
    for props in devices:
        found["/org/bluez/hci0/dev_" + props["Address"].replace(":", "_")] = {DEVICE: props}
    return found


class Matching(unittest.TestCase):
    def test_accepts_anchored_names_with_owner_and_suffix(self):
        for name in ("Galaxy Buds4 Pro", "Galaxy Buds4 Pro (A1B2)", "Dana's Galaxy Buds4 Pro",
                     "Dana\u2019s Galaxy Buds4 Pro (09FF)", "Galaxy Buds4 Pro (12ab)",
                     "\u05e2\u05de\u05d9\u05ea's Galaxy Buds4 Pro",
                     "Galaxy Buds4 Pro \u05e9\u05dc \u05e2\u05de\u05d9\u05ea"):
            self.assertTrue(matches(device_props(NEW, name)), name)

    def test_rejects_old_other_and_decoy_devices(self):
        for name in ("Galaxy Buds2", "Galaxy Buds2 (1234)", "Galaxy Buds2 Pro", "Galaxy Buds4",
                     "Galaxy Buds4 (A1B2)", "Galaxy Buds3 Pro", "Galaxy Buds4 Pro LE",
                     "Galaxy Buds4 Pro (A1B2) LE", "Galaxy Buds4 Pro Case", "Galaxy Buds4 Pro2",
                     "Fake Galaxy Buds4 Pro", "galaxy buds4 pro", "Galaxy Buds4 Pro (g1b2)",
                     "Galaxy Buds4 Pro \u05e9\u05dc", "Galaxy Buds4 Pro \u05e9\u05dc 12",
                     "Galaxy Buds4 Pro \u05e9\u05dc \u05e2\u05de\u05d9\u05ea LE",
                     "Galaxy Buds4 \u05e9\u05dc \u05e2\u05de\u05d9\u05ea",
                     "Galaxy Buds4 Pro (12345)", " Galaxy Buds4 Pro", "Galaxy Buds4 Pro\n",
                     "Speaker", ""):
            self.assertFalse(matches(device_props(NEW, name)), repr(name))
        self.assertFalse(matches(device_props(NEW, PRO_NAME, AddressType="random")), "BLE-only")
        self.assertFalse(matches(device_props(NEW, PRO_NAME, UUIDs=[], Class=0x5a020c)),
                         "Not audio")
        self.assertTrue(matches(device_props(NEW, PRO_NAME, UUIDs=[])), "Audio class")
        self.assertFalse(matches(device_props(NEW, PRO_NAME, Modalias="bluetooth:v004Cp1234d0001")),
                         "Another vendor using the name")
        self.assertTrue(matches(device_props(NEW, PRO_NAME, Modalias="bluetooth:v0075pABCDd0001")))
        self.assertFalse(matches(device_props(NEW, PRO_NAME, Modalias="bluetooth:v0075pA013d0001")),
                         "The shared product id without the Buds4 Pro services")
        props = device_props(NEW, "Galaxy Buds2")
        props["Alias"] = PRO_NAME
        self.assertFalse(matches(props), "A renamed alias is not the product name")
        self.assertFalse(matches(None))

    def test_real_classic_device_with_shared_product_id(self):
        for name in (SHORT_PRO_NAME, "Dana\u2019s Buds4 Pro", "\u05d3\u05e0\u05d4's Buds4 Pro",
                     "Buds4 Pro \u05e9\u05dc \u05d3\u05e0\u05d4", PRO_NAME, "Dana's Galaxy Buds4 Pro"):
            self.assertTrue(matches(device_props(NEW, name, **PRO_CLASSIC)), name)

    def test_short_name_stays_anchored(self):
        for name in ("Buds4 Pro", "'s Buds4 Pro", "Dana Buds4 Pro", "Fake Buds4 Pro",
                     "Dana's Fake Buds4 Pro", "Dana's Buds4", "Dana's Buds2", "Dana's Buds2 Pro",
                     "Dana's Buds3 Pro", "Dana's Buds4 Pro LE", "Dana's Buds4 Pro Case",
                     "Dana's Buds4 Pro2", "Dana's buds4 pro", " Dana's Buds4 Pro",
                     "Dana's Buds4 Pro\n", "Buds4 Pro \u05e9\u05dc",
                     "Buds4 Pro \u05e9\u05dc \u05d3\u05e0\u05d4 LE", "Dana's Headphones", "", None):
            self.assertFalse(matches(device_props(NEW, name, **PRO_CLASSIC)), repr(name))

    def test_short_name_needs_vendor_and_services(self):
        def pro(**extra):
            return device_props(NEW, SHORT_PRO_NAME, **{**PRO_CLASSIC, **extra})
        self.assertTrue(matches(pro()))
        for modalias in ("", "bluetooth:v004CpA013d0001", "usb:v0075pA013d0001"):
            self.assertFalse(matches(pro(Modalias=modalias)), modalias)
        missing = pro()
        del missing["Modalias"]
        self.assertFalse(matches(missing), "No vendor id")
        for service in (A2DP_SINK, SETTINGS_SPP, base_uuid("184e"), base_uuid("1850")):
            left = [u for u in PRO_CLASSIC["UUIDs"] if u != service]
            self.assertFalse(matches(pro(UUIDs=left)), service)
        self.assertFalse(matches(pro(UUIDs=[])), "Audio class alone")
        self.assertFalse(matches(pro(AddressType="random")))

    def test_buds2_is_refused_whatever_it_is_called(self):
        for name in ("Dana's Buds2", "Galaxy Buds2 (1234)", SHORT_PRO_NAME, PRO_NAME):
            self.assertFalse(matches(device_props(OLD, name, **BUDS2_CLASSIC)), name)
        self.assertFalse(matches(device_props(OLD, "Dana's Buds2", Alias=SHORT_PRO_NAME,
                                              **PRO_CLASSIC)), "Alias is never the name")

    def test_le_peer_is_refused(self):
        for name in (SHORT_PRO_NAME, PRO_NAME):
            self.assertFalse(matches(le_peer(NEW, name)), name)


class Resolving(unittest.TestCase):
    def test_statuses(self):
        old = device_props(OLD, "Galaxy Buds2 (1234)")
        new = device_props(NEW, PRO_NAME, connected=True)
        self.assertEqual(resolve(None).status, "unavailable")
        self.assertEqual(resolve(objects(new, adapter=False)).status, "unavailable")
        self.assertEqual(resolve(objects(old)).status, "unpaired")
        self.assertEqual(resolve(objects(old, device_props(NEW, PRO_NAME, paired=False))).status,
                         "unpaired")
        target = resolve(objects(old, new))
        self.assertEqual((target.status, target.address, target.path),
                         ("ready", NEW, "/org/bluez/hci0/dev_02_11_22_33_44_55"))
        self.assertNotIn(NEW, repr(target) + str(target))
        self.assertEqual(resolve(objects(old, device_props(NEW, PRO_NAME, connected=False))).status,
                         "ready", "Paired is enough: connected or not")
        twin = device_props(STRANGER, "Galaxy Buds4 Pro (C3D4)")
        self.assertEqual(resolve(objects(new, twin)).status, "ambiguous")
        self.assertIsNone(resolve(objects(new, twin)).address, "Never the first one")

    def test_real_device_list(self):
        pro = device_props(NEW, SHORT_PRO_NAME, connected=True, **PRO_CLASSIC)
        peer = le_peer(STRANGER, SHORT_PRO_NAME, connected=True)
        buds2 = device_props(OLD, "dana's Buds2", **BUDS2_CLASSIC)
        speaker = device_props("02:00:00:00:00:07", "Speaker", Class=0x240414)
        for listed in ((pro, peer, buds2, speaker), (speaker, buds2, peer, pro)):
            target = resolve(objects(*listed))
            self.assertEqual((target.status, target.address), ("ready", NEW))
        self.assertEqual(resolve(objects(peer, buds2, speaker)).status, "unpaired")
        self.assertEqual(resolve(objects(dict(pro, Paired=False), peer, buds2)).status, "unpaired")
        for name in ("Noa's Buds4 Pro", SHORT_PRO_NAME, PRO_NAME):
            twin = device_props("02:00:00:00:00:08", name, **PRO_CLASSIC)
            target = resolve(objects(pro, peer, twin))
            self.assertEqual((target.status, target.address), ("ambiguous", None), name)

    def test_other_adapter_and_inconsistent_objects(self):
        new = device_props(NEW, PRO_NAME)
        self.assertEqual(resolve(objects(new), "hci1").status, "unavailable")
        found = objects(new)
        found["/org/bluez/hci1"] = {ADAPTER: {"Powered": True}}
        self.assertEqual(resolve(found, "hci1").status, "unpaired")
        moved = objects()
        moved["/org/bluez/hci0/dev_02_00_00_00_00_01"] = {DEVICE: new}
        self.assertEqual(resolve(moved).status, "unpaired", "Path and address disagree")
        self.assertEqual(resolve(objects(new), "../hci0").status, "ready", "Bad name: default")
        self.assertEqual(buds_target.adapter_name({"adapter": "hci1"}), "hci1")
        for bad in ({"adapter": "/org"}, {"adapter": 1}, {}, None):
            self.assertEqual(buds_target.adapter_name(bad), "hci0")


CONFIG_TEXT = f"""# Seuil config, written by setup
buds_mac = "{OLD}"   # the earbuds
adapter = "hci0"
phone_mac = "02:00:00:00:00:09"

[auth]
note = 'buds_mac = "{OLD}" stays here'
"""


class ConfigBinding(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="buds-config-")
        self.dir = Path(self.folder.name) / "seuil"
        self.dir.mkdir(mode=0o700)
        self.path = self.dir / "config.toml"
        self.path.write_text(CONFIG_TEXT)
        self.path.chmod(0o600)

    def tearDown(self):
        self.folder.cleanup()

    def test_rewrite_keeps_everything_else(self):
        new = rewrite(CONFIG_TEXT, NEW)
        self.assertEqual(new, CONFIG_TEXT.replace(f'"{OLD}"   #', f'"{NEW}"   #', 1))
        self.assertIn(f"buds_mac = \"{OLD}\" stays here", new)
        self.assertEqual(rewrite(CONFIG_TEXT.replace("\n", "\r\n"), NEW),
                         new.replace("\n", "\r\n"))
        for text in ('buds_mac = """x"""\n', 'buds_mac = "a"\nbuds_mac = "b"\n',
                     '[x]\nbuds_mac = "a"\n', 'adapter = "hci0"\n', 'buds_mac.x = "a"\n',
                     'buds_mac = "a" x\n'):
            self.assertIsNone(rewrite(text, NEW), text)

    def test_bind_once_atomic_private_with_backup(self):
        self.assertEqual(bind(NEW, self.path, idle=lambda: True), "bound")
        self.assertEqual(self.path.read_text(), rewrite(CONFIG_TEXT, NEW))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        backups = list(self.dir.glob("config.toml.before-buds4pro-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), CONFIG_TEXT)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         sorted(["config.toml", backups[0].name]), "No temp file left")
        self.assertEqual(bind(NEW, self.path, idle=lambda: True), "unchanged")
        self.assertEqual(len(list(self.dir.glob("config.toml.before-*"))), 1)

    def test_bind_refusals(self):
        self.assertEqual(bind(NEW, self.path, idle=lambda: False), "refused", "Service busy")
        self.assertEqual(self.path.read_text(), CONFIG_TEXT)
        for bad in ("", "02:11:22:33:44", OLD.lower(), None):
            self.assertEqual(bind(bad, self.path, idle=lambda: True), "refused")
        self.assertEqual(bind(NEW, self.dir / "missing.toml", idle=lambda: True), "refused")
        self.assertFalse((self.dir / "missing.toml").exists(), "Never creates a config")
        link = self.dir / "link.toml"
        link.symlink_to(self.path)
        self.assertEqual(bind(NEW, link, idle=lambda: True), "refused", "Symlink")
        self.dir.chmod(0o777)
        try:
            self.assertEqual(bind(NEW, self.path, idle=lambda: True), "refused", "Shared folder")
        finally:
            self.dir.chmod(0o700)
        self.path.write_text('adapter = "hci0"\n')
        self.assertEqual(bind(NEW, self.path, idle=lambda: True), "refused", "No buds_mac")
        self.path.write_text("not toml = = \n")
        self.assertEqual(bind(NEW, self.path, idle=lambda: True), "refused")
        self.assertEqual(list(self.dir.glob("config.toml.before-*")), [])

    def test_service_idle_reads_systemd_fields(self):
        def fake(text):
            return lambda *args: text
        self.assertTrue(buds_target.service_idle(fake(
            "LoadState=loaded\nUnitFileState=disabled\nActiveState=inactive\n")))
        self.assertTrue(buds_target.service_idle(fake(
            "LoadState=not-found\nUnitFileState=\nActiveState=inactive\n")))
        for text in ("LoadState=loaded\nUnitFileState=enabled\nActiveState=inactive\n",
                     "LoadState=loaded\nUnitFileState=disabled\nActiveState=active\n",
                     "LoadState=loaded\nUnitFileState=disabled\nActiveState=activating\n", ""):
            self.assertFalse(buds_target.service_idle(fake(text)), text)

        def broken(*args):
            raise subprocess.CalledProcessError(1, args)
        self.assertFalse(buds_target.service_idle(broken))


class RealProtocolContract(unittest.TestCase):
    """The real buds4pro.py, once present, offers what bridge.py and bluetooth_link.py use."""

    def test_interface(self):
        if not (ROOT / "buds4pro.py").exists():
            self.skipTest("buds4pro.py is not present yet")
        saved = sys.modules.pop("buds4pro", None)
        try:
            real = importlib.import_module("buds4pro")
        finally:
            if saved is not None:
                sys.modules["buds4pro"] = saved
        self.assertFalse(getattr(real, "SYNTHETIC", False))
        for name in ("SPP", "A2DP", "Settings", "Frames", "COMMANDS", "HOLD_OPTIONS",
                     "NOISE_NAMES", "EQ_NAMES", "LEVELS"):
            self.assertTrue(hasattr(real, name), name)
        for names in (real.NOISE_NAMES, real.EQ_NAMES, real.LEVELS):
            self.assertTrue(all(n is None or isinstance(n, str) for n in names))
        settings = real.Settings()
        for key in ("left", "right", "case", "noise", "ambient", "eq", "charging"):
            self.assertIn(key, settings.values)
        for key in ("wearL", "wearR"):
            self.assertIn(key, settings.features)
        self.assertIsNone(settings.revision)
        self.assertTrue(set(real.COMMANDS) >= {"noise", "eq"})
        self.assertNotIn("buds2", Path(ROOT / "bridge.py").read_text())
        self.assertNotIn("buds2", Path(ROOT / "bluetooth_link.py").read_text())


class ControllerRules(unittest.TestCase):
    """bridge.Controller decisions without a bus: selection, binding and blocked actions."""

    def setUp(self):
        import bridge as real
        self.real = real
        self.ran, self.bound_calls, self.actions = [], [], []
        self.saved = real.background, buds_target.bind
        real.background = lambda task, done: self.ran.append(task) or done(task())
        buds_target.bind = lambda address, path=None, idle=None: self.bound_calls.append(address) or "bound"

    def tearDown(self):
        self.real.background, buds_target.bind = self.saved

    def controller(self, status="ready", generation=1, connected=True):
        c = self.real.Controller.__new__(self.real.Controller)
        c.closed, c.busy, c.message, c.timer = False, "", "", 0
        c.selected, c.buds, c.speaker = "speaker", None, "built-in"
        c.sink_seen = c.was_connected = None
        c.auto, c.binding, c.bind_tried, c.binding_now = {}, {}, None, False
        c.refreshing = c.again = False
        c.link = types.SimpleNamespace(status=status, generation=generation, address=NEW,
                                       connected=connected, pending=None,
                                       query=lambda: None, audio=lambda local: None)
        c.target_generation = generation
        c.schedule = lambda *_: None
        c.emit = lambda: None
        c._connection = lambda connected: None
        return c

    def test_selects_a_new_output_once_after_startup(self):
        c = self.controller()
        c.action = lambda *a: self.actions.append(a)
        c._appeared(True)
        self.assertEqual(self.actions, [], "Present at startup: the baseline, no switch")
        c._appeared(False)
        c._appeared(True)
        self.assertEqual(self.actions, [("output", "buds")])
        c._appeared(True)
        c._appeared(True)
        self.assertEqual(len(self.actions), 1, "Never again while it stays")
        for change in (dict(selected="other"), dict(selected="buds"), dict(busy="output")):
            c = self.controller()
            c.action = lambda *a: self.actions.append(a)
            c.sink_seen = False
            for key, value in change.items():
                setattr(c, key, value)
            c._appeared(True)
            self.assertEqual(len(self.actions), 1, change)
        for link in (dict(connected=False), dict(status="ambiguous"), dict(pending=("eq", 1))):
            c = self.controller()
            c.action = lambda *a: self.actions.append(a)
            c.sink_seen = False
            for key, value in link.items():
                setattr(c.link, key, value)
            c._appeared(True)
            self.assertEqual(len(self.actions), 1, link)

    def test_stale_or_failed_snapshot_never_selects(self):
        c = self.controller(generation=2)
        c.action = lambda *a: self.actions.append(a)
        scheduled = []
        c.schedule = lambda *_: scheduled.append(1)
        c.sink_seen = False
        sink = "bluez_output." + NEW.replace(":", "_") + ".1"
        auto = dict(auto=False, phone="Off", canRetry=True, installed=True)
        c._snapshot(((sink, "built-in", "speaker"), auto, True, {"bound": True}), generation=1)
        self.assertIsNone(c.buds)
        self.assertEqual(self.actions, [])
        self.assertTrue(scheduled and not c.auto["installed"] and not c.auto["canRetry"],
                        "Read again for the current target")
        c = self.controller()
        c.action = lambda *a: self.actions.append(a)
        c.sink_seen = False
        c._snapshot(((None, None, "other"), auto, False, {}), generation=1)
        self.assertFalse(c.sink_seen, "A failed pactl reading changes nothing")
        self.assertEqual(self.actions, [])

    def test_binding_only_for_a_ready_target_with_seuil_idle(self):
        good = {"bound": False, "hasMac": True, "idle": True, "config": (1, 2, 3)}
        for status, binding in (("unpaired", good), ("ambiguous", good), ("unavailable", good),
                                ("ready", dict(good, idle=False)), ("ready", dict(good, bound=True)),
                                ("ready", dict(good, hasMac=False)), ("ready", {})):
            c = self.controller(status=status)
            c.binding = binding
            c._bind()
        self.assertEqual(self.bound_calls, [])
        c = self.controller()
        c.binding = good
        c._bind()
        c._bind()
        self.assertEqual(self.bound_calls, [NEW], "Once per target and config file")
        c.link.generation = 2
        c._bind()
        self.assertEqual(len(self.bound_calls), 2)

    def test_service_actions_blocked_until_bound(self):
        c = self.controller()
        c.phone_center = c.smart_home = c.quick_share = types.SimpleNamespace(handle_action=lambda *a: False)
        c.auto = dict(installed=True, canRetry=True)
        for bound, status in ((False, "ready"), (True, "unpaired"), (True, "ambiguous")):
            c.binding, c.link.status = {"bound": bound}, status
            c.action("auto", False)
            c.action("retry")
        self.assertEqual(self.ran, [])
        c.binding, c.link.status = {"bound": True}, "ready"
        c.target_generation = 0
        c.action("retry")
        self.assertEqual(self.ran, [], "Bound for an earlier target")


# ---------------------------------------------------------------- fake BlueZ (private bus)

def _fake_classes():
    import dbus
    import dbus.service

    class Root(dbus.service.Object):
        """BlueZ's ObjectManager at "/": lists whatever fake objects are registered."""

        def __init__(self, bus):
            super().__init__(bus, "/")
            self.objects = {}

        @dbus.service.method(OBJECTS, in_signature="", out_signature="a{oa{sa{sv}}}")
        def GetManagedObjects(self):
            return {dbus.ObjectPath(path): obj.managed() for path, obj in self.objects.items()}

        @dbus.service.signal(OBJECTS, signature="oa{sa{sv}}")
        def InterfacesAdded(self, path, interfaces):
            pass

        @dbus.service.signal(OBJECTS, signature="oas")
        def InterfacesRemoved(self, path, interfaces):
            pass

    roots = {}

    def root_for(bus):
        if id(bus) not in roots:
            roots[id(bus)] = Root(bus)
        return roots[id(bus)]

    class Adapter(dbus.service.Object):
        def __init__(self, bus, path="/org/bluez/hci0", powered=True):
            super().__init__(bus, path)
            self.path, self.powered, self.root = path, powered, root_for(bus)
            self.root.objects[path] = self

        def managed(self):
            return {ADAPTER: dbus.Dictionary({"Powered": dbus.Boolean(self.powered)},
                                             signature="sv")}

        @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
        def Get(self, iface, prop):
            return dbus.Boolean(self.powered)

        @dbus.service.signal(dbus.PROPERTIES_IFACE, signature="sa{sv}as")
        def PropertiesChanged(self, iface, changed, invalid):
            pass

        def set_powered(self, value):
            self.powered = value
            self.PropertiesChanged(ADAPTER, {"Powered": dbus.Boolean(value)}, [])

        def remove(self):
            del self.root.objects[self.path]
            self.root.InterfacesRemoved(dbus.ObjectPath(self.path), [ADAPTER])

        def add(self):
            self.root.objects[self.path] = self
            self.root.InterfacesAdded(dbus.ObjectPath(self.path), self.managed())

    class Device(dbus.service.Object):
        """A paired Bluetooth device: Device1, optional Battery1, BlueZ-like signals.

        `present` is a file whose existence is BlueZ's Connected, shared with the fake
        pactl so the audio output follows the link. SPP behaviour: "ok" hands over a
        socketpair, "fail" errors with device data in the message, "silent" never does.
        """

        def __init__(self, bus, address, name, present, manager=None, paired=True,
                     spp="ok", listed=True, **extra):
            self.path = "/org/bluez/hci0/dev_" + address.replace(":", "_")
            super().__init__(bus, self.path)
            self.root = root_for(bus)
            self.props = device_props(address, name, paired=paired, **extra)
            self.present = Path(present)
            self.manager = manager
            self.attempts = []
            self.earbud = None
            self.battery = None
            self.spp = spp
            self.error = None
            self.on_earbud = None   # Called with each new earbud end of the socketpair.
            if listed:
                self.root.objects[self.path] = self

        def device(self):
            props = dict(self.props, Connected=self.present.exists())
            props["UUIDs"] = dbus.Array(props["UUIDs"], signature="s")
            props["Adapter"] = dbus.ObjectPath(props["Adapter"])
            props["Class"] = dbus.UInt32(props["Class"])
            return dbus.Dictionary(props, signature="sv")

        def managed(self):
            found = {DEVICE: self.device()}
            if self.battery is not None:
                found[BATTERY] = dbus.Dictionary({"Percentage": dbus.Byte(self.battery)},
                                                 signature="sv")
            return found

        @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="s", out_signature="a{sv}")
        def GetAll(self, iface):
            if iface == DEVICE:
                return self.device()
            if iface == BATTERY and self.battery is not None:
                return {"Percentage": dbus.Byte(self.battery)}
            raise dbus.DBusException("No such interface " + self.props["Address"],
                                     name="org.freedesktop.DBus.Error.InvalidArgs")

        @dbus.service.signal(dbus.PROPERTIES_IFACE, signature="sa{sv}as")
        def PropertiesChanged(self, iface, changed, invalid):
            pass

        @dbus.service.method(DEVICE, in_signature="s", out_signature="")
        def ConnectProfile(self, uuid):
            from buds4pro import A2DP
            self.attempts.append(str(uuid))
            if uuid == A2DP:
                self.connect_link()
            elif self.spp == "fail":
                # The message carries device data: it must never reach the bridge's output.
                raise dbus.DBusException("br-connection-profile-unavailable "
                                         + self.props["Address"],
                                         name="org.bluez.Error.NotAvailable")
            elif self.spp == "ok" and self.present.exists():
                self.earbud, client = socket.socketpair()
                self.earbud.setblocking(False)
                self.manager.client.NewConnection(
                    dbus.ObjectPath(self.path), dbus.types.UnixFd(client.fileno()),
                    dbus.Dictionary({}, signature="sv"),
                    reply_handler=lambda: None, error_handler=self.failure)
                client.close()
                if self.on_earbud:
                    self.on_earbud(self.earbud)

        def failure(self, error):
            self.error = error

        @dbus.service.method(DEVICE, in_signature="", out_signature="")
        def Disconnect(self):
            self.disconnect_link()

        def connect_link(self, level=None):
            self.present.touch()
            self.PropertiesChanged(DEVICE, {"Connected": True}, [])
            if level is not None:
                self.add_battery(level)

        def disconnect_link(self):
            if self.earbud:
                self.earbud.close()
                self.earbud = None
            self.present.unlink(missing_ok=True)
            self.PropertiesChanged(DEVICE, {"Connected": False}, [])
            self.remove_battery()

        def add_battery(self, level):
            self.battery = level
            self.root.InterfacesAdded(dbus.ObjectPath(self.path), {
                BATTERY: dbus.Dictionary({"Percentage": dbus.Byte(level)}, signature="sv")})

        def set_battery(self, level):
            self.battery = level
            self.PropertiesChanged(BATTERY, {"Percentage": dbus.Byte(level)}, [])

        def invalidate_battery(self):
            self.PropertiesChanged(BATTERY, dbus.Dictionary({}, signature="sv"), ["Percentage"])

        def remove_battery(self):
            if self.battery is not None:
                self.battery = None
                self.root.InterfacesRemoved(dbus.ObjectPath(self.path), [BATTERY])

        def set_paired(self, value):
            self.props["Paired"] = value
            self.PropertiesChanged(DEVICE, {"Paired": dbus.Boolean(value)}, [])

        def add(self):
            """Appears in BlueZ (newly paired from GNOME Settings)."""
            self.root.objects[self.path] = self
            self.root.InterfacesAdded(dbus.ObjectPath(self.path), self.managed())

        def remove(self):
            """Removed from BlueZ ("Forget device")."""
            if self.earbud:
                self.earbud.close()
                self.earbud = None
            self.present.unlink(missing_ok=True)
            self.battery = None
            self.root.objects.pop(self.path, None)
            self.root.InterfacesRemoved(dbus.ObjectPath(self.path), [DEVICE, BATTERY])

    return types.SimpleNamespace(Root=Root, root_for=root_for, Adapter=Adapter, Device=Device)


_FAKES = None


def fakes():
    global _FAKES
    if _FAKES is None:
        _FAKES = _fake_classes()
    return _FAKES


# ----------------------------------------------- old config + Buds2 -> Buds4 Pro end to end

PACTL = """#!/usr/bin/python3
import sys, os, json, signal
from pathlib import Path
home=Path.home()
opts=sys.argv[1:]
log=home/"pactl.log"
sinks=[{"index":1,"name":"built-in","active_port":"analog-output-speaker","properties":{"device.api":"alsa"}}]
for flag, sink in (("connected", os.environ["TEST_SINK"]), ("oldconnected", os.environ["OLD_SINK"])):
    if (home/flag).exists():
        sinks.append({"index":len(sinks)+5,"name":sink})
if opts==['subscribe']:signal.pause()
elif (home/"pactlfail").exists():sys.exit(1)
elif opts==['-f','json','list','sinks']:print(json.dumps(sinks))
elif opts==['get-default-sink']:print((home/"sink").read_text())
elif opts[0]=='set-default-sink':
    (home/"sink").write_text(opts[1])
    with open(log,"a") as f: f.write(opts[1]+"\\n")
else:sys.exit(2)
"""

SYSTEMCTL = """#!/usr/bin/python3
import sys
from pathlib import Path
args=sys.argv[1:]
log=Path.home()/"systemctl.log"
with open(log,"a") as f: f.write(" ".join(args)+"\\n")
if args[:2]==['--user','show']:
    print("LoadState=loaded")
    print("UnitFileState=" + ("enabled" if (Path.home()/"enabled").exists() else "disabled"))
    print("ActiveState=inactive")
else:sys.exit(2)
"""


def extended_status(left, right, place=0x11, case=0, charging=0, hold=0x22, gestures=0x41,
                    noise=1, eq=0, ambient=2):
    """A synthetic Buds4 Pro extended status (0x61) in buds4pro.py's documented layout."""
    from buds4pro import encode
    data = bytearray(44)
    data[0] = 1                      # revision
    data[2], data[3] = left, right
    data[6], data[7] = place, case
    data[9], data[12], data[23] = eq, noise, ambient
    data[10], data[11] = gestures, hold
    data[14:16] = data[16:18] = (359).to_bytes(2, "little")   # a Buds4 Pro colour id
    data[43] = charging
    return encode(0x61, data)


def transition_scenario(directory, with_config=True):
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from buds4pro import SPP, encode
    import buds_features
    from test_bridge import ProfileManager
    from test_buds_bridge import Notifications

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    names = [dbus.service.BusName(n, bus, do_not_queue=True)
             for n in ("org.bluez", "org.freedesktop.Notifications")]
    f = fakes()
    adapter = f.Adapter(bus)
    manager = ProfileManager(bus)
    notes = Notifications(bus)
    # What this computer knows today: only the old Buds2, paired and connected for audio.
    old = f.Device(bus, OLD, "Galaxy Buds2 (1234)", directory / "oldconnected", manager)
    old.connect_link(level=70)
    new = f.Device(bus, NEW, PRO_NAME, directory / "connected", manager, listed=False)
    config_dir = directory / ".config/seuil"
    config_dir.mkdir(parents=True, mode=0o700)
    config = config_dir / "config.toml"
    if with_config:
        config.write_text(CONFIG_TEXT)
        config.chmod(0o600)
    for name, text in (("pactl", PACTL), ("systemctl", SYSTEMCTL)):
        (directory / name).write_text(text)
        (directory / name).chmod(0o700)
    (directory / "sink").write_text("built-in")   # The speakers are playing.
    new_sink = "bluez_output." + NEW.replace(":", "_") + ".1"
    old_sink = "bluez_output." + OLD.replace(":", "_") + ".1"
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK=new_sink, OLD_SINK=old_sink,
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
    proc = subprocess.Popen([sys.executable, "-B", __file__, "--bridge-real", "--shell"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)
    state, events, raw, logs = {}, [], bytearray(), bytearray()
    outputs = []
    history = buds_features.history_path()

    def pump():
        GLib.MainContext.default().iteration(False)
        for device in (old, new):
            if device.error:
                raise device.error
        assert proc.poll() is None, "Bridge exited early"
        chunk = proc.stdout.read() or b""
        outputs.append(chunk)
        raw.extend(chunk)
        logs.extend(proc.stderr.read() or b"")
        while b"\n" in raw:
            line, _, rest = raw.partition(b"\n")
            raw[:] = rest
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
        raise AssertionError((state, events, old.attempts, new.attempts, bytes(logs)))

    def idle(seconds):
        until = time.monotonic() + seconds
        wait_for(lambda: time.monotonic() >= until, seconds + 1)

    def action(key, value=None):
        proc.stdin.write((json.dumps({"action": key, "value": value}) + "\n").encode())
        proc.stdin.flush()

    def sink_log():
        log = directory / "pactl.log"
        return log.read_text().split() if log.exists() else []

    def ctl_log():
        log = directory / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def rows():
        return buds_features.read_history(history)

    try:
        # Startup: the Buds4 Pro aren't paired here yet. Phone, SmartThings and history
        # still work; the old Buds2 are never touched and the speakers keep playing.
        wait_for(lambda: state.get("targetStatus") == "unpaired" and "galaxy" in state)
        assert state["model"] == "Galaxy Buds4 Pro"
        assert state["paired"] is False and state["connected"] is False
        assert state["installed"] is False and state["canRetry"] is False
        assert state["budsBattery"] is None and state["left"] is None
        assert state["noiseOptions"] == ["Off", "Noise cancelling", "Ambient sound", "Adaptive"]
        assert state["eqOptions"][1] == "Bass boost" and state["ambientOptions"][0] == "Level 1"
        assert state["noise"] is None and state["eq"] is None and state["swipeVolume"] is None
        assert "smartHome" in state and isinstance(state["holdOptions"], list)
        for blocked in (("auto", True), ("retry", None), ("connect", None), ("noise", 1),
                        ("output", "buds")):
            action(*blocked)
        idle(.6)
        assert not old.attempts and not new.attempts and not manager.registration
        assert sink_log() == [] and (directory / "sink").read_text() == "built-in"
        assert not any(" enable" in c or " disable" in c or " kill" in c or " start" in c
                       for c in ctl_log()), ctl_log()
        if with_config:
            assert config.read_text() == CONFIG_TEXT, "Not bound without the new target"
        assert "Check Bluetooth" in state["error"]

        # Paired from GNOME Settings after startup, with the speakers playing: the target
        # appears at run time, nothing connects, nothing moves the audio.
        new.add()
        wait_for(lambda: state.get("targetStatus") == "ready" and state["paired"])
        assert state["connected"] is False and not new.attempts
        if with_config:
            # Seuil's config now names the Buds4 Pro: only buds_mac changed, a backup kept.
            wait_for(lambda: f'"{NEW}"' in config.read_text())
            assert config.read_text() == rewrite(CONFIG_TEXT, NEW)
            assert stat.S_IMODE(config.stat().st_mode) == 0o600
            backups = list(config_dir.glob("config.toml.before-buds4pro-*"))
            assert len(backups) == 1 and backups[0].read_text() == CONFIG_TEXT
            assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
            wait_for(lambda: state["installed"] is True)
        else:
            idle(.5)
            assert not config.exists() and state["installed"] is False
        assert not any(" enable" in c or " start" in c for c in ctl_log()), ctl_log()
        assert (directory / "sink").read_text() == "built-in"

        # It connects by itself (case opened), the new output appears: selected once.
        new.connect_link(level=64)
        wait_for(lambda: state["connected"] and state["output"] == "buds")
        assert sink_log() == [new_sink], sink_log()
        wait_for(lambda: state["budsBattery"] == 64 and state["left"] is None)
        assert not old.attempts, "The old Buds2 are never targeted"
        # The settings channel opens on the new target only.
        wait_for(lambda: new.earbud is not None)
        assert new.attempts == [SPP] and manager.registration[0] == SPP
        expect_handshake(new.earbud, wait_for)
        new.earbud.sendall(extended_status(left=77, right=78))
        wait_for(lambda: state["ready"] and state["left"] == 77 and state["right"] == 78)
        assert state["noise"] == 1 and state["eq"] == 0 and state["ambient"] == 2, state
        assert state["budsBattery"] is None, "Real earbud levels win over Battery1"
        wait_for(lambda: rows() and rows()[-1].get("left") == 77)

        # A later manual choice of the speakers holds; steady playback never re-selects.
        action("output", "speaker")
        wait_for(lambda: state["output"] == "speaker" and not state["busy"])
        for _ in range(3):
            action("refresh")
            idle(.3)
        assert sink_log() == [new_sink, "built-in"], sink_log()

        # Earbud levels lost although the settings channel is up: history goes offline.
        new.earbud.sendall(encode(0x60, [1, 0, 0, 1, 1, 0x00, 0, 0]))
        wait_for(lambda: state["left"] is None and state["budsBattery"] == 64)
        new.invalidate_battery()
        wait_for(lambda: state["budsBattery"] is None)
        wait_for(lambda: rows()[-1].get("left") is None and "budsBattery" not in rows()[-1])

        # Removed in GNOME Settings while linked: no stale reading, socket and output dropped.
        new.set_battery(60)
        wait_for(lambda: state["budsBattery"] == 60)
        new.remove()
        wait_for(lambda: state["targetStatus"] == "unpaired" and not state["paired"])
        wait_for(lambda: not state["connected"] and state["budsBattery"] is None)
        assert state["left"] is None and state["linked"] is False and state["ready"] is False
        assert state["installed"] is False and state["canRetry"] is False
        rows_now = rows()
        assert rows_now[-1].get("left") is None and rows_now[-1].get("budsBattery") is None
        action("connect")
        action("auto", True)
        idle(.5)
        assert new.attempts == [SPP] and not old.attempts

        # Two paired Buds4 Pro: ambiguous, never the first or the previous one.
        new.add()
        wait_for(lambda: state["targetStatus"] == "ready")
        twin = f.Device(bus, STRANGER, "Galaxy Buds4 Pro (C3D4)", directory / "twin",
                        manager, listed=False)
        twin.add()
        wait_for(lambda: state["targetStatus"] == "ambiguous" and not state["paired"])
        action("connect")
        idle(.4)
        assert not twin.attempts and new.attempts == [SPP]
        twin.remove()
        wait_for(lambda: state["targetStatus"] == "ready")

        # Adapter gone, and BlueZ restarted: unavailable, then found again.
        adapter.remove()
        wait_for(lambda: state["targetStatus"] == "unavailable" and not state["paired"])
        adapter.add()
        wait_for(lambda: state["targetStatus"] == "ready")
        bus.release_name("org.bluez")
        wait_for(lambda: state["targetStatus"] == "unavailable")
        bus.request_name("org.bluez", dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
        wait_for(lambda: state["targetStatus"] == "ready", 8)

        # Nothing identifying ever reaches the shell or the log.
        text = b"".join(outputs).decode() + logs.decode()
        for address in (NEW, OLD, STRANGER):
            assert address not in text and address.replace(":", "_") not in text, address
        for name in ("A1B2", "C3D4", "Galaxy Buds2"):
            assert name not in text, name
        assert not any(" enable" in c or " start" in c or " kill" in c for c in ctl_log())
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
        for device in (old, new):
            if device.earbud:
                device.earbud.close()


def enabled_scenario(directory):
    """Seuil's service enabled (still on the old earbuds): its config is never touched."""
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from test_bridge import ProfileManager
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName("org.bluez", bus, do_not_queue=True)
    f = fakes()
    adapter = f.Adapter(bus)
    manager = ProfileManager(bus)
    new = f.Device(bus, NEW, PRO_NAME, directory / "connected", manager)
    config_dir = directory / ".config/seuil"
    config_dir.mkdir(parents=True, mode=0o700)
    config = config_dir / "config.toml"
    config.write_text(CONFIG_TEXT)
    (directory / "enabled").touch()
    for tool, text in (("pactl", PACTL), ("systemctl", SYSTEMCTL)):
        (directory / tool).write_text(text)
        (directory / tool).chmod(0o700)
    (directory / "sink").write_text("built-in")
    env = dict(HOME=str(directory), PATH=str(directory), TEST_SINK="none", OLD_SINK="none",
               DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
               DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"])
    proc = subprocess.Popen([sys.executable, "-B", __file__, "--bridge-real", "--shell"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    os.set_blocking(proc.stdout.fileno(), False)
    state, raw = {}, bytearray()

    def wait(seconds, predicate=lambda: False):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            raw.extend(proc.stdout.read() or b"")
            while b"\n" in raw:
                line, _, rest = raw.partition(b"\n")
                raw[:] = rest
                state.update(json.loads(line))
            if predicate():
                return True
            time.sleep(.005)
        return False

    try:
        assert wait(6, lambda: state.get("targetStatus") == "ready"), state
        assert state["auto"] is True and state["installed"] is False
        proc.stdin.write(b'{"action": "auto", "value": false}\n{"action": "retry"}\n')
        proc.stdin.flush()
        wait(1.5)
        assert config.read_text() == CONFIG_TEXT
        assert list(config_dir.glob("config.toml.before-*")) == []
        log = (directory / "systemctl.log").read_text().splitlines()
        assert all(line.startswith("--user show ") for line in log), log
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
        proc.stdout.close()
        del name, adapter, new


class Transition(unittest.TestCase):
    def run_private(self, flag):
        with tempfile.TemporaryDirectory(prefix="buds4pro-e2e-") as folder:
            subprocess.run(["dbus-run-session", "--", sys.executable, "-B", __file__, flag, folder],
                           env={"PATH": "/usr/bin:/bin", "HOME": folder}, check=True, timeout=120)

    def test_old_config_and_buds2_to_paired_buds4_pro_and_removal(self):
        self.run_private("--private")

    def test_without_any_seuil_config(self):
        self.run_private("--private-noconfig")

    def test_config_untouched_while_seuil_is_enabled(self):
        self.run_private("--private-enabled")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--bridge":
        run_bridge(sys.argv[2:])
    elif len(sys.argv) >= 2 and sys.argv[1] == "--bridge-real":
        run_bridge(sys.argv[2:], real_protocol=True)
    elif len(sys.argv) == 3 and sys.argv[1] == "--private":
        transition_scenario(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--private-enabled":
        enabled_scenario(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--private-noconfig":
        transition_scenario(Path(sys.argv[2]), with_config=False)
    else:
        unittest.main()
