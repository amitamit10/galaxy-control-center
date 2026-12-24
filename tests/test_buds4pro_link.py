# SPDX-License-Identifier: GPL-3.0-or-later
"""The Buds4 Pro settings channel: one status request per socket we asked for, nothing else.

The real BudsLink and the real buds4pro.py run in a child process on a private D-Bus
session (standing in for the system bus). Fake BlueZ lives in this process and hands over
socketpairs; the earbud end is a peer that withholds every reading until it receives the
exact documented MANAGER_INFO frame. Synthetic addresses only; nothing touches real
Bluetooth, audio, services, user files or the network.
"""
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "galaxy-buds@seuil.local"
for path in (HERE, ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

ADDRESS = "02:11:22:33:44:55"
DECOY = "02:66:77:88:99:AA"
PRO_NAME = "Galaxy Buds4 Pro (A1B2)"
# Byte for byte the request at the start of every link in the four captures.
EXPECTED = bytes.fromhex("fd060088010122da58dd")


def esu(left=77, right=78, colour=359):
    """A synthetic 0x61 in the documented Buds4 Pro layout (noise 1, both worn)."""
    from buds4pro import encode
    data = bytearray(44)
    data[0] = 4
    data[2], data[3], data[6] = left, right, 0x11
    data[9], data[12], data[23], data[11] = 0, 1, 2, 0x22
    data[14:16] = data[16:18] = colour.to_bytes(2, "little")
    return encode(0x61, data)


def compact(left, right):
    """A 0x60: levels and placement only."""
    from buds4pro import encode
    return encode(0x60, [1, left, right, 1, 1, 0x11, 0, 0])


# ---------------------------------------------------------------- the link (child process)

def run_link():
    """BudsLink with the real protocol; JSON state out, JSON commands in."""
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    DBusGMainLoop(set_as_default=True)
    import bluetooth_link
    bluetooth_link.RETRY_DELAY = int(os.environ.get("TEST_RETRY", "1"))
    bluetooth_link.HOLD_LIMIT = float(os.environ.get("TEST_HOLD", "20"))
    if os.environ.get("TEST_GRACE"):
        bluetooth_link.SOCKET_GRACE = int(os.environ["TEST_GRACE"])
    if os.environ.get("TEST_PLAIN_CLOSE"):
        bluetooth_link.hang_up = os.close   # A hang-up that BlueZ does not notice.
    loop = GLib.MainLoop()
    holder = {}

    def snapshot():
        link = holder.get("link")
        if link is None:
            return
        s = link.settings
        print(json.dumps(dict(
            fd=link.fd is not None, solicited=link.solicited, dials=link.dials,
            dialing=link.dialing, issue=link.issue, session=link.session,
            status=link.status, paired=link.paired, connected=link.connected,
            revision=s.revision, foreign=s.foreign, left=s.values["left"],
            right=s.values["right"], noise=s.values["noise"],
            pending=link.pending is not None, expect=bool(link.expect),
            held=link.held is not None, wear=s.features["wearL"],
            battery=link.battery)), flush=True)

    def error(text):
        print(json.dumps({"error": text}), flush=True)

    holder["link"] = bluetooth_link.BudsLink("hci0", snapshot, error)
    snapshot()

    pending = bytearray()

    def command(fd, _condition):
        chunk = os.read(fd, 4096)
        if not chunk:
            holder["link"].stop()
            loop.quit()
            return False
        pending.extend(chunk)
        while b"\n" in pending:
            line, _, rest = pending.partition(b"\n")
            pending[:] = rest
            name, value = json.loads(line)
            link = holder["link"]
            if name == "audio":
                link.audio(value)
            elif name == "refresh":
                link.refresh()
            elif name == "apply":
                link.apply(*value)
            snapshot()
        return True

    GLib.io_add_watch(sys.stdin.fileno(), GLib.IO_IN | GLib.IO_HUP, command)
    loop.run()


# ------------------------------------------------------------- fake BlueZ + earbud peer

class Peer:
    """The earbud end. Answers only the exact status request, and only while it has
    replies left; each reply is a list of chunks, sent apart to fragment the frame."""

    def __init__(self, sock, replies=()):
        from buds4pro import Frames
        self.sock, self.replies = sock, list(replies)
        self.raw, self.frames, self.parser = bytearray(), [], Frames()
        self.closed = False

    def poll(self, GLib):
        while not self.closed:
            try:
                chunk = self.sock.recv(4096)
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            if not chunk:
                self.closed = True
                return
            self.raw.extend(chunk)
            for opcode, payload in self.parser.feed(chunk):
                self.frames.append((opcode, bytes(payload)))
                if (opcode, bytes(payload)) == (0x88, b"\x01\x01\x22") and self.replies:
                    for i, part in enumerate(self.replies.pop(0)):
                        GLib.timeout_add(15 * i, self._send, part)

    def _send(self, part):
        if not self.closed:
            try:
                self.sock.sendall(part)
            except OSError:
                pass
        return False

    def requests(self):
        return [f for f in self.frames if f[0] == 0x88]


def manager_response():
    """What the captured Buds sent back to a repeated request on a live link: their own
    0x88 as a response (header type bit 12) with result 0, and no status."""
    import binascii
    body = bytes([0x88, 0x00])
    header = (len(body) + 2) | 0x1000
    return (b"\xfd" + header.to_bytes(2, "little") + body
            + binascii.crc_hqx(body, 0).to_bytes(2, "little") + b"\xdd")


def fragments(frame, size=5):
    return [frame[i:i + size] for i in range(0, len(frame), size)]


def make_device(f, dbus, GLib):
    DEVICE = "org.bluez.Device1"
    from buds4pro import A2DP

    class Buds(f.Device):
        """The fake device, with the two orders BlueZ uses for ConnectProfile's reply
        and NewConnection, and the failure modes of a fresh socket.

        spp: "first" socket then reply; "late" reply then the socket 320 ms later;
        "toolate" reply, socket only after the link's grace; "silent" reply, no socket;
        "fail" error; "drop" the earbud closes as soon as the socket is accepted;
        "closed" the earbud end is already closed when handed over (write fails);
        "twice" one dial hands over a socket that drops and then a second one.

        While `busy` is above 0, each settings dial is refused with `refusal` instead, as
        BlueZ does while it is still connecting the device's other profiles.
        """
        busy = 0
        refusal = ("org.bluez.Error.InProgress", "br-connection-busy")
        busy_wait = 0        # ms before that refusal is sent.
        times = ()           # When each settings dial arrived.
        replies = ()
        peers = []
        # With `keeps`, as BlueZ 5.72 (src/profile.c, src/service.c): BlueZ holds its own
        # copy of every socket it hands over. The service stays connected until that copy
        # hangs up or DisconnectProfile; a plain close() by the client changes nothing.
        # While connected, ConnectProfile succeeds at once and no socket follows.
        keeps = False
        kept = None
        resets = ()          # Every DisconnectProfile UUID received.
        reset_error = None   # Error name DisconnectProfile answers with.
        reset_frees = True   # False: it succeeds, the service stays connected.

        @dbus.service.method(DEVICE, in_signature="s", out_signature="",
                             async_callbacks=("ok", "fail"))
        def ConnectProfile(self, uuid, ok, fail):
            self.attempts.append(str(uuid))
            if uuid == A2DP:
                self.connect_link()
                ok()
                return
            self.times = [*self.times, time.monotonic()]
            if self.busy > 0:
                self.busy -= 1
                name, text = self.refusal
                error = dbus.DBusException(text + " " + self.props["Address"], name=name)
                if self.busy_wait:
                    GLib.timeout_add(self.busy_wait, lambda: fail(error))
                else:
                    fail(error)
                return
            mode = self.spp
            if self.kept is not None:
                ok()                  # -EALREADY is a plain success: no NewConnection.
            elif mode == "fail":
                fail(dbus.DBusException("profile-unavailable " + self.props["Address"],
                                        name="org.bluez.Error.NotAvailable"))
            elif mode == "silent" or not self.present.exists():
                ok()
            elif mode == "late":
                ok()
                GLib.timeout_add(320, self.hand)
            elif mode == "toolate":
                ok()
                GLib.timeout_add(2600, self.hand)
            else:
                if mode == "twice":
                    self.hand(drop=True)
                    GLib.timeout_add(150, self.hand)
                else:
                    self.hand(drop=mode == "drop", closed=mode == "closed")
                ok()

        @dbus.service.method(DEVICE, in_signature="s", out_signature="",
                             async_callbacks=("ok", "fail"))
        def DisconnectProfile(self, uuid, ok, fail):
            self.resets = [*self.resets, str(uuid)]
            if self.reset_error:
                fail(dbus.DBusException("busy " + self.props["Address"],
                                        name=self.reset_error))
            elif self.kept is None or not self.reset_frees:
                ok()
            else:
                def released(*_):
                    self.release()
                    ok()
                # BlueZ asks the profile to let go first and waits for its answer.
                self.manager.client.RequestDisconnection(
                    dbus.ObjectPath(self.path), reply_handler=released,
                    error_handler=released)

        def release(self):
            if self.kept is not None:
                kept, self.kept = self.kept, None
                kept.shutdown(socket.SHUT_RDWR)
                kept.close()

        def poll_kept(self):
            """ext_io_disconnected(): only a HUP on BlueZ's copy ends the session."""
            if self.kept is not None:
                watch = select.poll()
                watch.register(self.kept, 0)
                if watch.poll(0):
                    self.kept.close()
                    self.kept = None

        def disconnect_link(self):
            self.release()
            super().disconnect_link()

        def hand(self, drop=False, closed=False, path=None, client=None):
            """BlueZ hands a socket to the registered profile (also used unasked)."""
            earbud, end = socket.socketpair()
            earbud.setblocking(False)
            peer = Peer(earbud, self.replies)
            self.peers.append(peer)
            if closed:
                earbud.close()
                peer.closed = True

            def accepted():
                self.accepted.append(peer)
                if drop:
                    peer.poll(GLib)    # Whatever was written before the drop.
                    earbud.close()
                    peer.closed = True

            def refused(_error):
                self.refused.append(peer)

            (client or self.manager.client).NewConnection(
                dbus.ObjectPath(path or self.path), dbus.types.UnixFd(end.fileno()),
                dbus.Dictionary({}, signature="sv"),
                reply_handler=accepted, error_handler=refused)
            if self.keeps:
                self.kept = end
            else:
                end.close()
            return False

    return Buds


class Lab:
    """Private bus, fake BlueZ, the link in a child process."""

    def __init__(self, directory, **extra):
        import dbus
        import dbus.service
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib
        from test_bridge import ProfileManager
        from test_buds_target import fakes
        DBusGMainLoop(set_as_default=True)
        self.dbus, self.GLib = dbus, GLib
        self.bus = dbus.SessionBus()
        self.name = dbus.service.BusName("org.bluez", self.bus, do_not_queue=True)
        f = fakes()
        self.adapter = f.Adapter(self.bus)

        class Manager(ProfileManager):
            refuse, calls = None, 0    # Error name RegisterProfile answers with.

            @dbus.service.method("org.bluez.ProfileManager1", in_signature="osa{sv}",
                                 out_signature="", sender_keyword="sender")
            def RegisterProfile(self, path, uuid, options, sender=None):
                self.calls += 1
                if self.refuse:
                    raise dbus.DBusException("busy", name=self.refuse)
                ProfileManager.RegisterProfile(self, path, uuid, options, sender)

        self.manager = Manager(self.bus)
        Buds = make_device(f, dbus, GLib)
        self.device = Buds(self.bus, ADDRESS, PRO_NAME, directory / "connected", self.manager)
        self.device.accepted, self.device.refused = [], []
        self.decoy = Buds(self.bus, DECOY, "Galaxy Buds2 (1234)", directory / "decoy",
                          self.manager)
        self.decoy.accepted, self.decoy.refused = self.device.accepted, self.device.refused
        env = dict(PATH="/usr/bin:/bin", HOME=str(directory),
                   DBUS_SESSION_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
                   DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"], **extra)
        self.proc = subprocess.Popen([sys.executable, "-B", __file__, "--link"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env)
        os.set_blocking(self.proc.stdout.fileno(), False)
        os.set_blocking(self.proc.stderr.fileno(), False)
        self.state, self.errors, self.raw, self.log = {}, [], bytearray(), bytearray()

    @property
    def peers(self):
        return self.device.peers

    def spp_attempts(self, device=None):
        from buds4pro import SPP
        return (device or self.device).attempts.count(SPP)

    def pump(self):
        self.GLib.MainContext.default().iteration(False)
        assert self.proc.poll() is None, ("Link exited", bytes(self.log))
        self.raw.extend(self.proc.stdout.read() or b"")
        self.log.extend(self.proc.stderr.read() or b"")
        while b"\n" in self.raw:
            line, _, rest = self.raw.partition(b"\n")
            self.raw[:] = rest
            message = json.loads(line)
            if "error" in message:
                self.errors.append(message["error"])
            else:
                self.state = message
        self.device.poll_kept()
        for peer in self.peers:
            peer.poll(self.GLib)

    def wait_for(self, predicate, duration=6):
        until = time.monotonic() + duration
        while time.monotonic() < until:
            self.pump()
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError((self.state, self.device.attempts,
                              [p.frames for p in self.peers], bytes(self.log)))

    def idle(self, seconds):
        until = time.monotonic() + seconds
        self.wait_for(lambda: time.monotonic() >= until, seconds + 1)

    def send(self, name, value=None):
        self.proc.stdin.write((json.dumps([name, value]) + "\n").encode())
        self.proc.stdin.flush()

    def connect(self, level=None):
        self.device.connect_link(level)
        self.wait_for(lambda: self.state.get("connected"))

    def disconnect(self):
        self.device.disconnect_link()
        self.wait_for(lambda: not self.state.get("connected"))

    def close(self):
        try:
            self.proc.stdin.close()
            until = time.monotonic() + 5
            while self.proc.poll() is None and time.monotonic() < until:
                self.GLib.MainContext.default().iteration(False)   # UnregisterProfile
                time.sleep(.005)
            assert self.proc.wait(timeout=1) == 0
            self.log.extend(self.proc.stderr.read() or b"")
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.stdout.close()
            self.proc.stderr.close()
            for peer in self.peers:
                peer.sock.close()
        text = bytes(self.log).decode() + bytes(self.raw).decode()
        for secret in (ADDRESS, DECOY, ADDRESS.replace(":", "_"), "A1B2",
                       "profile-unavailable"):
            assert secret not in text, secret


# ------------------------------------------------------------------------- scenarios

def handshake_scenario(lab):
    """Fresh socket (socket before reply): exactly one request, the peer's fragmented
    status, then commands with their acknowledgements; menu refreshes send nothing."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "first"
    lab.device.replies = [fragments(esu(left=77, right=78), 7)]
    lab.connect()
    lab.idle(.3)
    assert lab.spp_attempts() == 0, "Never dialled before the Buds output is local"
    assert not lab.peers
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["revision"] == 4 and lab.state["left"] == 77)
    assert lab.manager.registration[1:] == (False, True), "AutoConnect off, auth required"
    peer = lab.peers[0]
    assert bytes(peer.raw) == EXPECTED, peer.raw.hex()
    assert lab.state["solicited"] and lab.state["dials"] == 0 and lab.state["noise"] == 1
    # Menu refreshes, audio events and Retry on a ready link write nothing more.
    for _ in range(3):
        lab.send("audio", True)
        lab.send("refresh")
    lab.idle(.4)
    assert bytes(peer.raw) == EXPECTED and lab.spp_attempts() == 1
    # A user command goes out alone and is confirmed by its acknowledgement.
    from buds4pro import encode
    lab.send("apply", ["noise", 2])
    lab.wait_for(lambda: len(peer.frames) == 2 and lab.state["pending"])
    assert peer.frames[1] == (0x78, b"\x02")
    lab.send("apply", ["eq", 3])           # Dropped while one is in flight.
    lab.idle(.2)
    assert len(peer.frames) == 2
    peer.sock.sendall(encode(0x42, [0x78, 0]))
    lab.wait_for(lambda: lab.state["noise"] == 2 and not lab.state["pending"])
    assert not lab.errors and len(peer.requests()) == 1


def order_scenario(lab):
    """ConnectProfile's success before NewConnection (BlueZ's usual order)."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "late"
    lab.device.replies = [[esu(left=83, right=81)]]
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 83)
    peer = lab.peers[0]
    assert bytes(peer.raw) == EXPECTED and lab.state["solicited"]
    assert lab.state["issue"] is None and lab.spp_attempts() == 1
    assert not lab.state["dialing"] and not lab.state["expect"]
    lab.idle(2.5)                              # Past the grace: still nothing reported.
    assert lab.state["issue"] is None and b"NoSocket" not in lab.log

    # New Bluetooth connection; the socket now comes after the grace. NoSocket only then,
    # and the late socket is unasked: accepted for reading, never written to.
    lab.disconnect()
    lab.device.spp = "toolate"
    lab.device.replies = [[esu()]]
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["dialing"] and lab.state["expect"])
    lab.idle(1.2)
    assert lab.state["issue"] is None, "NoSocket waits for the grace"
    lab.wait_for(lambda: lab.state["issue"] == "connect:NoSocket", 3)
    lab.wait_for(lambda: len(lab.peers) == 2 and lab.state["fd"], 3)
    late = lab.peers[1]
    assert not lab.state["solicited"]
    lab.idle(.5)
    assert late.raw == b"" and lab.state["revision"] is None
    # A late socket can report battery and settings on its own. Even with a
    # complete status, a click racing an update must not send a command on it.
    late.sock.sendall(esu(left=59, right=58))
    lab.wait_for(lambda: lab.state["left"] == 59 and lab.state["revision"] == 4)
    lab.send("apply", ["noise", 2])
    lab.idle(.25)
    assert not lab.state["pending"] and late.raw == b"", "Unrequested socket must stay read-only"
    # Retry replaces the unasked socket with one of our own, which gets the request.
    lab.device.spp = "first"
    lab.device.replies = [[esu(left=60, right=61)]]
    before = lab.spp_attempts()
    lab.send("refresh")
    lab.wait_for(lambda: lab.state["left"] == 60 and late.closed)
    assert late.raw == b"", "Closed without a byte"
    assert lab.spp_attempts() == before + 1 and bytes(lab.peers[-1].raw) == EXPECTED

    # One dial never grants two sockets: the second is accepted silently.
    lab.disconnect()
    lab.device.spp = "twice"
    lab.device.replies = []
    count = len(lab.peers)
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: len(lab.peers) == count + 2 and lab.state["fd"])
    first, second = lab.peers[count:]
    lab.idle(.4)
    assert bytes(first.raw) == EXPECTED and second.raw == b"" and not lab.state["solicited"]


