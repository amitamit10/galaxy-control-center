# SPDX-License-Identifier: GPL-3.0-or-later
"""Music playing on the phone, as Zorin Connect mirrors it, on a private session bus."""
from pathlib import Path
import sys
import time
import unittest

from gi.repository import Gio, GLib

SOURCE = Path(__file__).resolve().parent.parent / "galaxy-buds@seuil.local"
sys.path.insert(0, str(SOURCE))

from phone_media import PATH, PLAYER, PREFIX, PhoneMedia  # noqa: E402

PHONE = "Amy's S26 Ultra"
XML = f"""<node><interface name="{PLAYER}">
  <method name="PlayPause"/><method name="Next"/><method name="Previous"/>
  <property name="PlaybackStatus" type="s" access="read"/><property name="Metadata" type="a{{sv}}" access="read"/>
  <property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/>
  <property name="CanPlay" type="b" access="read"/><property name="CanPause" type="b" access="read"/>
</interface></node>"""


class Player:
    """One mirrored player with its own bus connection, like a Zorin Connect export."""

    def __init__(self, address, name, title, playing=True, artist=("Artist",)):
        self.calls = []
        self.reads = 0
        self.props = {
            "PlaybackStatus": GLib.Variant("s", "Playing" if playing else "Stopped"),
            "Metadata": GLib.Variant("a{sv}", {"xesam:title": GLib.Variant("s", title),
                                               "xesam:artist": GLib.Variant("as", artist)}),
            "CanGoNext": GLib.Variant("b", True), "CanGoPrevious": GLib.Variant("b", False),
            "CanPlay": GLib.Variant("b", True), "CanPause": GLib.Variant("b", True)}
        self.bus = Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], self._call,
                                 self._get, None)
        self.owner = Gio.bus_own_name_on_connection(self.bus, name, Gio.BusNameOwnerFlags.NONE, None, None)

    def _get(self, _bus, _sender, _path, _iface, prop):
        self.reads += prop == "PlaybackStatus"
        return self.props[prop]

    def _call(self, _bus, _sender, _path, _iface, method, _params, invocation):
        self.calls.append(method)
        invocation.return_value(None)

    def change(self, **props):
        self.props.update(props)
        self.bus.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                             GLib.Variant("(sa{sv}as)", (PLAYER, props, [])))

    def close(self):
        self.bus.close_sync(None)


class PhoneMediaTests(unittest.TestCase):
    def setUp(self):
        self.dbus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.dbus.up()
        self.addCleanup(self.dbus.stop)
        self.address = self.dbus.get_bus_address()
        self.changes = self.errors = 0
        bus = Gio.DBusConnection.new_for_address_sync(
            self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
            Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.media = PhoneMedia(self._changed, bus)
        self.addCleanup(bus.close_sync, None)
        self.addCleanup(self.media.stop)

    def _changed(self):
        self.changes += 1

    def _failed(self):
        self.errors += 1

    def player(self, app, title, phone="AmysS26Ultra", **kwargs):
        player = Player(self.address, f"{PREFIX}.{phone}{app}", title, **kwargs)
        self.addCleanup(lambda: player.bus.is_closed() or player.close())
        return player

    def until(self, check, what):
        end = time.monotonic() + 5
        while not check():
            self.assertLess(time.monotonic(), end, what)
            GLib.MainContext.default().iteration(False) or time.sleep(.005)

    def title(self):
        return (self.media.state(PHONE) or {}).get("title")

    def test_follows_the_player_and_controls_it(self):
        spotify = self.player("Spotify", "One")  # already there at the start
        self.media.start()
        self.until(lambda: self.title() == "One", "first song")
        self.assertEqual(self.media.state(PHONE), {"title": "One", "artist": "Artist", "playing": True,
                                                   "next": True, "previous": False, "toggle": True})
        self.assertIsNone(self.media.state("Pixel 8"), "another phone's music is never shown")
        self.assertIsNone(self.media.state(""))

        self.media.control(PHONE, "phoneMediaToggle", self._failed)
        self.media.control(PHONE, "phoneMediaNext", self._failed)
        self.until(lambda: spotify.calls == ["PlayPause", "Next"], "commands")
        self.media.control(PHONE, "phoneMediaPrevious", self._failed)  # the player cannot do that
        self.assertEqual(self.errors, 1)
        self.media.control("Pixel 8", "phoneMediaToggle", self._failed)
        self.assertEqual(self.errors, 2)

        spotify.change(PlaybackStatus=GLib.Variant("s", "Stopped"))
        self.until(lambda: self.media.state(PHONE)["playing"] is False, "pause")
        self.assertEqual(self.title(), "One", "a paused song stays")

        # Same reading again: nothing to redraw.
        before = self.changes
        spotify.change(PlaybackStatus=GLib.Variant("s", "Stopped"))
        deadline = time.monotonic() + .2
        while time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
        self.assertEqual(self.changes, before)

        # Volume and position change all the time and are not shown: no reading for them.
        reads = spotify.reads
        spotify.change(Volume=GLib.Variant("d", .5), Position=GLib.Variant("x", 1000))
        spotify.change(CanGoNext=GLib.Variant("b", False))
        self.until(lambda: self.media.state(PHONE)["next"] is False, "next off")
        self.assertEqual(spotify.reads, reads + 1)

        spotify.close()
        self.until(lambda: self.media.state(PHONE) is None, "player gone")
        self.assertEqual(spotify.calls, ["PlayPause", "Next"])

    def test_the_playing_app_wins_and_text_is_bounded(self):
        self.media.start()
        youtube = self.player("YouTube", "Video", playing=False)
        self.until(lambda: self.title() == "Video", "paused video")
        self.player("Spotify", "Song\n" + "x" * 500, artist=("A", "B"))
        self.until(lambda: (self.title() or "").startswith("Song x"), "playing song")
        state = self.media.state(PHONE)
        self.assertEqual((len(state["title"]), state["artist"]), (120, "A, B"))
        youtube.change(PlaybackStatus=GLib.Variant("s", "Stopped"), CanGoNext=GLib.Variant("b", False))
        self.until(lambda: self.media._players[f"{PREFIX}.AmysS26UltraYouTube"]["next"] is False, "video change")
        self.assertTrue(self.title().startswith("Song"), "a paused app never replaces the playing one")

        self.media.stop()
        self.assertIsNone(self.media.state(PHONE))
        before = self.changes
        youtube.change(PlaybackStatus=GLib.Variant("s", "Playing"))
        self.player("Other", "Later")
        deadline = time.monotonic() + .2
        while time.monotonic() < deadline:
            GLib.MainContext.default().iteration(False)
        self.assertEqual(self.changes, before, "silent after stop")


if __name__ == "__main__":
    unittest.main()
