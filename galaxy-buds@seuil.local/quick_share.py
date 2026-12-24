# SPDX-License-Identifier: GPL-3.0-or-later
"""Sending and receiving files: Quick Share through Packet, or straight to the paired phone.

Packet runs in a Flatpak sandbox and can open only what is in Downloads. Every other file is
granted to it, read only and for this session, through the document portal.
"""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from gi.repository import Gio, GLib

from buds_features import _load, _save, config_dir

APP = "io.github.nozwock.Packet"
APP_PATH = "/io/github/nozwock/Packet"
API = APP + ".Api"
API_IFACE = "io.github.nozwock.Packet1"
PROPERTIES = "org.freedesktop.DBus.Properties"
PORTAL = "org.freedesktop.portal.Desktop"
DOCUMENTS = "org.freedesktop.portal.Documents"
ACTIONS = frozenset({"shareLook", "shareReceive", "shareChoose", "shareLatest", "sharePaths", "shareFolder",
                     "shareInstall"})
TARGETS = ("phone", "nearby")
MAX_FILES = 100
MAX_PHONE = 25  # each one is a transfer of its own
# What a browser or this app is still writing is not a finished download.
PARTIAL = (".crdownload", ".part", ".partial", ".tmp", ".download")
RESTARTS, RESTART_WINDOW = 3, 600
STARTUP = 3  # seconds in which Packet is still setting itself up


def newest(folder: Path | None) -> Path | None:
    """The newest finished, visible file directly in `folder`."""
    best, when = None, -1.0
    try:
        with os.scandir(folder or "") as entries:
            for entry in entries:
                if entry.name.startswith(".") or entry.name.lower().endswith(PARTIAL):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    info = entry.stat()
                except OSError:
                    continue
                stamp = max(info.st_mtime, info.st_ctime)
                if info.st_size and stamp > when:
                    best, when = Path(entry.path), stamp
    except OSError:
        return None
    return best


def folder(kind: GLib.UserDirectory) -> Path | None:
    path = GLib.get_user_special_dir(kind)
    # Without a folder of its own GLib answers with the home folder: never offer that.
    return Path(path) if path and Path(path) != Path.home() else None


def screenshots() -> Path | None:
    pictures = folder(GLib.UserDirectory.DIRECTORY_PICTURES)
    return pictures / "Screenshots" if pictures else None


def local_files(uris: Any) -> list[str] | None:
    """Paths of up to MAX_FILES existing regular files given as file:// addresses, or None."""
    if not isinstance(uris, list) or not 0 < len(uris) <= MAX_FILES:
        return None
    paths = []
    for uri in uris:
        # A plain ? or # would end the path here but not everywhere: names have them as %3F and %23.
        if not isinstance(uri, str) or not uri.startswith("file:///") or not uri.isprintable() or set("?#") & set(uri):
            return None
        path = unquote(urlsplit(uri).path)
        if "\0" in path or not os.path.isfile(path):
            return None
        paths.append(path)
    return paths


def copied_picture() -> str:
    """Where the menu keeps a copied picture (share_view.js)."""
    return os.path.join(GLib.get_user_cache_dir(), "galaxy-buds-seuil", "Copied picture.png")


def is_hidden(path: str) -> bool:
    """A hidden file or in a hidden folder, where keys, passwords and settings are kept."""
    return any(part.startswith(".") for part in Path(path).parts)