def retry_scenario(lab):
    """Retry on a live socket without the extended status: same socket, one request per
    press, compact battery kept throughout, no re-dial. Repeats are answered as in the
    captures (the Buds' 0x88 response, no status); a later 0x61 is still applied."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "first"
    lab.device.replies = [[compact(55, 56)]] + [[manager_response()]] * 3
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 55 and lab.state["right"] == 56)
    assert lab.state["revision"] is None and lab.state["dials"] == 0
    peer, session = lab.peers[0], lab.state["session"]
    for presses in (2, 3):
        lab.send("refresh")
        lab.wait_for(lambda: len(peer.requests()) == presses)
        lab.idle(.2)
        assert lab.state["left"] == 55, "Compact battery kept while settings never arrive"
        assert lab.state["fd"] and lab.state["session"] == session
    lab.send("refresh")
    lab.wait_for(lambda: len(peer.requests()) == 4)
    lab.idle(.3)
    assert lab.state["revision"] is None and lab.state["left"] == 55
    peer.sock.sendall(esu(left=57, right=58))     # The Buds report on their own later.
    lab.wait_for(lambda: lab.state["revision"] == 4 and lab.state["left"] == 57)
    assert peer.frames == [(0x88, b"\x01\x01\x22")] * 4, peer.frames
    assert lab.spp_attempts() == 1 and len(lab.peers) == 1 and not peer.closed
    lab.idle(1.5)
    assert len(peer.frames) == 4, "No polling"


def decoy_scenario(lab):
    """Every socket the link did not ask for, or must not keep, gets no byte."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "fail"
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == 3 and not lab.state["dialing"], 8)
    assert lab.state["issue"] == "connect:NotAvailable" and not lab.state["fd"]
    lab.idle(1.5)
    assert lab.spp_attempts() == 3, "Capped"
    dbus = lab.dbus
    # Another bus client posing as BlueZ.
    other = dbus.bus.BusConnection(os.environ["DBUS_SESSION_BUS_ADDRESS"])
    impostor = dbus.Interface(other.get_object(lab.manager.client.requested_bus_name,
                                               "/local/seuil/GalaxyBuds/Profile",
                                               introspect=False), "org.bluez.Profile1")
    lab.device.hand(client=impostor)
    # A paired device that isn't the target, and a path that isn't a device of ours.
    lab.decoy.connect_link()
    lab.decoy.hand()
    lab.device.hand(path="/org/bluez/hci0/dev_02_00_00_00_00_01")
    lab.wait_for(lambda: len(lab.device.refused) == 3)
    # Not local (the Buds output is on the phone): refused.
    lab.send("audio", False)
    lab.idle(.2)
    lab.device.hand()
    lab.wait_for(lambda: len(lab.device.refused) == 4)
    # Local again, BlueZ hands one over unasked: kept for reading, never written to.
    lab.send("audio", True)
    lab.idle(.2)
    lab.device.hand()
    lab.wait_for(lambda: len(lab.device.accepted) == 1 and lab.state["fd"])
    assert not lab.state["solicited"]
    # A second while one is open: refused.
    lab.device.hand()
    lab.wait_for(lambda: len(lab.device.refused) == 5)
    lab.idle(.3)
    assert all(p.raw == b"" for p in lab.peers), [p.raw for p in lab.peers]
    assert lab.spp_attempts() == 3 and lab.spp_attempts(lab.decoy) == 0
    other.close()

    # Unpaired (removed from GNOME Settings): the link drops it, refuses a late socket.
    lab.device.set_paired(False)
    lab.wait_for(lambda: lab.state["status"] == "unpaired" and not lab.state["fd"])
    lab.device.hand()
    lab.wait_for(lambda: len(lab.device.refused) == 6)
    assert all(p.raw == b"" for p in lab.peers)

    # A solicited socket that shows another model's status: Retry stays silent, the
    # socket is kept and nothing re-dials.
    lab.device.set_paired(True)
    lab.wait_for(lambda: lab.state["status"] == "ready" and lab.state["connected"])
    lab.device.spp = "first"
    lab.device.replies = [[esu(colour=300)]]
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["foreign"])
    peer, attempts = lab.peers[-1], lab.spp_attempts()
    assert bytes(peer.raw) == EXPECTED
    for _ in range(2):
        lab.send("refresh")
    lab.idle(1.5)
    assert bytes(peer.raw) == EXPECTED and lab.spp_attempts() == attempts and lab.state["fd"]


