# SPDX-License-Identifier: GPL-3.0-or-later
"""A PipeWire endpoint and its BlueZ connection can arrive in either order."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"))
from bridge import Controller


class AudioOrder(unittest.TestCase):
    def setUp(self):
        self.c = c = Controller.__new__(Controller)
        c.closed = c.again = False
        c.target_generation = 1
        c.sink_seen = None
        c.busy = ""
        c.link = Mock(generation=1, status="ready", pending=None)
        c.action, c.emit, c._bind, c._connection = Mock(), Mock(), Mock(), Mock()

    def observe(self, linked, endpoint, selected="speaker"):
        self.c.link.connected = linked
        outputs = ("pro" if endpoint else None, "speaker", selected)
        self.c._snapshot((outputs, {}, True, {}), 1)

    def test_both_arrival_orders_select_once_and_only_when_usable(self):
        for link_first in (True, False):
            with self.subTest(link_first=link_first):
                self.observe(False, False)
                self.observe(link_first, not link_first)
                self.assertIsNone(self.c.buds)
                self.c.link.audio.assert_called_with(False)
                self.c.action.assert_not_called()
                self.observe(True, True)
                self.observe(True, True, "buds")
                self.observe(True, True, "speaker")
                self.c.action.assert_called_once_with("output", "buds")
                self.observe(False, True, "buds")
                self.assertIsNone(self.c.buds)
                self.assertNotEqual(self.c.selected, "buds")
                self.c.action.reset_mock()

    def test_never_take_over_at_startup_or_from_another_device(self):
        self.observe(True, True)
        self.observe(False, False)
        self.observe(True, True, "other")
        self.observe(True, True)
        self.c.action.assert_not_called()
