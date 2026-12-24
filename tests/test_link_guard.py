# SPDX-License-Identifier: GPL-3.0-or-later
"""BlueZ can leave the bus while it hands over a socket. That socket must still be closed."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "galaxy-buds@seuil.local"))

import dbus
from bluetooth_link import BudsLink, Reject

PATH = "/org/bluez/hci0/dev_02_00_00_00_00_01"


class GoneBus:
    def get_name_owner(self, _name):
        raise dbus.DBusException("gone", name="org.freedesktop.DBus.Error.NameHasNoOwner")


class Handle:
    def __init__(self, fd):
        self.fd = fd

    def take(self):
        return self.fd


class BluezLeavesTheBus(unittest.TestCase):
    def setUp(self):
        self.link = object.__new__(BudsLink)
        self.link.bus = GoneBus()
        self.link.path = PATH
        self.link.local = self.link.paired = self.link.connected = True
        self.link.fd = None
        self.link.issue = None

    def test_socket_is_closed_and_refused(self):
        ours, theirs = os.pipe()
        self.addCleanup(os.close, theirs)
        with self.assertRaises(Reject):
            BudsLink.NewConnection(self.link, PATH, Handle(ours), {}, sender=":1.5")
        with self.assertRaises(OSError):
            os.fstat(ours)
        self.assertIsNone(self.link.fd)

    def test_other_calls_are_refused(self):
        with self.assertRaises(Reject):
            BudsLink.RequestDisconnection(self.link, PATH, sender=":1.5")
        with self.assertRaises(Reject):
            BudsLink.Release(self.link, sender=":1.5")


if __name__ == "__main__":
    unittest.main()