def bounded_scenario(lab):
    """Sockets that drop at once, and a request that can't be written: capped, quiet."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "drop"
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == 3 and not lab.state["fd"], 8)
    lab.idle(2.5)
    assert lab.spp_attempts() == 3, "A socket without a reading never resets the cap"
    assert all(bytes(p.raw) == EXPECTED for p in lab.peers), "One request per socket"
    assert len(lab.peers) == 3

    # A reading resets it: after the Buds answered once, a later drop may redial.
    lab.device.spp = "first"
    lab.device.replies = [[compact(40, 41)]]
    lab.send("refresh")
    lab.wait_for(lambda: lab.state["left"] == 40 and lab.state["dials"] == 0)

    # New Bluetooth connection; the earbud end is gone before the request is written.
    lab.disconnect()
    lab.device.spp = "closed"
    count = len(lab.peers)
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["issue"] == "request:WriteFailed")
    lab.idle(2.5)
    assert lab.spp_attempts() == 5, "No attempt after a failed write"
    assert len(lab.peers) == count + 1 and not lab.state["fd"]
    assert lab.log.decode().count("request:WriteFailed") == 1
    # Retry is the user's: one new dial, one request.
    lab.device.spp = "first"
    lab.device.replies = [[esu()]]
    lab.send("refresh")
    lab.wait_for(lambda: lab.state["revision"] == 4)
    assert lab.spp_attempts() == 6 and bytes(lab.peers[-1].raw) == EXPECTED


def blank(state):
    """What the bridge may show while the audio output is elsewhere: nothing read."""
    return (state["left"] is None and state["right"] is None and state["noise"] is None
            and state["revision"] is None and state["wear"] == "unknown"
            and not state["pending"])


def live(lab, left=77, **device):
    """A BlueZ that keeps its copy of the socket, and a working settings channel on it."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.keeps = True
    lab.device.spp = "first"
    lab.device.replies = [[esu(left=left)]]
    for name, value in device.items():
        setattr(lab.device, name, value)
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["revision"] == 4 and lab.state["left"] == left)
    return lab.peers[-1]


