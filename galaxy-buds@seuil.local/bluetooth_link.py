# SPDX-License-Identifier: GPL-3.0-or-later
"""BlueZ client for just the one paired Galaxy Buds4 Pro. No discovery or pairing."""
import os
import socket
import sys
import time

import dbus
import dbus.service
from gi.repository import GLib

import buds_target
from buds4pro import A2DP, HANDSHAKE, SPP, Frames, Settings

BLUEZ = "org.bluez"
PROFILE = "org.bluez.Profile1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
ADAPTER = "org.bluez.Adapter1"
# Device1 changes that can make a device become, or stop being, the target.
IDENTITY_KEYS = frozenset(("Paired", "Name", "Address", "AddressType", "UUIDs", "Class",
                           "Modalias", "Adapter"))
TARGET_KEYS = IDENTITY_KEYS | {"Connected", "ServicesResolved"}
OBJECT = "/local/seuil/GalaxyBuds/Profile"
WATCH = GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL
RETRY_DELAY = 18
# BlueZ answers ConnectProfile with InProgress while it still connects the device's other
# profiles, as it does right after the Buds connect. That passes quickly, so the first such
# answer in a set of tries is retried after this long (ms); later ones wait RETRY_DELAY.
BUSY_DELAY = 2000
# BlueZ may answer ConnectProfile before it hands over the socket (NewConnection). After
# a successful reply the dial waits this long (ms) for its socket before "NoSocket".
SOCKET_GRACE = 2000
# Settings-channel attempts per Bluetooth connection until the Buds send a reading. More
# only after the Buds reconnect, BlueZ restarts, a reading arrives or the user presses
# Retry. A socket that opens and drops before any reading still counts as an attempt.
MAX_DIALS = 3
# A profile change (A2DP to HFP) or a WirePlumber reload removes the Buds output for a
# moment while the Buds stay connected. A working settings channel is kept this long (s),
# unwritten and unreported, then hung up.
HOLD_LIMIT = 20
# After hanging up, BlueZ needs a moment to see it before it can open a new socket (ms).
SETTLE = 500
# Readings only a status frame (or, once the extended status is in, a placement update)
# carries: the first of them on a socket shows the settings channel actually works.
READINGS = frozenset(("left", "right", "case"))
# Fixed diagnostic categories. The D-Bus error text is never kept or shown: only its
# well-known name is matched against this list.
ISSUES = ("AlreadyConnected", "AlreadyExists", "NotAvailable", "NotConnected", "NotReady",
          "NotSupported", "InProgress", "InvalidArguments", "DoesNotExist", "Failed",
          "Rejected", "Canceled", "AuthenticationFailed")


def issue(stage, error=None):
    """'connect:NotAvailable', 'register:unknown', 'connect:NoSocket'... never free text."""
    if isinstance(error, str):
        return f"{stage}:{error}"
    name = error.get_dbus_name() if isinstance(error, dbus.DBusException) else None
    name = name if isinstance(name, str) else ""
    if name in ("org.freedesktop.DBus.Error.NoReply", "org.freedesktop.DBus.Error.Timeout"):
        return f"{stage}:Timeout"
    if name.startswith("org.bluez.Error.") and name[16:] in ISSUES:
        return f"{stage}:{name[16:]}"
    return f"{stage}:unknown"


def battery_level(value):
    """Battery1.Percentage, 0 included. Anything else is no reading."""
    if not isinstance(value, int) or isinstance(value, (bool, dbus.Boolean)):
        return None
    return int(value) if 0 <= value <= 100 else None


def hang_up(fd):
    """End the RFCOMM session, then close the descriptor.

    BlueZ keeps its own copy of the socket and only watches it for a hang-up. After a plain
    close() it still counts the profile as connected, and answers the next ConnectProfile
    with success and no socket. shutdown() acts on the shared socket, so BlueZ sees it.
    """
    try:
        sock = socket.socket(fileno=fd)
    except OSError:
        os.close(fd)
        return
    with sock:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass   # The other end already hung up.


class Reject(dbus.DBusException):
    _dbus_error_name = "org.bluez.Error.Rejected"


