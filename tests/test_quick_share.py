# SPDX-License-Identifier: GPL-3.0-or-later
"""Quick Share on a private bus, with stand-ins for Packet, the portals and the phone."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from gi.repository import Gio, GLib

SOURCE = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(SOURCE))

import quick_share as qs  # noqa: E402

PACKET_XML = """<node><interface name="io.github.nozwock.Packet1">
  <property name="DeviceName" type="s" access="read"/><property name="DeviceVisibility" type="b" access="readwrite"/>
</interface></node>"""
ACTIONS_XML = """<node><interface name="org.gtk.Actions"><method name="Activate">
  <arg type="s" direction="in"/><arg type="av" direction="in"/><arg type="a{sv}" direction="in"/></method>
</interface></node>"""
DOCUMENTS_XML = """<node><interface name="org.freedesktop.portal.Documents"><method name="AddFull">
  <arg type="ah" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/>
  <arg type="as" direction="in"/>
  <arg type="as" direction="out"/><arg type="a{sv}" direction="out"/></method></interface></node>"""
CHOOSER_XML = """<node><interface name="org.freedesktop.portal.FileChooser"><method name="OpenFile">
  <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="a{sv}" direction="in"/>
  <arg type="o" direction="out"/></method></interface></node>"""


def interface(xml):
    return Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]


class Peer:
    """A program with its own connection to the private bus."""

    def __init__(self, address):
        self.bus = Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)

    def own(self, name):
        Gio.bus_own_name_on_connection(self.bus, name, Gio.BusNameOwnerFlags.NONE, None, None)

    def close(self):
        if not self.bus.is_closed():
            self.bus.close_sync(None)


class Packet(Peer):
    def __init__(self, address, visible=True):
        super().__init__(address)
        self.visible, self.sent, self.sets = visible, [], []
        self.bus.register_object(qs.APP_PATH, interface(PACKET_XML), None, self._get, self._set)
        self.bus.register_object(qs.APP_PATH + "/Share", interface(ACTIONS_XML), self._activate, None, None)
        self.own(qs.APP)
        self.own(qs.API)

    def _get(self, _bus, _sender, _path, _iface, prop):
        return GLib.Variant("b", self.visible) if prop == "DeviceVisibility" else GLib.Variant("s", " My\nlaptop ")

    def _set(self, _bus, _sender, _path, _iface, _prop, value):
        self.sets.append(value.unpack())
        self.switch(value.unpack())
        return True

    def switch(self, visible):
        self.visible = visible
        self.bus.emit_signal(None, qs.APP_PATH, qs.PROPERTIES, "PropertiesChanged", GLib.Variant(
            "(sa{sv}as)", (qs.API_IFACE, {"DeviceVisibility": GLib.Variant("b", visible)}, [])))

    def _activate(self, _bus, _sender, _path, _iface, _method, params, invocation):
        self.sent.append(params.unpack())
        invocation.return_value(None)


class Documents(Peer):
    def __init__(self, address):
        super().__init__(address)
        self.grants = []
        self.bus.register_object("/org/freedesktop/portal/documents", interface(DOCUMENTS_XML), self._add, None, None)
        self.own(qs.DOCUMENTS)

    def _add(self, _bus, _sender, _path, _iface, _method, params, invocation):
        handles, flags, app, permissions = params.unpack()
        fds = invocation.get_message().get_unix_fd_list()
        names = []
        for handle in handles:
            fd = fds.get(handle)
            names.append(os.readlink(f"/proc/self/fd/{fd}"))
            os.close(fd)
        self.grants.append((names, flags, app, permissions))
        invocation.return_value(GLib.Variant("(asa{sv})", ([f"d{i}" for i in range(len(names))], {})))


class Chooser(Peer):
    def __init__(self, address, answer):
        super().__init__(address)
        self.answer, self.asked = answer, []
        self.bus.register_object("/org/freedesktop/portal/desktop", interface(CHOOSER_XML), self._open, None, None)
        self.own(qs.PORTAL)

    def _open(self, _bus, sender, _path, _iface, _method, params, invocation):
        _parent, title, options = params.unpack()
        self.asked.append((title, options["multiple"]))
        path = f"/org/freedesktop/portal/desktop/request/{sender[1:].replace('.', '_')}/{options['handle_token']}"
        invocation.return_value(GLib.Variant("(o)", (path,)))
        code, uris = self.answer
        self.bus.emit_signal(sender, path, "org.freedesktop.portal.Request", "Response", GLib.Variant(
            "(ua{sv})", (code, {"uris": GLib.Variant("as", uris)} if uris is not None else {})))


class Phone:
    def __init__(self):
        self.packet, self.can_send_files, self.works, self.files = True, True, True, []

    @property
    def state(self):
        return {"packet": self.packet}

    def send_files(self, paths, done):
        self.files.append(paths)
        done(self.works)


class QuickShareTests(unittest.TestCase):
    def setUp(self):
        services = tempfile.TemporaryDirectory(prefix="quick-share-services-")
        self.addCleanup(services.cleanup)
        self.services = Path(services.name)
        self.dbus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.dbus.add_service_dir(services.name)
        self.dbus.up()
        self.addCleanup(self.dbus.stop)
        self.address = self.dbus.get_bus_address()
        tmp = tempfile.TemporaryDirectory(prefix="quick-share-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.settings = self.tmp / "config/quick-share.json"
        self.shots, self.downloads = self.tmp / "Shots", self.tmp / "Down loads"
        self.shots.mkdir()
        self.downloads.mkdir()
        for target, value in (("screenshots", lambda: self.shots), ("folder", lambda _kind: self.downloads)):
            patch = mock.patch.object(qs, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.phone, self.errors = Phone(), []

    def make(self):
        bus = Peer(self.address)
        self.addCleanup(bus.close)
        share = qs.QuickShare(lambda: None, self.errors.append, self.phone, bus.bus, self.settings)
        self.addCleanup(lambda: share._closed or share.stop())
        share.start()
        return share

    def peer(self, kind, *args):
        peer = kind(self.address, *args)
        self.addCleanup(peer.close)
        return peer

    def until(self, check, what):
        end = time.monotonic() + 8
        while not check():
            self.assertLess(time.monotonic(), end, f"{what}; errors: {self.errors}")
            GLib.MainContext.default().iteration(False) or time.sleep(.005)

    def settle(self, seconds=.25):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            GLib.MainContext.default().iteration(False) or time.sleep(.005)

    def file(self, folder, name, age=0, text="x"):
        path = folder / name
        path.write_text(text)
        os.utime(path, (time.time() - age,) * 2)
        return path

    def test_receiving_follows_the_switch_and_packet(self):
        share = self.make()
        packet = self.peer(Packet)
        self.until(lambda: share.state["name"] == "My laptop", "name")
        # Opened by hand while the switch is off: left alone.
        self.settle()
        self.assertEqual((packet.sets, share.state["receive"], share.state["ready"]), ([], False, True))
        packet.switch(False)
        self.until(lambda: not share.state["ready"], "hidden")

        share.handle_action("shareReceive", True)
        self.until(lambda: share.state["ready"], "visible")
        self.assertEqual((packet.sets, share.state["receive"]), ([True], True))
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        # Remembered by the next controller, which makes a hidden Packet visible again.
        share.stop()
        packet.visible = False
        again = self.make()
        self.until(lambda: again.state["ready"], "after a restart")
        self.assertEqual(packet.sets, [True, True])
        # Hidden with Packet's own switch: off here too, and not fought over.
        packet.switch(False)
        self.until(lambda: not again.state["receive"], "switched off in Packet")
        self.settle()
        self.assertEqual(packet.sets, [True, True])

        again.handle_action("shareReceive", True)
        self.until(lambda: again.state["ready"], "on again")
        again.handle_action("shareReceive", False)
        self.until(lambda: packet.visible is False, "off")
        self.assertEqual((again.state["receive"], self.errors), (False, []))

    def test_starting_packet_never_asks_twice_at_once(self):
        # The bus starts this one, like Flatpak's service file does. It is hidden at first, and like
        # Packet 0.7.3 it never answers again after a second request during its start.
        log = self.tmp / "log"
        (self.services / "packet.service").write_text(
            f"[D-BUS Service]\nName={qs.API}\nExec={sys.executable} -B {Path(__file__).resolve()} --packet {log}\n")
        share = self.make()
        self.settle(.1)
        with mock.patch.object(qs, "STARTUP", 1):
            share.handle_action("shareReceive", True)
            self.until(lambda: share.state["ready"], "started and visible")
            share.handle_action("shareReceive", False)
            share.handle_action("shareReceive", True)
            share.handle_action("shareReceive", False)
            self.until(lambda: not share.state["ready"], "hidden")
            self.settle(.3)
        self.assertEqual((share.state["receive"], share.state["name"], self.errors), (False, "Started", []))
        self.assertEqual(log.read_text().split(), ["True", "False"])

    def test_packet_that_stops_is_started_again_but_not_forever(self):
        with mock.patch.object(GLib, "timeout_add_seconds", lambda _s, call: GLib.timeout_add(20, call)):
            share = self.make()
            started = []
            share._start_packet = lambda: started.append(True)
            share._receive = share._wanted = True
            packet = self.peer(Packet, True)
            self.until(lambda: share._running, "running")
            self.settle(.1)
            started.clear()
            share._restarts.clear()
            for _ in range(5):
                packet.close()
                self.until(lambda: not share._running, "gone")
                self.settle(.1)
                packet = self.peer(Packet, True)
                self.until(lambda: share._running, "back")
            self.assertEqual(started, [True] * qs.RESTARTS)
            share._receive, share._wanted = False, None
            share._restarts.clear()
            packet.close()
            self.until(lambda: not share._running, "gone for good")
            self.settle(.1)
            self.assertEqual(len(started), qs.RESTARTS)

    def test_nearby_files_are_granted_first(self):
        share, packet, documents = self.make(), self.peer(Packet), self.peer(Documents)
        one, two = self.file(self.tmp, "a b?#.txt"), self.file(self.downloads, "ü.pdf")
        share.handle_action("sharePaths", {"to": "nearby", "uris": [one.as_uri(), two.as_uri()]})
        self.until(lambda: packet.sent, "sent")
        self.assertEqual(documents.grants, [([str(one), str(two)], 1, qs.APP, ["read"])])
        inside = f"/run/user/{os.getuid()}/doc"
        self.assertEqual(packet.sent, [("send-files", [[f"{inside}/d0/a b?#.txt", f"{inside}/d1/ü.pdf"]], {})])
        self.until(lambda: share.state["sent"] == "copied:1", "confirmed")
        self.assertEqual((self.phone.files, self.errors), ([], []))

    def test_latest_is_only_what_was_shown(self):
        share = self.make()
        self.file(self.shots, "old.png", 50)
        self.file(self.downloads, "report.pdf", 50)
        for name, text in (("film.mkv.crdownload", "x"), (".hidden", "x"), ("empty.zip", "")):
            self.file(self.downloads, name, 0, text)
        (self.downloads / "folder").mkdir()
        self.assertEqual((share.state["screenshot"], share.state["download"]), ("", ""))
        share.handle_action("shareLook")
        self.until(lambda: share.state["screenshot"] == "old.png", "found")
        self.assertEqual(share.state["download"], "report.pdf")
        share.handle_action("shareLatest", {"to": "phone", "what": "download", "name": "report.pdf"})
        self.assertEqual((self.phone.files, share.state["sent"]),
                         ([[str(self.downloads / "report.pdf")]], "download:1"))

        # A name that was never shown, or a file that is gone, is not sent.
        share.handle_action("shareLatest", {"to": "phone", "what": "screenshot", "name": "other.png"})
        (self.shots / "old.png").unlink()
        share.handle_action("shareLatest", {"to": "phone", "what": "screenshot", "name": "old.png"})
        self.assertEqual((len(self.phone.files), len(self.errors)), (1, 2))
        self.until(lambda: share.state["screenshot"] == "", "looked again")

    def test_choosing_files(self):
        file = self.file(self.tmp, "x.txt")
        chooser = self.peer(Chooser, (0, [file.as_uri()]))
        share = self.make()
        share.handle_action("shareChoose", {"to": "phone"})
        share.handle_action("shareChoose", {"to": "phone"})  # one window at a time
        self.until(lambda: self.phone.files, "chosen")
        self.assertEqual((self.phone.files, chooser.asked), ([[str(file)]], [("Send to your phone", True)]))
        for answer, errors in (((1, None), 0), ((0, [self.tmp.as_uri()]), 1), ((0, ["https://example.com/a"]), 2)):
            chooser.answer = answer
            asked = len(chooser.asked)
            share.handle_action("shareChoose", {"to": "phone"})
            self.until(lambda: len(chooser.asked) > asked and not share._choosing, "answered")
            self.assertEqual((len(self.phone.files), len(self.errors)), (1, errors), answer)

    def test_copied_hidden_files_stay_here(self):
        share = self.make()
        (self.tmp / ".ssh").mkdir()
        key = self.file(self.tmp / ".ssh", "id_rsa")
        link = self.tmp / "holiday.jpg"
        link.symlink_to(key)
        good = self.file(self.tmp, "ok.txt")
        # Links to files that are not hidden either: the question named the link, not the file.
        (self.tmp / "photo.jpg").symlink_to(good)
        (self.tmp / "Pictures").symlink_to(self.downloads)
        self.file(self.downloads, "taxes.pdf")
        links = [self.tmp / "photo.jpg", self.tmp / "Pictures/taxes.pdf", self.downloads / "../ok.txt"]
        for uris in ([key], [link], [good, key], [self.file(self.tmp, ".env")], *([u] for u in links)):
            self.errors.clear()
            share.handle_action("sharePaths", {"to": "phone", "uris": [u.as_uri() for u in uris]})
            self.assertEqual((len(self.errors), self.phone.files), (1, []), uris)
        # The one hidden place it does send from: the menu's own copy of a copied picture.
        cache = self.tmp / ".cache"
        with mock.patch.object(GLib, "get_user_cache_dir", lambda: str(cache)):
            picture = Path(qs.copied_picture())
            picture.parent.mkdir(parents=True)
            picture.symlink_to(key)
            share.handle_action("sharePaths", {"to": "phone", "uris": [picture.as_uri()]})
            self.assertEqual(self.phone.files, [])
            picture.unlink()
            picture.write_text("x")
            share.handle_action("sharePaths", {"to": "phone", "uris": [picture.as_uri()]})
            self.assertEqual(self.phone.files, [[str(picture)]])

    def test_refuses_what_it_cannot_do(self):
        share = self.make()
        good = self.file(self.tmp, "x.txt").as_uri()
        self.assertFalse(share.handle_action("phoneRing"))
        bad = [("sharePaths", {"to": "phone", "uris": u}) for u in (
            None, [], good, [self.tmp.as_uri()], ["file:///no/such"], ["http://a/b"], [good, 3], [good] * 101,
            ["file:///tmp/%00"], [good + "?/cute.png"], [good + "#/cute.png"], [good + "\n"])]
        bad += [("sharePaths", {"to": "moon", "uris": [good]}), ("shareChoose", None), ("shareReceive", 1),
                ("shareLatest", {"to": "phone", "what": "passwords", "name": "x"}),
                ("sharePaths", {"to": "phone", "uris": [good] * (qs.MAX_PHONE + 1)})]
        for name, value in bad:
            self.errors.clear()
            self.assertTrue(share.handle_action(name, value))
            self.assertEqual(len(self.errors), 1, (name, value))
        self.phone.can_send_files = self.phone.packet = False
        for name, value in (("sharePaths", {"to": "phone", "uris": [good]}), ("shareReceive", True),
                            ("sharePaths", {"to": "nearby", "uris": [good]})):
            self.errors.clear()
            share.handle_action(name, value)
            self.assertEqual(len(self.errors), 1, name)
        self.assertEqual((self.phone.files, self.settings.exists()), ([], False))
        # Nothing to talk to: an error, no hang. A phone that refuses says so.
        self.phone.can_send_files = self.phone.packet = True
        self.errors.clear()
        share.handle_action("sharePaths", {"to": "nearby", "uris": [good]})
        self.until(lambda: self.errors, "no portal")
        self.phone.works = False
        share.handle_action("sharePaths", {"to": "phone", "uris": [good]})
        self.assertEqual((self.errors[-1], share.state["sent"]), ("Couldn’t send to the phone.", ""))
        share.stop()
        self.assertFalse(share.handle_action("shareLook"))


class FolderTests(unittest.TestCase):
    def test_never_offers_the_home_folder(self):
        with mock.patch.object(GLib, "get_user_special_dir", lambda _k: str(Path.home())):
            self.assertIsNone(qs.folder(GLib.UserDirectory.DIRECTORY_DOWNLOAD))
            self.assertIsNone(qs.screenshots())
        self.assertIsNone(qs.newest(None))
        self.assertIsNone(qs.newest(Path("/no/such/folder")))


def play_packet(log):
    """A Packet that sets itself up for half a second and locks up on a second request until then."""
    began, state = time.monotonic(), {"visible": False, "asked": 0, "stuck": False}
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(_bus, _sender, _path, _iface, method, params, invocation):
        if method == "Set":
            state["asked"] += 1
            state["stuck"] |= state["asked"] > 1 and time.monotonic() - began < .5
        if state["stuck"]:
            return
        if method == "GetAll":
            invocation.return_value(GLib.Variant("(a{sv})", ({
                "DeviceName": GLib.Variant("s", "Started"),
                "DeviceVisibility": GLib.Variant("b", state["visible"])},)))
            return
        state["visible"] = params.unpack()[2]
        with open(log, "a") as out:
            print(state["visible"], file=out)
        invocation.return_value(None)

    bus.register_object(qs.APP_PATH, interface("""<node><interface name="org.freedesktop.DBus.Properties">
      <method name="GetAll"><arg type="s" direction="in"/><arg type="a{sv}" direction="out"/></method>
      <method name="Set"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
      </method></interface></node>"""), call, None, None)
    Gio.bus_own_name_on_connection(bus, qs.API, Gio.BusNameOwnerFlags.NONE, None, None)
    loop = GLib.MainLoop()
    bus.connect("closed", lambda *_: loop.quit())
    GLib.timeout_add_seconds(30, loop.quit)
    loop.run()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--packet"]:
        play_packet(sys.argv[2])
    else:
        unittest.main()