def settled(lab, attempts):
    """The last dial went unanswered past its grace, and no other follows."""
    lab.wait_for(lambda: lab.spp_attempts() == attempts, 14)
    lab.idle(3.4)
    assert lab.spp_attempts() == attempts and not lab.state["dialing"], lab.device.attempts
    assert not lab.state["fd"]


def transient_scenario(lab):
    """A2DP to HFP, or a WirePlumber reload: the output goes and comes back while the Buds
    stay connected. Same socket, nothing shown or written meanwhile, no new dial."""
    peer = live(lab)
    for turn, left in enumerate((64, 52), 1):
        session = lab.state["session"]
        lab.send("audio", False)
        lab.wait_for(lambda: lab.state["held"])
        assert blank(lab.state), lab.state
        # No write by a control, a Retry or a repeated audio event while it is away.
        lab.send("apply", ["noise", 2])
        lab.send("refresh")
        lab.send("audio", False)
        # The Buds keep reporting: followed, and not shown.
        peer.sock.sendall(esu(left=left))
        lab.idle(.4)
        assert lab.state["held"] and blank(lab.state), lab.state
        # A socket offered while the output is elsewhere is still refused.
        refused = len(lab.device.refused)
        kept = lab.device.kept
        lab.device.hand()
        lab.wait_for(lambda: len(lab.device.refused) == refused + 1)
        lab.device.kept.close()
        lab.device.kept = kept
        lab.send("audio", True)
        lab.wait_for(lambda: not lab.state["held"] and lab.state["revision"] == 4)
        assert lab.state["left"] == left, "The current reading, not the one before the gap"
        assert lab.state["session"] == session + 1, "Wear and history start afresh"
        assert bytes(peer.raw) == EXPECTED and not peer.closed
    assert lab.spp_attempts() == 1 and not lab.device.resets and not lab.log
    # Controls work again on the same socket.
    lab.send("apply", ["noise", 2])
    lab.wait_for(lambda: len(peer.frames) == 2)
    assert peer.frames[1] == (0x78, b"\x02")

    # With a command unanswered its outcome is unknown: that socket is not kept, and the
    # output coming back opens one fresh channel with its own status.
    lab.device.replies = [[esu(left=41)]]
    lab.send("audio", False)
    lab.wait_for(lambda: peer.closed and not lab.state["fd"])
    assert blank(lab.state)
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 41)
    assert lab.spp_attempts() == 2 and not lab.device.resets

    # The Buds hang up while it is kept: no dial before the output is back, then one.
    lab.send("audio", False)
    lab.wait_for(lambda: lab.state["held"])
    lab.device.replies = [[esu(left=40)]]
    lab.peers[-1].sock.close()
    lab.peers[-1].closed = True
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"])
    lab.idle(1.5)
    assert lab.spp_attempts() == 2 and blank(lab.state)
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 40)
    assert lab.spp_attempts() == 3

    # Bluetooth disconnects while it is kept: dropped at once, nothing left over.
    lab.send("audio", False)
    lab.wait_for(lambda: lab.state["held"])
    lab.disconnect()
    assert not lab.state["held"] and not lab.state["fd"] and blank(lab.state)
    lab.device.replies = [[esu(left=39)]]
    lab.connect()
    lab.idle(.3)
    assert lab.spp_attempts() == 3 and blank(lab.state)
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 39)
    # The same when the Buds are unpaired.
    lab.send("audio", False)
    lab.wait_for(lambda: lab.state["held"])
    lab.device.set_paired(False)
    lab.wait_for(lambda: lab.state["status"] == "unpaired" and not lab.state["fd"])
    lab.wait_for(lambda: lab.peers[-1].closed)
    assert not lab.state["held"] and not lab.device.resets