class BudsLink(dbus.service.Object):
    """The settings channel and BlueZ view of the one paired Galaxy Buds4 Pro.

    The target is re-resolved from BlueZ's object list whenever devices, pairing or the
    adapter change, so pairing, removal, a BlueZ restart or a missing adapter are followed
    at run time. Each change of target bumps `generation`: replies and sockets from an
    earlier target are ignored and every reading of the previous one is dropped.
    """

    def __init__(self, adapter, update, error):
        self.bus = dbus.SystemBus()
        super().__init__(self.bus, OBJECT)
        self.adapter = adapter if buds_target.ADAPTER_NAME.fullmatch(str(adapter)) else "hci0"
        self.adapter_path = "/org/bluez/" + self.adapter
        self.update = update
        self.error = error
        self.status = "unavailable"
        self.path = self.address = None
        self.generation = 0
        self.connected = self.paired = self.powered = self.local = False
        self.registered = self.dialing = False
        self.fd = self.pending = None
        # The open socket answered this link's own ConnectProfile. Only such a socket is
        # ever written to without a user command (the one status request).
        self.solicited = False
        # Dials are numbered. `expect` is the dial whose socket may still arrive (0: none):
        # set when ConnectProfile is sent, cleared by its socket (one socket per dial), its
        # error, the end of the delivery grace, or _close (audio lost, disconnect,
        # retarget, shutdown).
        self.dial_id = self.expect = 0
        self.grace = 0
        # Combined level from BlueZ Battery1 on the target's own path, only while connected.
        self.battery = None
        self.dials = 0
        self.issue = None
        self.session = 0
        self.watch = self.ack_timer = self.retry = self.requery = 0
        # While the output is briefly away: the live socket's settings, still followed,
        # with `settings` blank so nothing is reported as current. None: not held.
        self.held = None
        self.hold_timer = 0
        # This link hung up its own solicited socket on this Bluetooth connection, and
        # BlueZ has not yet shown it noticed. Only then may a dial that brings no socket
        # reset the settings profile, once until a reading arrives or the user presses Retry.
        self.stale = self.reset_spent = False
        # The one early retry after InProgress was used. Renewed along with `dials`.
        self.busy_spent = False
        self.settle_until = 0.0
        self.settings = Settings()
        self.frames = Frames()
        self.matches = [
            self.bus.add_signal_receiver(self._changed, "PropertiesChanged",
                                         dbus.PROPERTIES_IFACE, BLUEZ, path_keyword="path"),
            self.bus.add_signal_receiver(self._owner, "NameOwnerChanged", dbus.BUS_DAEMON_IFACE,
                                         dbus.BUS_DAEMON_NAME, arg0=BLUEZ),
            self.bus.add_signal_receiver(self._added, "InterfacesAdded", OBJECTS, BLUEZ),
            self.bus.add_signal_receiver(self._removed, "InterfacesRemoved", OBJECTS, BLUEZ),
        ]
        self.query()

    def _object(self, path, interface):
        return dbus.Interface(self.bus.get_object(BLUEZ, path, introspect=False), interface)

    def _owner(self, _name, _old, new):
        """BlueZ stopped or restarted: nothing from before is trusted until re-read."""
        self._retarget(buds_target.Target("unavailable"))
        self.dialing = self.registered = self.connected = self.powered = False
        if self.requery:
            GLib.source_remove(self.requery)
            self.requery = 0
        if new:
            self.requery = GLib.timeout_add_seconds(1, self._requery)
        self.update()

    def _requery(self):
        self.requery = 0
        self.query()
        self.update()
        return False

    def _from_bluez(self, sender):
        """BlueZ itself is calling. False also when it has just left the bus."""
        try:
            return sender == self.bus.get_name_owner(BLUEZ)
        except dbus.DBusException:
            return False

    def _ours(self, path):
        path = str(path)
        return path == self.adapter_path or path.startswith(self.adapter_path + "/dev_")

    def _changed(self, interface, changed, invalid, path):
        if self.path and path == self.path and interface == BATTERY:
            if "Percentage" in changed:
                self._battery(changed["Percentage"])
            elif "Percentage" in invalid:
                self._battery(None)
            return
        keys = set(changed).union(invalid)
        if interface == DEVICE and self._ours(path):
            watched = TARGET_KEYS if path == self.path else IDENTITY_KEYS
            if watched.intersection(keys):
                self.query()
                self.update()
        elif (interface == ADAPTER and path == self.adapter_path
                and "Powered" in keys):
            self.query()
            self.update()

    def _battery(self, value):
        level = battery_level(value) if self.connected else None
        if level != self.battery:
            self.battery = level
            self.update()

    def _added(self, path, interfaces):
        if not self._ours(path):
            return
        if DEVICE in interfaces or ADAPTER in interfaces:
            self.query()   # Reads Battery1 too.
            self.update()
        elif BATTERY in interfaces and self.path and path == self.path:
            self._battery(interfaces[BATTERY].get("Percentage"))

    def _removed(self, path, interfaces):
        if not self._ours(path):
            return
        if DEVICE in interfaces or ADAPTER in interfaces:
            self.query()
            self.update()
        elif BATTERY in interfaces and self.path and path == self.path:
            self._battery(None)

    def _retarget(self, target):
        """A different device, or none: drop everything known about the previous one."""
        self.status = target.status
        if target.path == self.path and target.address == self.address:
            return False
        self._close()
        self.generation += 1
        self.path, self.address = target.path, target.address
        self.connected = self.paired = self.dialing = False
        self.battery = None
        self.dials = 0
        self.issue = None
        self._forget_session()
        return True

    def query(self):
        was = self.connected
        try:
            objects = self._object("/", OBJECTS).GetManagedObjects(timeout=3)
        except dbus.DBusException:
            objects = None
        target = buds_target.resolve(objects, self.adapter)
        adapter = (objects or {}).get(self.adapter_path, {}).get(ADAPTER, {})
        self.powered = bool(adapter.get("Powered"))
        if self._retarget(target):
            was = False
        device = target.device or {}
        self.paired = target.status == "ready"
        self.connected = bool(self.powered and self.paired and device.get("Connected"))
        if self.connected != was:
            # A new Bluetooth connection: the settings channel gets a fresh set of tries.
            self.dials = 0
            self.issue = None
            self._close()
            self._forget_session()
        self.battery = None
        if self.connected:
            battery = objects.get(self.path, {}).get(BATTERY, {})
            self.battery = battery_level(battery.get("Percentage"))
        else:
            self._close()
        return False

    def _manager(self):
        return self._object("/org/bluez", "org.bluez.ProfileManager1")

    def audio(self, local):
        # Open the settings profile only once PipeWire has the Buds output.
        # A paired device on the phone must not be pulled over by the menu.
        self.local = local
        if not self.connected:
            self._close()
        elif not self.local:
            if self.held is None:
                if self._healthy():
                    self._hold()
                else:
                    self._close()
        elif self.held is not None:
            self._resume()
        elif self.fd is None and not self.retry and not self.dialing and self.dials < MAX_DIALS:
            self._dial_soon()

    def _healthy(self):
        """Our own channel, its status known and no command whose outcome is open."""
        return (self.fd is not None and self.solicited and not self.pending
                and self.settings.revision is not None and not self.settings.foreign)

    def _hold(self):
        """The output left but the Buds are still connected: keep the socket for a moment.

        Frames are still read, so the readings are current if the output returns. Until
        then they are not reported, and nothing can be written (`local` is False).
        """
        self.held, self.settings = self.settings, Settings()
        self.hold_timer = GLib.timeout_add(int(HOLD_LIMIT * 1000), self._hold_over)

    def _end_hold(self):
        if self.hold_timer:
            GLib.source_remove(self.hold_timer)
            self.hold_timer = 0
        self.held = None

    def _hold_over(self):
        self.hold_timer = 0
        self._close()
        self.update()
        return False

    def _resume(self):
        self.settings = self.held
        self._end_hold()
        self.session += 1   # Wear and history do not continue across the gap.

    def _forget_session(self):
        """BlueZ's side of an old session ended with the connection, device or service."""
        # Even at the same address, outstanding replies belong to the old connection.
        self.dial_id += 1
        self.dialing = False
        self.stale = self.reset_spent = self.busy_spent = False
        self.settle_until = 0.0

    def _dial_soon(self):
        """Dial now, or once BlueZ has had time to see the last hang-up."""
        wait = int((self.settle_until - time.monotonic()) * 1000)
        if wait > 0:
            self.retry = GLib.timeout_add(wait, self._dial)
        else:
            self._dial()

    def _report(self, value):
        """Keep one fixed category; log it once per change, never with device data."""
        if value != self.issue:
            self.issue = value
            if value:
                print(f"galaxy-buds: settings channel {value}", file=sys.stderr, flush=True)

    def _dial(self):
        self.retry = 0
        if (not (self.local and self.connected) or self.path is None or self.fd is not None
                or self.dialing or self.dials >= MAX_DIALS):
            return False
        self.dials += 1
        if not self.registered:
            options = dbus.Dictionary({
                "Role": "client", "Name": "Galaxy Buds4 Pro controls",
                "AutoConnect": False, "RequireAuthentication": True,
            }, signature="sv")
            try:
                self._manager().RegisterProfile(dbus.ObjectPath(OBJECT), SPP, options, timeout=4)
                self.registered = True
            except dbus.DBusException as error:
                if error.get_dbus_name() == "org.bluez.Error.AlreadyExists":
                    # Still registered from before (BlueZ kept it): usable as it is.
                    self.registered = True
                else:
                    self._report(issue("register", error))
                    self._dial_done()
                    return False
        self.dialing = True
        self.dial_id += 1
        dial = self.expect = self.dial_id
        try:
            self._object(self.path, DEVICE).ConnectProfile(
                SPP, reply_handler=lambda: self._dial_ok(dial),
                error_handler=lambda error: self._dial_failed(error, dial), timeout=8)
        except dbus.DBusException as error:
            self._dial_failed(error, dial)
        return False

    def _stop_grace(self):
        if self.grace:
            GLib.source_remove(self.grace)
            self.grace = 0

    def _dial_ok(self, dial):
        if dial != self.dial_id:
            return  # A reply about an earlier target or dial.
        if self.fd is None and self.expect == dial:
            # BlueZ said yes; its socket can still follow. Wait for it, once, briefly.
            if not self.grace:
                self.grace = GLib.timeout_add(SOCKET_GRACE, self._no_socket, dial)
            return
        # The socket came first (and may already be gone), or the dial was given up on.
        self._dial_done()

    def _no_socket(self, dial):
        self.grace = 0
        if dial == self.dial_id and self.expect == dial:
            self.expect = 0
            self._report(issue("connect", "NoSocket"))
            if not self._reset(dial):
                self._dial_done()
        return False

    def _reset(self, dial):
        """BlueZ still counts this link's closed session as connected: let go of it.

        DisconnectProfile for the settings channel only, on the current target only. Never
        without a session of our own behind it: a success without a socket can also mean
        that another program uses the channel. Audio profiles are never named here.
        """
        if (not self.stale or self.reset_spent or not (self.local and self.connected)
                or not self.paired or self.path is None or self.fd is not None
                or self.dials >= MAX_DIALS):
            return False
        self.reset_spent = True
        # `dialing` stays set until the answer: no dial can run beside the reset.
        try:
            self._object(self.path, DEVICE).DisconnectProfile(
                SPP, reply_handler=lambda: self._reset_done(dial),
                error_handler=lambda error: self._reset_done(dial, error), timeout=8)
        except dbus.DBusException as error:
            self._reset_done(dial, error)
        return True

    def _reset_done(self, dial, error=None):
        if dial != self.dial_id:
            return  # About an earlier target.
        if error is not None:
            self._report(issue("reset", error))
            self._dial_done()
            return
        self.stale = False
        self.dialing = False
        if (self.local and self.connected and self.fd is None and not self.retry
                and self.dials < MAX_DIALS):
            self.settle_until = time.monotonic() + SETTLE / 1000
            self._dial_soon()
        self.update()

    def _dial_failed(self, error, dial):
        if dial != self.dial_id:
            return
        if self.expect == dial:
            self.expect = 0
        self._stop_grace()
        category = issue("connect", error)
        self._report(category)
        self._dial_done(busy=category == "connect:InProgress")

    def _dial_done(self, busy=False):
        """The dial is over. Without a socket, schedule the next one if any is left.
        `busy`: BlueZ itself refused ConnectProfile with InProgress."""
        self.dialing = False
        if (self.local and self.connected and self.fd is None and not self.retry
                and self.dials < MAX_DIALS):
            if busy and not self.busy_spent:
                self.busy_spent = True
                self.retry = GLib.timeout_add(BUSY_DELAY, self._dial)
            else:
                self.retry = GLib.timeout_add_seconds(RETRY_DELAY, self._dial)
        self.update()

    def refresh(self):
        """Explicit Retry: a fresh set of attempts.

        A live socket this link asked for, still without the extended status, is kept and
        gets one status request per press: no new dial, so audio and the link are left
        alone. Best effort: on live links the captured Buds answered repeats without a
        status, and the compact readings stay meanwhile. A socket that arrived unasked is
        never written to; it is replaced by a dial of our own. One that showed another
        model's status is left as it is.
        """
        self.query()
        if self.retry:
            GLib.source_remove(self.retry)
            self.retry = 0
        self.dials = 0
        self.reset_spent = self.busy_spent = False
        if self.fd is not None:
            if self.settings.foreign:
                return
            if not self.solicited:
                # A late socket may already have reported a full status. It is
                # still read-only. Explicit Retry requests a fresh local channel.
                self._close()
            elif (self.settings.revision is None and self.local and self.paired
                  and self.connected and not self.pending):
                self._ask()
                return
        self.audio(self.local)

    def _ask(self):
        """Write the status request once. Nothing is retried after a failed or short
        write: the socket is closed and automatic attempts stop for this connection
        (Retry or a reconnect starts again). Only a fixed category is logged."""
        try:
            written = os.write(self.fd, HANDSHAKE)
        except OSError:
            written = None
        if written == len(HANDSHAKE):
            return True
        self._report(issue("request", "WriteFailed"))
        self._close()
        self.dials = MAX_DIALS
        self._dial_done()
        return False

    def request_audio(self, enable, done):
        """Explicit connect/disconnect of the target only; a reply for an old target fails."""
        self.query()
        if not self.powered or not self.paired or self.path is None:
            done(False)
            return
        generation = self.generation

        def reply(ok):
            done(ok and generation == self.generation)

        device = self._object(self.path, DEVICE)
        try:
            if enable:
                device.ConnectProfile(A2DP, reply_handler=lambda: reply(True),
                                      error_handler=lambda _: reply(False), timeout=13)
            else:
                device.Disconnect(reply_handler=lambda: reply(True),
                                  error_handler=lambda _: reply(False), timeout=10)
        except dbus.DBusException:
            done(False)

    @dbus.service.method(PROFILE, in_signature="oha{sv}", out_signature="", sender_keyword="sender")
    def NewConnection(self, device, fd, properties, sender=None):
        sock = fd.take()
        if (not self._from_bluez(sender) or self.path is None or device != self.path
                or not self.local
                or not self.paired or not self.connected or self.fd is not None):
            os.close(sock)
            if self.path and device == self.path and self.fd is None:
                self._report(issue("connect", "Rejected"))
            raise Reject("Unexpected device")
        # Asked for by this link's own dial to the current target, still waiting for its
        # socket. That dial is then answered: no second socket is granted to it.
        solicited = self.expect != 0 and self.expect == self.dial_id
        if solicited:
            self.expect = 0
            if self.grace:
                # Its ConnectProfile reply already came: the dial is complete.
                self._stop_grace()
                self.dialing = False
        self.fd = sock
        self.solicited = solicited
        self.stale = False   # BlueZ opened a new session: the old one is gone.
        self.session += 1
        # The dial count is kept until a reading arrives: a socket that drops at once
        # cannot restart the attempts by itself.
        self._report(None)
        os.set_blocking(sock, False)
        self.frames = Frames()
        self.watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, sock, WATCH, self._read)
        # In every capture the extended status followed this request on a fresh link.
        # Sent once, on a socket of our own, for the paired local target accepted above.
        if solicited:
            self._ask()
        self.update()

    @dbus.service.method(PROFILE, in_signature="o", out_signature="", sender_keyword="sender")
    def RequestDisconnection(self, device, sender=None):
        if self.path is None or device != self.path or not self._from_bluez(sender):
            raise Reject("Unexpected device")
        self._close(ended=True)
        self.update()

    @dbus.service.method(PROFILE, in_signature="", out_signature="", sender_keyword="sender")
    def Release(self, sender=None):
        if not self._from_bluez(sender):
            raise Reject("Unexpected service")
        self.registered = False
        self._close(ended=True)
        self.update()

    def _read(self, fd, condition, *_):
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            self.watch = 0
            self._close(ended=True)
            self._dial_done()
            return False
        settings = self.settings if self.held is None else self.held
        for opcode, payload in self.frames.feed(data):
            sent = getattr(settings, "sent", None)
            changed = settings.read(opcode, payload)
            if changed & READINGS:
                self.dials = 0   # A working settings channel: a later drop may redial.
                self.reset_spent = self.busy_spent = False
            if self.pending and self.pending[0] in changed:
                key, expected = self.pending
                if self.settings.get(key) == expected:
                    self._clear_pending()
                elif opcode == 0x42:
                    self._clear_pending()
                    self.error("The Buds kept their previous setting.")
            elif (self.pending and opcode == 0x42 and sent is not None
                    and getattr(self.settings, "sent", None) is None):
                # The acknowledgement of this command, refusing it: nothing changed.
                self._clear_pending()
                self.error("The Buds kept their previous setting.")
        if self.held is None:
            self.update()
        return True

    def _clear_pending(self):
        if self.ack_timer:
            GLib.source_remove(self.ack_timer)
        self.ack_timer = 0
        self.pending = None

    def _cancel_sent(self):
        """A late acknowledgement must not confirm a command already given up on."""
        cancel = getattr(self.settings, "cancel_pending", None)
        if callable(cancel):
            cancel()
        elif hasattr(self.settings, "sent"):
            self.settings.sent = None

    def _expired(self):
        self.pending = None
        self.ack_timer = 0
        self._cancel_sent()
        self.error("The Buds didn’t confirm that change.")
        return False

    def apply(self, key, value):
        if (not self.solicited or not self.local or not self.connected
                or not self.paired or self.fd is None or self.pending):
            return
        try:
            message = self.settings.command(key, value)
            if os.write(self.fd, message) != len(message):
                raise OSError("Incomplete write")
        except ValueError:
            self.error("This setting isn’t available right now.")
            return
        except OSError:
            self._cancel_sent()
            self._close()
            self._dial_done()
            self.error("Couldn’t reach the Buds. Try again.")
            return
        self.pending = (key, value)
        self.ack_timer = GLib.timeout_add(3000, self._expired)
        self.update()

    def _close(self, ended=False):
        """Drop the channel and every reading. `ended`: BlueZ or the Buds ended it, so
        BlueZ has no session left of it."""
        self._end_hold()
        if self.retry:
            GLib.source_remove(self.retry)
            self.retry = 0
        if self.grace:
            # The reply came; nothing else will finish this dial.
            self._stop_grace()
            self.dialing = False
        self.expect = 0
        self._clear_pending()
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = 0
        if self.fd is not None:
            hang_up(self.fd)
            self.fd = None
            if not ended:
                self.settle_until = time.monotonic() + SETTLE / 1000
                self.stale = self.solicited
        self.solicited = False
        self.settings = Settings()

    def stop(self):
        self.local = False
        for match in self.matches:
            match.remove()
        if self.requery:
            GLib.source_remove(self.requery)
            self.requery = 0
        self._close()
        if self.registered:
            try:
                self._manager().UnregisterProfile(dbus.ObjectPath(OBJECT), timeout=2)
            except dbus.DBusException:
                pass
        self.remove_from_connection()