class QuickShare:
    """`phone` is the PhoneCenter: it knows the paired phone and can hand it a file."""

    def __init__(self, on_update: Callable[[], None], on_error: Callable[[str], None], phone: Any,
                 bus: Gio.DBusConnection | None = None, settings: Path | None = None) -> None:
        self._update, self._error, self._phone, self._bus = on_update, on_error, phone, bus
        self._path = settings or config_dir() / "quick-share.json"
        saved = _load(self._path)
        self._receive = isinstance(saved, dict) and saved.get("receive") is True
        self._wanted: bool | None = True if self._receive else None  # what Packet still has to become
        self._running = self._starting = self._setting = False
        self._visible: bool | None = None
        self._since = self._asked_at = 0.0
        self._asked: bool | None = None
        self._early = 0
        self._name = ""
        self._latest: dict[str, Path | None] = {"screenshot": None, "download": None}
        self._sent = 0
        self._what = ""
        self._choosing = False
        self._closed = False
        self._watch = self._changed = self._retry = 0
        self._restarts: list[float] = []
        self._cancel = Gio.Cancellable()

    # ---- life

    def start(self) -> None:
        if self._bus is None:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._changed = self._bus.signal_subscribe(API, PROPERTIES, "PropertiesChanged", APP_PATH, API_IFACE,
                                                   Gio.DBusSignalFlags.NONE, self._properties_changed)
        self._watch = Gio.bus_watch_name_on_connection(self._bus, API, Gio.BusNameWatcherFlags.NONE,
                                                       self._appeared, self._vanished)

    def stop(self) -> None:
        self._closed = True
        self._cancel.cancel()
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
        if self._changed:
            self._bus.signal_unsubscribe(self._changed)
        if self._retry:
            GLib.source_remove(self._retry)
        self._watch = self._changed = self._retry = 0

    @property
    def state(self) -> dict[str, Any]:
        galaxy = self._phone.state
        return {
            "packet": galaxy["packet"],
            "phone": self._phone.can_send_files,
            "receive": self._receive and galaxy["packet"],
            "ready": self._running and self._visible is True,
            "name": self._name,
            "screenshot": self._latest["screenshot"].name if self._latest["screenshot"] else "",
            "download": self._latest["download"].name if self._latest["download"] else "",
            "sent": f"{self._what}:{self._sent}" if self._sent else "",
        }

    # ---- Packet

    def _appeared(self, _bus: Any, _name: str, _owner: str) -> None:
        self._running, self._since, self._early = True, time.monotonic(), 0

        def done(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            try:
                self._read(bus.call_finish(result).unpack()[0])
            except GLib.Error:
                return
            # Switched on here, Packet has to be visible. Switched off, it is left the way the
            # user has it: they may have opened it by hand to receive something.
            self._apply()
            self._changed_state()

        self._call(API, APP_PATH, PROPERTIES, "GetAll", GLib.Variant("(s)", (API_IFACE,)), done)

    def _vanished(self, _bus: Any, _name: str) -> None:
        was, self._running, self._visible, self._setting = self._running, False, None, False
        if self._receive and not self._closed and not self._starting:
            # Closing Packet's window can end it. Receiving stays on until it is switched off here,
            # but something that keeps stopping is left alone.
            now = time.monotonic()
            self._restarts = [t for t in self._restarts if now - t < RESTART_WINDOW]
            if len(self._restarts) < RESTARTS:
                self._restarts.append(now)
                self._later(3)
        if was:
            self._changed_state()

    def _later(self, seconds: int) -> None:
        if self._retry:
            GLib.source_remove(self._retry)
        self._retry = GLib.timeout_add_seconds(seconds, self._again)

    def _again(self) -> bool:
        self._retry = 0
        self._apply()
        return GLib.SOURCE_REMOVE

    def _properties_changed(self, _bus, _sender, _path, _iface, _signal, params) -> None:
        self._read(params.unpack()[1])
        ours = self._asked is False and time.monotonic() - self._asked_at < STARTUP
        if self._receive and self._visible is False and not ours:
            # Hidden with Packet's own switch: that counts here too.
            self._receive, self._wanted = False, None
            _save(self._path, {"receive": False})
        self._changed_state()

    def _read(self, values: dict[str, Any]) -> None:
        if isinstance(values.get("DeviceVisibility"), bool):
            self._visible = values["DeviceVisibility"]
        if isinstance(values.get("DeviceName"), str):
            self._name = " ".join(values["DeviceName"].split())[:64]

    def _apply(self) -> None:
        """Brings Packet to what was switched here, starting it without a window if needed.

        One request at a time, and at most one while Packet starts: a second one then makes it
        hang for good (0.7.3 holds a lock its own start-up waits for).
        """
        if self._closed or self._wanted is None or self._setting or self._starting:
            return
        if not self._running:
            if self._wanted and self._phone.state["packet"]:
                self._start_packet()
            return
        if self._visible is None:
            return  # _appeared() is asking
        if self._visible == self._wanted:
            if self._wanted is False:
                self._wanted = None  # done: what the user does in Packet from now on is theirs
            return
        if self._early and time.monotonic() - self._since < STARTUP:
            self._later(STARTUP)
            return
        self._early += 1
        self._setting, on = True, self._wanted
        self._asked, self._asked_at = on, time.monotonic()

        def done(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            self._setting = False
            try:
                bus.call_finish(result)
                self._visible = on
                self._apply()  # switched again meanwhile
            except GLib.Error as error:
                self._failed(error)
            self._changed_state()

        self._call(API, APP_PATH, PROPERTIES, "Set", GLib.Variant(
            "(ssv)", (API_IFACE, "DeviceVisibility", GLib.Variant("b", on))), done)

    def _start_packet(self) -> None:
        def done(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            self._starting = False
            try:
                bus.call_finish(result)
            except GLib.Error as error:
                self._failed(error)
            self._apply()
            self._changed_state()

        self._starting = True
        self._call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "StartServiceByName",
                   GLib.Variant("(su)", (API, 0)), done)

    def _failed(self, error: GLib.Error) -> None:
        if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
            self._wanted = None  # not again by itself: the switch or the next sign-in tries once more
            self._error("Couldn’t reach Packet for Quick Share.")

    # ---- sending

    def _send(self, what: str, target: str, paths: list[str]) -> None:
        if target == "phone":
            if len(paths) > MAX_PHONE:
                self._error(f"Send up to {MAX_PHONE} files at a time to the phone.")
                return
            self._phone.send_files(paths, lambda ok: self._done(what) if ok
                                   else self._error("Couldn’t send to the phone."))
            return

        def failed() -> None:
            self._error("Couldn’t open Quick Share.")

        def granted(names: list[str] | None) -> None:
            if names is None:
                failed()
                return

            def done(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
                try:
                    bus.call_finish(result)
                    self._done(what)
                except GLib.Error:
                    failed()

            self._call(APP, APP_PATH + "/Share", "org.gtk.Actions", "Activate", GLib.Variant(
                "(sava{sv})", ("send-files", [GLib.Variant("as", names)], {})), done, start=True)

        self._grant(paths, granted)

    def _grant(self, paths: list[str], done: Callable[[list[str] | None], None]) -> None:
        """Lets Packet read `paths`; answers with the names it sees them under."""
        fds, handles = Gio.UnixFDList(), []
        try:
            for path in paths:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
                try:
                    handles.append(fds.append(fd))
                finally:
                    os.close(fd)
        except (OSError, GLib.Error):
            done(None)
            return

        def finished(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            try:
                ids = bus.call_with_unix_fd_list_finish(result)[0].unpack()[0]
            except GLib.Error:
                done(None)
                return
            # The sandbox always has them there, whatever the folder is called outside.
            inside = f"/run/user/{os.getuid()}/doc"
            done([f"{inside}/{i}/{os.path.basename(p)}" if i else p for i, p in zip(ids, paths)])

        # 1: reuse an earlier grant. Without 2 it ends with the session.
        self._bus.call_with_unix_fd_list(
            DOCUMENTS, "/org/freedesktop/portal/documents", DOCUMENTS, "AddFull",
            GLib.Variant("(ahusas)", (handles, 1, APP, ["read"])), None, Gio.DBusCallFlags.NONE, 15000, fds,
            self._cancel, finished)

    def _done(self, what: str) -> None:
        self._sent += 1
        self._what = what
        self._changed_state()

    def _choose(self, target: str) -> None:
        """The desktop's own file chooser. Sends what was picked; closing it sends nothing."""
        if self._choosing:
            return
        self._choosing = True
        token = f"galaxy{GLib.random_int()}"
        sender = self._bus.get_unique_name()[1:].replace(".", "_")
        watch = 0

        def over() -> None:
            self._choosing = False
            self._bus.signal_unsubscribe(watch)

        def answered(_bus, _sender, _path, _iface, _signal, params) -> None:
            over()
            code, results = params.unpack()
            if code != 0:
                return
            paths = local_files(results.get("uris"))
            if paths is None:
                self._error(f"Pick up to {MAX_FILES} files on this laptop. Folders can’t be sent.")
            else:
                self._send("choose", target, paths)

        def asked(bus: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            try:
                bus.call_finish(result)
            except GLib.Error:
                over()
                self._error("Couldn’t open the file chooser.")

        watch = self._bus.signal_subscribe(
            PORTAL, "org.freedesktop.portal.Request", "Response",
            f"/org/freedesktop/portal/desktop/request/{sender}/{token}", None, Gio.DBusSignalFlags.NONE, answered)
        self._call(PORTAL, "/org/freedesktop/portal/desktop", "org.freedesktop.portal.FileChooser", "OpenFile",
                   GLib.Variant("(ssa{sv})", ("", "Send to " + self._target_name(target), {
                       "handle_token": GLib.Variant("s", token), "multiple": GLib.Variant("b", True),
                       "accept_label": GLib.Variant("s", "Send")})), asked, start=True)

    def _target_name(self, target: str) -> str:
        return "your phone" if target == "phone" else "a nearby device"

    def _look(self) -> None:
        """Finds the newest screenshot and download, off the main loop: folders can be large."""
        def work() -> None:
            found = {"screenshot": newest(screenshots()),
                     "download": newest(folder(GLib.UserDirectory.DIRECTORY_DOWNLOAD))}
            GLib.idle_add(finish, found)

        def finish(found: dict[str, Path | None]) -> bool:
            if not self._closed and found != self._latest:
                self._latest = found
                self._changed_state()
            return GLib.SOURCE_REMOVE

        threading.Thread(target=work, daemon=True).start()

    # ---- the menu

    def handle_action(self, name: str, value: Any = None) -> bool:
        if name not in ACTIONS or self._closed:
            return False
        if name == "shareLook":
            self._look()
        elif name == "shareReceive" and type(value) is bool:
            if value and not self._phone.state["packet"]:
                self._error("Install Packet to receive with Quick Share.")
            elif not _save(self._path, {"receive": value}):
                self._error("Couldn’t save this setting.")
            else:
                self._receive = self._wanted = value
                self._restarts.clear()
                self._apply()
                self._changed_state()
        elif name == "shareFolder":
            self._open(folder(GLib.UserDirectory.DIRECTORY_DOWNLOAD))
        elif name == "shareInstall":
            self._open_uri(f"appstream://{APP}")
        elif isinstance(value, dict) and value.get("to") in TARGETS and self._available(value["to"]):
            target = value["to"]
            if name == "shareChoose":
                self._choose(target)
            elif name == "shareLatest" and value.get("what") in self._latest:
                # Only the file whose name was on the button: a newer one is shown first.
                path = self._latest[value["what"]]
                if path is None or path.name != value.get("name") or not path.is_file():
                    self._look()
                    self._error("That file has changed. Look again before sending.")
                else:
                    self._send(value["what"], target, [str(path)])
            elif name == "sharePaths":
                paths = local_files(value.get("uris"))
                if paths is None:
                    self._error("Only files on this laptop can be sent, not folders.")
                elif any(os.path.islink(p) if p == copied_picture() else os.path.realpath(p) != p for p in paths):
                    # The menu showed the name and folder of the link, not of what it leads to.
                    self._error("Links aren’t sent from the clipboard. Use Choose files.")
                elif any(is_hidden(p) for p in paths if p != copied_picture()):
                    # Any program or web page can put file addresses on the clipboard.
                    self._error("Hidden files aren’t sent from the clipboard. Use Choose files.")
                else:
                    self._send("copied", target, paths)
            else:
                self._error("Invalid Quick Share request.")
        else:
            self._error("Sending isn’t available right now.")
        return True

    def _available(self, target: str) -> bool:
        return bool(self._phone.can_send_files if target == "phone" else self._phone.state["packet"])

    def _open(self, path: Path | None) -> None:
        if path is None or not path.is_dir():
            self._error("Couldn’t find your Downloads folder.")
        else:
            self._open_uri(path.as_uri())

    def _open_uri(self, uri: str) -> None:
        def done(_source: Any, result: Gio.AsyncResult) -> None:
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
            except GLib.Error:
                self._error("Couldn’t open that.")

        Gio.AppInfo.launch_default_for_uri_async(uri, None, self._cancel, done)

    def _changed_state(self) -> None:
        if not self._closed:
            self._update()

    def _call(self, name, path, iface, method, args, done, start=False) -> None:
        flags = Gio.DBusCallFlags.NONE if start else Gio.DBusCallFlags.NO_AUTO_START
        self._bus.call(name, path, iface, method, args, None, flags, 30000, self._cancel, done)