def expiry_scenario(lab):
    """The output stays away (TEST_HOLD): the channel is really hung up, so BlueZ ends its
    session too and the next dial gets a socket without any reset."""
    peer = live(lab)
    lab.send("audio", False)
    lab.wait_for(lambda: lab.state["held"])
    for _ in range(3):                 # Repeated audio events don't extend it.
        lab.idle(.3)
        lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 1)
    assert blank(lab.state)
    lab.wait_for(lambda: peer.closed and lab.device.kept is None, 1)
    lab.idle(1.2)
    assert lab.spp_attempts() == 1, "Nothing dials while the output is away"
    lab.device.replies = [[esu(left=33)]]
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 33)
    assert lab.spp_attempts() == 2 and not lab.device.resets and not lab.log
    assert all(bytes(p.raw) == EXPECTED for p in lab.peers)


def stale_scenario(lab):
    """The hardware failure: BlueZ keeps a session this link closed (TEST_PLAIN_CLOSE), so
    ConnectProfile succeeds without a socket. One DisconnectProfile of the settings
    channel, on the target only, then one dial."""
    from buds4pro import A2DP, SPP
    live(lab)
    lab.decoy.connect_link()
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    assert lab.device.kept is not None, "BlueZ still has the session"
    lab.device.replies = [[esu(left=66)]]
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 66)
    assert lab.device.resets == [SPP] and lab.device.attempts == [SPP] * 3
    assert lab.state["issue"] is None and lab.state["solicited"]
    assert bytes(lab.peers[-1].raw) == EXPECTED
    assert lab.log.decode().count("connect:NoSocket") == 1
    assert lab.device.present.exists() and A2DP not in lab.device.attempts

    # The output leaves during the reset: no dial until it is back.
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    lab.device.replies = [[esu(left=65)]]
    lab.send("audio", True)
    lab.wait_for(lambda: len(lab.device.resets) == 2)
    lab.send("audio", False)
    lab.idle(1.5)
    assert lab.spp_attempts() == 4 and not lab.state["fd"] and not lab.state["dialing"]
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 65)
    assert lab.device.resets == [SPP] * 2 and lab.spp_attempts() == 5

    # BlueZ refuses the reset: one per stretch, dials stay capped; Retry allows one more.
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    lab.device.reset_error = "org.bluez.Error.InProgress"
    lab.send("audio", True)
    settled(lab, 8)
    assert len(lab.device.resets) == 3
    assert "reset:InProgress" in lab.log.decode()
    lab.device.reset_error = None
    lab.device.replies = [[esu(left=63)]]
    lab.send("refresh")
    lab.wait_for(lambda: lab.state["left"] == 63)
    assert len(lab.device.resets) == 4 and lab.spp_attempts() == 10

    # A reset that succeeds and changes nothing: not this link's session. Never repeated,
    # not even by Retry.
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    lab.device.reset_frees = False
    lab.send("audio", True)
    settled(lab, 13)
    lab.send("refresh")
    settled(lab, 16)
    assert len(lab.device.resets) == 5
    assert set(lab.device.resets) == {SPP} and not lab.decoy.resets


