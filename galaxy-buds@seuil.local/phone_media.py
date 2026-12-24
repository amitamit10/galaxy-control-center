# SPDX-License-Identifier: GPL-3.0-or-later
"""What the phone is playing. Zorin Connect mirrors the phone's players on the session bus."""

from __future__ import annotations

import re
from typing import Any, Callable

from gi.repository import Gio, GLib

PREFIX = "org.mpris.MediaPlayer2.ZorinConnect"
PATH = "/org/mpris/MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
PROPERTIES = "org.freedesktop.DBus.Properties"
COMMANDS = {"phoneMediaToggle": "PlayPause", "phoneMediaNext": "Next", "phoneMediaPrevious": "Previous"}
SHOWN = {"Metadata", "PlaybackStatus", "CanGoNext", "CanGoPrevious", "CanPlay", "CanPause"}
MAX_PLAYERS = 8
MAX_TEXT = 120


def _text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        value = ", ".join(v for v in value if isinstance(v, str))
    return " ".join(value.split())[:MAX_TEXT] if isinstance(value, str) else ""


class PhoneMedia:
    """Follows the mirrored players without ever starting, stopping or polling one by itself."""

    def __init__(self, on_change: Callable[[], None], bus: Gio.DBusConnection | None = None) -> None:
        self._on_change = on_change
        self._bus = bus
        self._cancel = Gio.Cancellable()
        self._subs: dict[str, int] = {}
        self._players: dict[str, dict[str, Any]] = {}
        self._names_sub = 0

    def start(self) -> None:
        if self._names_sub or self._cancel.is_cancelled():
            return
        if self._bus is None:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._names_sub = self._bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus",
            PREFIX, Gio.DBusSignalFlags.MATCH_ARG0_NAMESPACE, self._owner_changed)
        self._bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames",
                       None, None, Gio.DBusCallFlags.NONE, 5000, self._cancel, self._listed)

    def stop(self) -> None:
        self._cancel.cancel()
        for name in list(self._subs):
            self._forget(name)
        if self._names_sub:
            self._bus.signal_unsubscribe(self._names_sub)
            self._names_sub = 0

    def _listed(self, bus, result) -> None:
        try:
            names = bus.call_finish(result).unpack()[0]
        except GLib.Error:
            return
        for name in names:
            if name.startswith(PREFIX + "."):
                self._follow(name)

    def _owner_changed(self, _bus, _sender, _path, _iface, _signal, params) -> None:
        name, _old, owner = params.unpack()
        known = name in self._players
        self._forget(name)
        if owner:
            self._follow(name)
        elif known:
            self._on_change()

    def _forget(self, name: str) -> None:
        self._players.pop(name, None)
        if name in self._subs:
            self._bus.signal_unsubscribe(self._subs.pop(name))

    def _follow(self, name: str) -> None:
        if name in self._subs or len(self._subs) >= MAX_PLAYERS or self._cancel.is_cancelled():
            return
        def changed(_bus, _sender, _path, _iface, _signal, params) -> None:
            _player, new, invalidated = params.unpack()
            if not SHOWN.isdisjoint([*new, *invalidated]):  # not for volume or position
                self._read(name)

        self._subs[name] = self._bus.signal_subscribe(
            name, PROPERTIES, "PropertiesChanged", PATH, PLAYER, Gio.DBusSignalFlags.NONE, changed)
        self._read(name)

    def _read(self, name: str) -> None:
        def done(bus, result) -> None:
            try:
                raw = bus.call_finish(result).unpack()[0]
            except GLib.Error:
                return
            if name not in self._subs:
                return
            meta = raw.get("Metadata")
            meta = meta if isinstance(meta, dict) else {}
            player = {"title": _text(meta.get("xesam:title")), "artist": _text(meta.get("xesam:artist")),
                      "playing": raw.get("PlaybackStatus") == "Playing",
                      "next": raw.get("CanGoNext") is True, "previous": raw.get("CanGoPrevious") is True,
                      "toggle": raw.get("CanPlay") is True or raw.get("CanPause") is True}
            if player != self._players.get(name):
                # Last changed goes last, so a pause keeps showing what was just playing.
                self._players.pop(name, None)
                self._players[name] = player
                self._on_change()

        self._bus.call(name, PATH, PROPERTIES, "GetAll", GLib.Variant("(s)", (PLAYER,)), None,
                       Gio.DBusCallFlags.NO_AUTO_START, 5000, self._cancel, done)

    def _current(self, device_name: str) -> str | None:
        # Zorin Connect names a player after the phone and the app, letters and digits only.
        start = f"{PREFIX}." + re.sub(r"\W", "", device_name, flags=re.ASCII)
        if start == f"{PREFIX}.":
            return None
        mine = [n for n, p in self._players.items() if n.startswith(start) and p["title"]]
        return next((n for n in reversed(mine) if self._players[n]["playing"]), mine[-1] if mine else None)

    def state(self, device_name: str) -> dict[str, Any] | None:
        name = self._current(device_name)
        return dict(self._players[name]) if name else None

    def control(self, device_name: str, action: str, on_error: Callable[[], None]) -> None:
        name = self._current(device_name)
        need = {"phoneMediaToggle": "toggle", "phoneMediaNext": "next", "phoneMediaPrevious": "previous"}[action]
        if name is None or not self._players[name][need]:
            on_error()
            return

        def done(bus, result) -> None:
            try:
                bus.call_finish(result)
            except GLib.Error as error:
                if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    on_error()

        self._bus.call(name, PATH, PLAYER, COMMANDS[action], None, None,
                       Gio.DBusCallFlags.NO_AUTO_START, 5000, self._cancel, done)
