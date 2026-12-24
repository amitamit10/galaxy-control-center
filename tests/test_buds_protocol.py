# SPDX-License-Identifier: GPL-3.0-or-later
"""Buds2 wear, touch-and-hold, edge volume and charging decoding against upstream layouts."""
import unittest

from test_protocol import CAPTURE
from buds2 import COMMANDS, HOLD_CODES, HOLD_OPTIONS, OP, Settings, encode

PAYLOAD = CAPTURE[4:-3]


def loaded(**changes):
    data = bytearray(PAYLOAD)
    for offset, value in changes.items():
        data[int(offset[1:])] = value
    settings = Settings()
    settings.read(0x61, bytes(data))
    return settings


class Buds2Features(unittest.TestCase):
    def test_capture_wear_hold_and_edge(self):
        settings = loaded()
        self.assertEqual(settings.features, dict(wearL="wearing", wearR="wearing", holdL="noise",
                                                 holdR="noise", edgeVolume=True, holdGesture=True))
        # Existing readout is untouched.
        self.assertEqual(set(settings.values), {"left", "right", "case", "noise", "ambient", "eq",
                                                "touch", "charging"})
        self.assertEqual(set(HOLD_OPTIONS), set(HOLD_CODES))
        self.assertTrue(set(OP) < COMMANDS)

    def test_defaults_before_any_reading(self):
        settings = Settings()
        self.assertEqual(settings.features, dict(wearL="unknown", wearR="unknown", holdL=None,
                                                 holdR=None, edgeVolume=None, holdGesture=None))
        for name, value in [("holdL", "volume"), ("holdR", "noise"), ("edgeVolume", True),
                            ("holdGesture", True)]:
            self.assertRaises(ValueError, settings.command, name, value)

    def test_placement_nibbles(self):
        for byte, expected in [(0x12, ("wearing", "idle")), (0x34, ("case", "closed")),
                               (0x00, ("disconnected", "disconnected")),
                               (0x59, ("unknown", "unknown"))]:
            settings = loaded(p6=byte)
            self.assertEqual((settings.features["wearL"], settings.features["wearR"]), expected)

    def test_hold_command_echoes_other_side_and_waits_for_ack(self):
        settings = loaded(p11=0x16)  # Left voice assistant, right is a custom code (6).
        self.assertEqual((settings.features["holdL"], settings.features["holdR"]), ("assistant", "other"))
        self.assertEqual(settings.command("holdL", "volume"), encode(0x92, [3, 6]))
        self.assertEqual(settings.command("holdR", "spotify"), encode(0x92, [1, 4]))
        self.assertEqual(settings.features["holdL"], "assistant", "Unchanged until acknowledged")
        self.assertEqual(settings.read(0x42, bytes([0x92, 3, 6])), {"holdL", "holdR"})
        self.assertEqual(settings.features["holdL"], "volume")
        self.assertEqual(settings.command("holdR", "noise"), encode(0x92, [3, 2]))
        for name, value in [("holdL", "other"), ("holdL", None), ("holdR", 3), ("holdX", "noise")]:
            with self.assertRaises(ValueError):
                settings.command(name, value)

    def test_unknown_hold_codes_show_as_other_and_stay_changeable(self):
        settings = loaded(p11=0x56)  # Both sides set elsewhere to codes this panel doesn't offer.
        self.assertEqual((settings.features["holdL"], settings.features["holdR"]), ("other", "other"))
        self.assertNotIn("other", HOLD_OPTIONS)
        self.assertRaises(ValueError, settings.command, "holdL", "other")
        # Changing one side echoes the other side's raw code, unchanged.
        self.assertEqual(settings.command("holdL", "volume"), encode(0x92, [3, 6]))
        self.assertEqual(settings.command("holdR", "noise"), encode(0x92, [5, 2]))
        self.assertEqual(settings.read(0x42, bytes([0x92, 3, 6])), {"holdL", "holdR"})
        self.assertEqual((settings.features["holdL"], settings.features["holdR"]), ("volume", "other"))
        self.assertEqual(settings.command("holdR", "spotify"), encode(0x92, [3, 4]))
        # Code 0 is a reported value too, not a missing one.
        self.assertEqual(loaded(p11=0x02).features["holdL"], "other")
        # No reading yet: still None, so the rows stay hidden and nothing can be sent.
        fresh = Settings()
        self.assertEqual((fresh.features["holdL"], fresh.features["holdR"]), (None, None))
        self.assertRaises(ValueError, fresh.command, "holdL", "volume")

    def test_short_hold_ack_is_ignored(self):
        settings = loaded()
        self.assertEqual(settings.read(0x42, bytes([0x92, 3])), set())
        self.assertEqual(settings.features["holdL"], "noise")

    def test_edge_volume_needs_revision_5(self):
        settings = loaded(p32=0)
        self.assertIs(settings.features["edgeVolume"], False)
        self.assertEqual(settings.command("edgeVolume", True), encode(0x95, [1]))
        self.assertEqual(settings.read(0x42, bytes([0x95, 1])), {"edgeVolume"})
        self.assertIs(settings.features["edgeVolume"], True)
        self.assertEqual(settings.read(0x42, bytes([0x95, 7])), set())
        for value in (1, None, "on"):
            self.assertRaises(ValueError, settings.command, "edgeVolume", value)
        old = loaded(p0=4)
        self.assertIsNone(old.features["edgeVolume"])
        self.assertRaises(ValueError, old.command, "edgeVolume", True)
        self.assertEqual(old.read(0x42, bytes([0x95, 1])), set())
        self.assertIsNone(old.features["edgeVolume"])
        self.assertIsNone(loaded(p32=2).features["edgeVolume"])

    def test_status_update_charging_and_wear(self):
        settings = loaded()
        settings.read(0x60, bytes([10, 40, 90, 1, 1, 0x23, 70, 0x15]))
        self.assertEqual(settings.values["charging"], 0x15)
        self.assertEqual((settings.values["left"], settings.values["case"]), (40, 70))
        self.assertEqual((settings.features["wearL"], settings.features["wearR"]), ("idle", "case"))
        older = loaded(p0=9)
        older.read(0x60, bytes([9, 40, 90, 1, 1, 0x11, 70, 0x15]))
        self.assertEqual(older.values["charging"], 0, "No charging byte before revision 10")

    def test_hold_gesture_switch_keeps_master_and_other_gestures(self):
        # Touch on, single and triple tap on, double tap and touch-and-hold off, call gestures on.
        settings = loaded(p10=0b10111010)
        self.assertEqual((settings.values["touch"], settings.features["holdGesture"]), (1, False))
        # A hold action can be assigned while the gesture is off; the switch turns it on.
        self.assertEqual(settings.command("holdL", "volume"), encode(0x92, [3, 2]))
        self.assertEqual(settings.command("holdGesture", True), encode(0x90, [1, 1, 0, 1, 1, 1, 1]))
        self.assertIs(settings.features["holdGesture"], False, "Unchanged until acknowledged")
        self.assertEqual(settings.read(0x42, bytes([0x90, 1, 1, 0, 1, 1, 1, 1])),
                         {"touch", "holdGesture"})
        self.assertIs(settings.features["holdGesture"], True)
        # Later master and per-gesture commands echo the acknowledged bits.
        self.assertEqual(settings.command("touch", 0), encode(0x90, [0, 1, 0, 1, 1, 1, 1]))
        self.assertEqual(settings.command("holdGesture", False), encode(0x90, [1, 1, 0, 1, 0, 1, 1]))
        # Touch off: the hold switch is still sent, keeping touch off.
        self.assertEqual(settings.read(0x42, bytes([0x90, 0, 1, 0, 1, 1, 1, 1])), {"touch", "holdGesture"})
        self.assertEqual(settings.values["touch"], 0)
        self.assertEqual(settings.command("holdGesture", False), encode(0x90, [0, 1, 0, 1, 0, 1, 1]))
        for value in (1, None, "on"):
            self.assertRaises(ValueError, settings.command, "holdGesture", value)

    def test_hold_gesture_by_revision(self):
        mid = loaded(p0=5, p10=0b10001110)  # Revision 4-6: four gesture bits, no call gestures.
        self.assertIs(mid.features["holdGesture"], False)
        self.assertEqual(mid.command("holdGesture", True), encode(0x90, [1, 1, 1, 1, 1]))
        self.assertEqual(mid.read(0x42, bytes([0x90, 1, 1, 1, 1, 1])), {"touch", "holdGesture"})
        self.assertIs(mid.features["holdGesture"], True)
        old = loaded(p0=3, p10=0)
        self.assertIsNone(old.features["holdGesture"])
        self.assertRaises(ValueError, old.command, "holdGesture", True)
        # Short or out-of-range touch acknowledgements never touch the gesture bits.
        settings = loaded()
        self.assertEqual(settings.read(0x42, bytes([0x90, 1])), {"touch"})
        self.assertIs(settings.features["holdGesture"], True)
        self.assertEqual(settings.read(0x42, bytes([0x90, 1, 1, 2, 1, 0, 1, 1])), set())
        self.assertIs(settings.features["holdGesture"], True)

    def test_partial_touch_ack_keeps_in_call_gestures(self):
        # Revision 10: touch on, all four gestures on, both in-call gestures on.
        settings = loaded(p10=0b10111111)
        full = encode(0x90, [0, 1, 1, 1, 1, 1, 1])
        self.assertEqual(settings.command("touch", 0), full)
        # Acks that leave out gesture bits (6 or 7 bytes on revision 7+), or any other
        # partial size, are rejected and change nothing.
        for size in (3, 4, 5, 6, 7, 9):
            ack = bytes([0x90, 0, 1, 1, 1, 0, 0, 0, 0])[:size]
            self.assertEqual(settings.read(0x42, ack), set(), size)
            self.assertEqual((settings.values["touch"], settings.features["holdGesture"]), (1, True))
            self.assertEqual(settings.gestures, 0b10111111, size)
        # The next outgoing commands still carry both in-call gestures.
        self.assertEqual(settings.command("touch", 0), full)
        self.assertEqual(settings.command("holdGesture", False), encode(0x90, [1, 1, 1, 1, 0, 1, 1]))
        # The documented master-only form still works and keeps every gesture bit.
        self.assertEqual(settings.read(0x42, bytes([0x90, 0])), {"touch"})
        self.assertEqual(settings.values["touch"], 0)
        self.assertEqual(settings.command("touch", 1), encode(0x90, [1, 1, 1, 1, 1, 1, 1]))
        # A full ack applies, including the in-call bits it reports.
        self.assertEqual(settings.read(0x42, bytes([0x90, 1, 1, 1, 1, 1, 0, 1])), {"touch", "holdGesture"})
        self.assertEqual(settings.command("touch", 0), encode(0x90, [0, 1, 1, 1, 1, 0, 1]))
        # Revision 4-6 still takes its own 6-byte ack and rejects the 8-byte one.
        mid = loaded(p0=5, p10=0b10001111)
        self.assertEqual(mid.read(0x42, bytes([0x90, 1, 1, 1, 1, 1, 1, 1])), set())
        self.assertEqual(mid.read(0x42, bytes([0x90, 1, 1, 1, 1, 0])), {"touch", "holdGesture"})
        self.assertIs(mid.features["holdGesture"], False)

    def test_disconnected_earbud_or_empty_reading_is_missing_not_zero(self):
        # Right earbud off the link (placement 0) with a cached level, and an empty case.
        settings = loaded()
        settings.read(0x60, bytes([10, 64, 37, 1, 1, 0x10, 0, 0]))
        self.assertEqual((settings.values["left"], settings.values["right"], settings.values["case"]),
                         (64, None, None))
        # A 0% that is charging is a real reading, and so is an earbud in the closed case.
        settings.read(0x60, bytes([10, 0, 30, 1, 1, 0x34, 0, 0x11]))
        self.assertEqual((settings.values["left"], settings.values["right"], settings.values["case"]),
                         (0, 30, 0))
        settings.read(0x60, bytes([10, 0, 30, 1, 1, 0x14, 50, 0]))
        self.assertIsNone(settings.values["left"], "0% and not charging is not a reading")
        full = loaded(p3=0, p6=0x10)
        self.assertEqual((full.values["left"], full.values["right"]), (100, None))

    def test_full_status_reports_every_command_for_pending_checks(self):
        settings = Settings()
        self.assertEqual(settings.read(0x61, PAYLOAD), set(COMMANDS))
        self.assertEqual(settings.get("holdR"), "noise")
        self.assertEqual(settings.get("eq"), 3)


if __name__ == "__main__":
    unittest.main()