def foreign_session_scenario(lab):
    """Success without a socket when this link never had its own: someone else's session.
    Never reset, whatever the user presses, nor after a new Bluetooth connection."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "silent"
    lab.connect()
    lab.send("audio", True)
    settled(lab, 3)
    lab.send("refresh")
    settled(lab, 6)
    # An unasked socket that Retry replaces was not this link's own session either.
    lab.device.hand()
    lab.wait_for(lambda: lab.state["fd"])
    assert not lab.state["solicited"]
    lab.send("refresh")
    settled(lab, 9)
    assert not lab.device.resets and all(p.raw == b"" for p in lab.peers)
    # The Buds end our session themselves: BlueZ saw it too, so nothing is stale.
    lab.disconnect()
    live(lab, left=50)
    lab.device.spp = "silent"
    lab.peers[-1].sock.close()
    lab.peers[-1].closed = True
    before = lab.spp_attempts()
    settled(lab, before + 3)
    assert not lab.device.resets
    # Our own session, then a new Bluetooth connection: BlueZ's old one ended with it.
    lab.disconnect()
    live(lab, left=49)
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    lab.disconnect()
    lab.device.spp = "silent"
    before = lab.spp_attempts()
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == before + 1
                 and lab.state["issue"] == "connect:NoSocket", 6)
    lab.idle(.5)
    assert not lab.device.resets


RETRY = 5      # RETRY_DELAY in the two busy scenarios: well apart from the early retry.


def gaps(lab, start=0):
    times = lab.device.times[start:]
    return [later - earlier for earlier, later in zip(times, times[1:])]


def early(gap):
    return 1.8 <= gap < 3


def backed_off(gap):
    return RETRY - 1.1 <= gap < RETRY + 2    # timeout_add_seconds may shift by up to 1 s.


def busy_scenario(lab):
    """InProgress while BlueZ still connects the other profiles: one early retry per set of
    tries, then the normal delay, within the cap; cancelled with the link."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "first"

    # The observed case, on two Bluetooth connections in a row: each recovers early.
    for turn, left in enumerate((71, 72)):
        before = lab.spp_attempts()
        lab.device.busy, lab.device.replies = 1, [[esu(left=left)]]
        lab.connect()
        lab.send("audio", True)
        lab.wait_for(lambda: lab.state["issue"] == "connect:InProgress")
        for _ in range(3):                     # Audio events don't bring it forward.
            lab.send("audio", True)
        lab.wait_for(lambda: lab.state["left"] == left, 3)
        assert lab.spp_attempts() == before + 2 and early(*gaps(lab, before)), gaps(lab, before)
        assert lab.state["issue"] is None and lab.state["solicited"]
        assert len(lab.peers) == turn + 1 and bytes(lab.peers[-1].raw) == EXPECTED
        lab.disconnect()

    # Busy throughout: early once, then the normal delay, then nothing.
    before = lab.spp_attempts()
    lab.device.busy = 99
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == before + 3, 11)
    first, second = gaps(lab, before)
    assert early(first) and backed_off(second), (first, second)
    lab.idle(RETRY + 1.5)
    assert lab.spp_attempts() == before + 3 and lab.state["dials"] == 3, "Capped"

    # Retry by the user is a fresh set. The output leaving cancels the early retry, and its
    # return dials at once without earning another.
    before = lab.spp_attempts()
    lab.send("refresh")
    lab.wait_for(lambda: lab.spp_attempts() == before + 1 and not lab.state["dialing"])
    lab.send("audio", False)
    lab.idle(2.6)
    assert lab.spp_attempts() == before + 1, "No dial while the output is elsewhere"
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == before + 2, 1)
    lab.wait_for(lambda: lab.spp_attempts() == before + 3, 8)
    assert backed_off(gaps(lab, before)[1]), gaps(lab, before)

    # Disconnected while the early retry waits, and while the refusal is on its way.
    for wait in (0, 400):
        lab.disconnect()
        lab.device.busy_wait = wait
        before = lab.spp_attempts()
        lab.connect()
        lab.send("audio", True)
        lab.wait_for(lambda: lab.spp_attempts() == before + 1
                     and lab.state["dialing"] == bool(wait))
        lab.disconnect()
        lab.idle(3)
        assert lab.spp_attempts() == before + 1, "Nothing dials a disconnected device"
        assert not lab.state["dialing"] and not lab.state["fd"]
    assert len(lab.peers) == 2 and not lab.device.resets and lab.spp_attempts(lab.decoy) == 0


def reconnect_scenario(lab):
    """A late refusal from the old connection must not delay or taint the new one."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")
    lab.device.spp = "first"
    lab.device.busy, lab.device.busy_wait = 1, 1100
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.spp_attempts() == 1 and lab.state["dialing"])
    lab.disconnect()
    lab.device.replies = [[esu(left=68, right=70)]]
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["left"] == 68, 2)
    lab.idle(1.3)
    assert lab.spp_attempts() == 2 and len(lab.peers) == 1
    assert lab.state["right"] == 70 and lab.state["issue"] is None
    assert bytes(lab.peers[0].raw) == EXPECTED and not lab.device.resets


def not_busy_scenario(lab):
    """Only BlueZ's own InProgress, and only for ConnectProfile, is retried early."""
    lab.wait_for(lambda: lab.state.get("status") == "ready")

    def waits(count, what):
        """`count()` is 1 past any early retry, and the normal retry still comes."""
        start = time.monotonic()
        lab.idle(3.2)
        assert count() == 1, what
        lab.wait_for(lambda: count() == 2, RETRY)
        assert backed_off(time.monotonic() - start), what

    # The same refusal while registering the profile.
    lab.manager.refuse = "org.bluez.Error.InProgress"
    lab.connect()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["issue"] == "register:InProgress")
    waits(lambda: lab.manager.calls, "register")
    lab.manager.refuse = None
    lab.disconnect()

    for name, text in (("org.bluez.Error.Failed", "Operation already in progress"),
                       ("org.bluez.Error.NotAvailable", "InProgress"),
                       ("org.example.Error.InProgress", "br-connection-busy")):
        before = lab.spp_attempts()
        lab.device.busy, lab.device.refusal = 99, (name, text)
        lab.connect()
        lab.send("audio", True)
        lab.wait_for(lambda: lab.spp_attempts() == before + 1 and not lab.state["dialing"])
        waits(lambda: lab.spp_attempts() - before, name)
        lab.disconnect()

    # And for a reset of this link's own stale session.
    lab.device.busy = 0
    live(lab)
    lab.send("audio", False)
    lab.wait_for(lambda: not lab.state["held"] and not lab.state["fd"], 3)
    lab.device.reset_error = "org.bluez.Error.InProgress"
    before = lab.spp_attempts()
    lab.send("audio", True)
    lab.wait_for(lambda: lab.state["issue"] == "reset:InProgress")
    waits(lambda: lab.spp_attempts() - before, "reset")
    assert len(lab.device.resets) == 1


SCENARIOS = dict(handshake=handshake_scenario, order=order_scenario, retry=retry_scenario,
                 decoy=decoy_scenario, bounded=bounded_scenario, transient=transient_scenario,
                 expiry=expiry_scenario, stale=stale_scenario,
                 foreign_session=foreign_session_scenario, busy=busy_scenario,
                 not_busy=not_busy_scenario, reconnect=reconnect_scenario)
# Environment of the link process: a short hold, and a hang-up BlueZ does not notice.
OPTIONS = dict(expiry=dict(TEST_HOLD="1.2"),
               stale=dict(TEST_HOLD=".2", TEST_PLAIN_CLOSE="1", TEST_GRACE="300"),
               foreign_session=dict(TEST_HOLD=".2", TEST_GRACE="300"),
               busy=dict(TEST_RETRY=str(RETRY)),
               not_busy=dict(TEST_RETRY=str(RETRY), TEST_HOLD=".2", TEST_PLAIN_CLOSE="1"))


def run_scenario(name, directory):
    lab = Lab(Path(directory), **OPTIONS.get(name, {}))
    try:
        SCENARIOS[name](lab)
    finally:
        lab.close()


class Handshake(unittest.TestCase):
    def test_frame_is_the_captured_one(self):
        import buds4pro
        self.assertEqual(buds4pro.HANDSHAKE, EXPECTED)
        self.assertEqual(list(buds4pro.Frames().feed(EXPECTED)), [(0x88, b"\x01\x01\x22")])
        self.assertNotIn(buds4pro.MANAGER_INFO, {0x78, 0x84, 0x86, 0x92}, "Not a setting")
        # The Buds' 0x88 response is parsed (type bit set) and changes nothing.
        settings = buds4pro.Settings()
        frames = list(buds4pro.Frames().feed(manager_response()))
        self.assertEqual(frames, [(0x88, b"\x00")])
        self.assertEqual(settings.read(*frames[0]), set())
        self.assertIsNone(settings.revision)

    def run_private(self, name):
        with tempfile.TemporaryDirectory(prefix="buds4pro-link-") as folder:
            subprocess.run(["dbus-run-session", "--", sys.executable, "-B", __file__,
                            "--private", name, folder],
                           env={"PATH": "/usr/bin:/bin", "HOME": folder}, check=True,
                           timeout=150)

    def test_one_request_then_fragmented_status_and_commands(self):
        self.run_private("handshake")

    def test_reply_before_socket_and_late_or_second_sockets(self):
        self.run_private("order")

    def test_retry_requests_status_on_the_same_socket(self):
        self.run_private("retry")

    def test_decoy_unasked_unpaired_and_foreign_sockets_stay_silent(self):
        self.run_private("decoy")

    def test_drops_and_write_failure_are_bounded(self):
        self.run_private("bounded")

    def test_transient_output_loss_keeps_the_channel_silently(self):
        self.run_private("transient")

    def test_long_output_loss_hangs_up_so_bluez_lets_go(self):
        self.run_private("expiry")

    def test_stale_bluez_session_gets_one_targeted_reset(self):
        self.run_private("stale")

    def test_sessions_of_others_are_never_reset(self):
        self.run_private("foreign_session")

    def test_busy_bluez_gets_one_early_retry(self):
        self.run_private("busy")

    def test_other_errors_keep_the_normal_delay(self):
        self.run_private("not_busy")

    def test_rapid_reconnect_ignores_a_late_refusal(self):
        self.run_private("reconnect")

    def test_hang_up_reaches_a_duplicate_and_takes_any_descriptor(self):
        import bluetooth_link
        earbud, end = socket.socketpair()
        copy = end.dup()               # BlueZ's own.
        bluetooth_link.hang_up(end.detach())
        self.assertEqual(copy.recv(1), b"")
        watch = select.poll()
        watch.register(copy, 0)
        self.assertTrue(watch.poll(0)[0][1] & select.POLLHUP)
        earbud.close()
        copy.close()
        read, write = os.pipe()
        os.close(write)
        bluetooth_link.hang_up(read)   # Not a socket: still closed, no error.
        self.assertRaises(OSError, os.fstat, read)


if __name__ == "__main__":
    if sys.argv[1:] == ["--link"]:
        run_link()
    elif len(sys.argv) == 4 and sys.argv[1] == "--private":
        run_scenario(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
