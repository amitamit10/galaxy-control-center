# SPDX-License-Identifier: GPL-3.0-or-later
"""Galaxy Buds4 Pro settings channel: framing, status decoding and the verified controls.

Real frames come from two public sources (see BUDS4PRO_PROTOCOL.md):
- hmarquez-solutions/omarchy-buds tests/fixtures, Buds4 Pro firmware revision 4 captures
  (MIT): tests/fixtures/buds4pro_rev4_link.hex and the payloads quoted below.
- timschneeb/GalaxyBudsClient GalaxyBudsClient.Tests/TestData/ExtendedStatusUpdate/
  Buds4Pro_rev4.bin (GPL-3.0), a second unit's extended status.
"""
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
import buds2  # noqa: E402
import buds4pro  # noqa: E402
from buds4pro import (A2DP, COMMANDS, EQ_NAMES, HOLD_OPTIONS, LEVELS, NOISE_NAMES, SPP,  # noqa: E402
                      Frames, Settings, encode)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "buds4pro_rev4_link.hex"
LINK = [bytes.fromhex(line) for line in FIXTURE.read_text().split("\n")
        if line and not line.startswith("#")]
STREAM = b"".join(LINK)
# GalaxyBudsClient Buds4Pro_rev4.bin: header 0x1041 (bit 12 set), another unit.
GBC_REV4 = bytes.fromhex(
    "fd411061040d4659010111000000ff220100670167010700049a000204100000000011020000000000"
    "00000000000000000000000101000000ff01010000000c00013825dd")
# omarchy-buds capture 1: right bud docked and charging (placement 0x23, byte 43 = 0x04),
# then both charging (byte 43 = 0x14) while the left placement still reads idle.
RIGHT_DOCKED = bytes.fromhex(
    "040d646301012364000 3ff220000670167010300049900020410010000001102000000000000000100"
    "0000040000010001010000 00ff0101000000000001".replace(" ", ""))
BOTH_CHARGING = bytes.fromhex(
    "040d64620101236400 03ff22000067016701030004990002041001000000110200000000000000010000"
    "00140000010001010000 00ff0101000000000001".replace(" ", ""))
# omarchy-buds capture 4: pinch-and-hold cycles (marker 01 at byte 6).
GESTURE_ANC = bytes.fromhex("0111010009090100010202")
GESTURE_AMBIENT = bytes.fromhex("0211010009090100020202")
# omarchy-buds capture 1: placement-only updates; byte 0 is the temporary auto-off.
LEFT_IDLE = bytes.fromhex("0221010009090202020202")
LEFT_CLOSED_CASE = bytes.fromhex("0241000009090e00020202")
AUTO_OFF_BOTH_IN = bytes.fromhex("0011010009090200020202")
# Public Buds2 rev10 sample already used by test_protocol.py.
BUDS2_CAPTURE = bytes.fromhex(
    "fd2810610a0364640101113300033f2201003c013c0102000366000100100000000011020101000000bea3dd")


def payloads(stream):
    return list(Frames().feed(stream))


def esu(**changes):
    """The captured extended status payload with byte overrides, e.g. esu(b9=1)."""
    data = bytearray(LINK[0][4:-3])
    for offset, value in changes.items():
        data[int(offset[1:])] = value
    return bytes(data)


def loaded(**changes):
    settings = Settings()
    assert settings.read(0x61, esu(**changes))
    return settings


def ack(code, value):
    return 0x42, bytes([code, value])


class Contract(unittest.TestCase):
    def test_exports_match_the_buds2_interface(self):
        self.assertEqual((SPP, A2DP), (buds2.SPP, buds2.A2DP))
        settings, old = Settings(), buds2.Settings()
        self.assertEqual(set(settings.values), set(old.values))
        self.assertTrue(set(old.features) <= set(settings.features))
        self.assertEqual(set(settings.features) - set(old.features),
                         {"holdGestureReadOnly", "swipeVolumeReadOnly"})
        self.assertIsNone(settings.revision)
        for name in ("noise", "left", "wearL", "swipeVolumeReadOnly"):
            settings.get(name)

    def test_only_verified_commands(self):
        self.assertEqual(COMMANDS, {"noise", "ambient", "eq", "holdL", "holdR"})
        self.assertEqual(HOLD_OPTIONS, {"noise": "Switch noise controls",
                                        "assistant": "Voice assistant", "spotify": "Spotify"})
        self.assertEqual(buds4pro.HOLD_CODES, {"assistant": 1, "noise": 2, "spotify": 4})
        self.assertFalse({"touch", "holdGesture", "edgeVolume", "holdGestureReadOnly",
                          "swipeVolumeReadOnly"} & COMMANDS)
        self.assertEqual(NOISE_NAMES, ("Off", "Noise cancelling", "Ambient sound", "Adaptive"))
        self.assertEqual(EQ_NAMES, buds2.EQ_NAMES)
        self.assertEqual(len(LEVELS), 5)

    def test_defaults_are_unknown(self):
        settings = Settings()
        self.assertEqual(settings.values, dict(left=None, right=None, case=None, noise=None,
                                              ambient=None, eq=None, touch=None, charging=0))
        self.assertEqual(settings.features, dict(wearL="unknown", wearR="unknown", holdL=None,
                                                 holdR=None, edgeVolume=None, holdGesture=None,
                                                 holdGestureReadOnly=None,
                                                 swipeVolumeReadOnly=None))


class Framing(unittest.TestCase):
    def test_real_stream_with_sequence_bits(self):
        frames = payloads(STREAM)
        self.assertEqual([op for op, _ in frames],
                         [0x61, 0xC2, 0x88, 0xC2, 0x61, 0x60, 0xC2, 0xF7, 0x77, 0xF7, 0xF7])
        headers = {int.from_bytes(f[1:3], "little") & ~0x3FF for f in LINK}
        self.assertTrue({0x4000, 0x8000, 0xC000, 0x1400, 0x9400} <= headers)
        # The Buds2 framer rejects those headers: it is not reused for this model.
        self.assertLess(len(list(buds2.Frames().feed(STREAM))), len(frames))

    def test_any_split_point(self):
        expected = payloads(STREAM)
        for cut in range(len(STREAM)):
            frames = Frames()
            got = list(frames.feed(STREAM[:cut])) + list(frames.feed(STREAM[cut:]))
            self.assertEqual(got, expected, cut)
        frames = Frames()
        self.assertEqual([p for b in STREAM for p in frames.feed(bytes([b]))], expected)

    def test_garbage_and_corruption_resync(self):
        good = encode(0x60, b"\x01\x50\x50\x01\x01\x11\x64\x00")
        bad_crc = bytearray(good)
        bad_crc[-2] ^= 0xFF
        bad_eom = bytearray(good)
        bad_eom[-1] = 0x00
        stream = b"\x00\xdd\xfd" + bytes(bad_crc) + bytes(bad_eom) + b"\xfd\x01\x00" + good
        self.assertEqual(payloads(stream), [(0x60, good[4:-3])])

    def test_noise_som_claiming_a_long_frame(self):
        good = encode(0x77, b"\x01")
        frames = Frames()
        self.assertEqual(list(frames.feed(b"\xfd\xff\x03\x00" + good)), [(0x77, b"\x01")])
        self.assertEqual(frames.buf, bytearray())

    def test_partial_frame_waits(self):
        frames = Frames()
        self.assertEqual(list(frames.feed(LINK[0][:30])), [])
        self.assertEqual(len(list(frames.feed(LINK[0][30:]))), 1)

    def test_fragments_are_dropped_and_large_sizes_kept(self):
        body = bytes([0xF2]) + bytes(600)
        frame = bytearray(encode(0xF2, bytes(600)))
        self.assertEqual(int.from_bytes(frame[1:3], "little"), len(body) + 2)
        self.assertEqual(payloads(bytes(frame)), [(0xF2, bytes(600))])
        frame[2] |= 0x20
        self.assertEqual(payloads(bytes(frame)), [])

    def test_commands_round_trip_without_flags(self):
        message = Settings.command(loaded(), "eq", 1)
        self.assertEqual(int.from_bytes(message[1:3], "little") & ~0x3FF, 0)
        self.assertEqual(payloads(message), [(0x86, b"\x01")])


class Status(unittest.TestCase):
    def test_captured_extended_status(self):
        settings = Settings()
        changed = set()
        for opcode, data in payloads(STREAM):
            changed |= settings.read(opcode, data)
        self.assertEqual(settings.revision, 4)
        # Both buds worn: the case byte (0x00 here) is not a measurement.
        self.assertEqual(settings.values, dict(left=98, right=94, case=None, noise=2, ambient=2,
                                              eq=3, touch=None, charging=0))
        self.assertEqual(settings.features, dict(wearL="wearing", wearR="wearing",
                                                 holdL="noise", holdR="noise", edgeVolume=None,
                                                 holdGesture=None, holdGestureReadOnly=True,
                                                 swipeVolumeReadOnly=True))
        self.assertTrue(COMMANDS <= changed)

    def test_second_unit_from_galaxybudsclient(self):
        settings = Settings()
        for opcode, data in payloads(GBC_REV4):
            settings.read(opcode, data)
        self.assertEqual(settings.revision, 4)
        self.assertEqual(settings.values, dict(left=70, right=89, case=None, noise=1, ambient=2,
                                              eq=0, touch=None, charging=0))

    def test_charging_byte_43(self):
        settings = Settings()
        settings.read(0x61, RIGHT_DOCKED)
        self.assertEqual(settings.values["charging"], 0x04)
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("idle", "case"))
        self.assertEqual(settings.values["case"], 100)
        settings.read(0x61, BOTH_CHARGING)
        self.assertEqual(settings.values["charging"], 0x14)
        # The charging bit flips before the placement nibble: the left bud is docked.
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("case", "case"))
        # Byte 42 is head tracking, not charging.
        self.assertEqual(loaded(b42=0x15).values["charging"], 0)
        self.assertEqual(loaded(b6=0x33, b43=0xFF).values["charging"], 0x15)
        self.assertEqual(loaded(b43=0xFF).values["charging"], 0)

    def test_missing_readings(self):
        settings = loaded(b2=0, b3=101, b6=0x01)
        self.assertEqual((settings.values["left"], settings.values["right"]), (None, None))
        self.assertEqual(settings.get("wearL"), "disconnected")
        settings = loaded(b2=0, b43=0x10, b6=0x31)
        self.assertEqual(settings.values["left"], 0)
        settings = loaded(b6=0x75)
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("unknown", "unknown"))
        self.assertEqual((settings.values["left"], settings.values["right"]), (None, None))
        self.assertIsNone(loaded(b6=0x13, b7=0).values["case"])
        self.assertEqual(loaded(b6=0x14, b7=0, b43=0x01).values["case"], 0)
        self.assertIsNone(loaded(b6=0x13, b7=0xFF).values["case"])

    def test_out_of_range_options_stay_unknown(self):
        settings = loaded(b12=4, b9=7, b23=5)
        self.assertEqual((settings.values["noise"], settings.values["eq"],
                          settings.values["ambient"]), (None, None, None))
        for name in ("noise", "eq", "ambient"):
            self.assertRaises(ValueError, settings.command, name, 0)
        self.assertEqual(loaded(b12=3).values["noise"], 3)
        self.assertEqual(loaded(b10=0xBF).features["swipeVolumeReadOnly"], False)
        self.assertEqual(loaded(b10=0x40).features["holdGestureReadOnly"], False)

    def test_buds2_writable_gesture_names_stay_unset(self):
        settings = loaded(b10=0x00)
        self.assertEqual([settings.get(k) for k in ("touch", "holdGesture", "edgeVolume")],
                         [None] * 3)
        settings = loaded(b11=0x13)
        self.assertEqual((settings.get("holdL"), settings.get("holdR")), ("assistant", "other"))
        settings = loaded(b11=0x4F)
        self.assertEqual((settings.get("holdL"), settings.get("holdR")), ("spotify", "other"))

    def test_short_extended_status_is_not_applied(self):
        settings = Settings()
        self.assertEqual(settings.read(0x61, esu()[:43]), set())
        for opcode, data in buds2.Frames().feed(BUDS2_CAPTURE):
            self.assertEqual(settings.read(opcode, data), set())
        self.assertIsNone(settings.revision)
        self.assertFalse(settings.foreign)
        self.assertTrue(settings.read(0x61, esu()))

    def test_other_model_locks_the_link_out(self):
        # A full-length frame with a Buds2 (316), Buds4 (355) or "unknown" Buds2 colour id.
        for colour in (316, 355, 14337):
            settings = Settings()
            settings.read(0x60, b"\x01\x64\x64\x01\x01\x11\x64\x00")
            word = colour.to_bytes(2, "little")
            self.assertEqual(settings.read(0x61, esu(b16=word[0], b17=word[1])), set())
            self.assertTrue(settings.foreign)
            self.assertIsNone(settings.revision)
            self.assertEqual(settings.values, Settings().values)
            for opcode, data in [(0x61, esu()), (0x60, b"\x01\x64\x64\x01\x01\x11\x64\x00"),
                                 (0x77, b"\x01")]:
                self.assertEqual(settings.read(opcode, data), set())
            self.assertRaises(ValueError, settings.command, "noise", 1)
        # An id no other model uses is accepted.
        self.assertTrue(Settings().read(0x61, esu(b14=0, b15=0, b16=0, b17=0)))

    def test_compact_status_applies_before_the_extended_status(self):
        settings = Settings()
        changed = settings.read(0x60, b"\x01\x64\x5a\x01\x01\x13\x37\x05")
        self.assertEqual(changed, {"left", "right", "case", "charging", "wearL", "wearR"})
        self.assertEqual(settings.values, dict(left=100, right=90, case=55, noise=None,
                                              ambient=None, eq=None, touch=None, charging=5))
        self.assertIsNone(settings.revision)
        self.assertRaises(ValueError, settings.command, "noise", 1)
        self.assertRaises(ValueError, settings.command, "holdL", "noise")
        for opcode, data in [(0x77, GESTURE_ANC), (0x77, b"\x01"), ack(0x78, 0), (0x84, b"\x02")]:
            self.assertEqual(settings.read(opcode, data), set())
        self.assertIsNone(settings.values["noise"])

    def test_charging_bits_need_a_dock(self):
        # Charging reported for a worn bud, and for the case with nothing docked: invalid.
        settings = Settings()
        settings.read(0x60, b"\x01\x64\x5a\x01\x01\x11\x64\x15")
        self.assertEqual(settings.values["charging"], 0)
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("wearing", "wearing"))
        self.assertIsNone(settings.values["case"])
        settings.read(0x60, b"\x01\x64\x5a\x01\x01\x14\x64\x15")
        self.assertEqual(settings.values["charging"], 0x05)
        self.assertEqual(settings.values["case"], 100)

    def test_status_update(self):
        settings = loaded()
        changed = settings.read(0x60, bytes.fromhex("016462010122640 4".replace(" ", "")))
        self.assertTrue({"left", "right", "charging", "wearR"} <= changed)
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("idle", "case"))
        self.assertEqual(settings.values["charging"], 4)
        self.assertEqual(settings.values["case"], 100)
        before = dict(settings.values)
        self.assertEqual(settings.read(0x60, bytes.fromhex("01646201012264")), set())
        self.assertEqual(settings.values, before)

    def test_ignored_frames(self):
        settings = loaded()
        before = dict(settings.values), dict(settings.features)
        for opcode, data in [(0x2D, b"\x00\x01\x2a\x01\x01\xff\xc8\x00"), (0x88, b"\x00"),
                             (0x84, b"\x01"), (0x42, b"\x78"), (0x42, b""), (0x77, b""),
                             (0x77, b"\x01\x11"), (0x77, b"\x09"), (0xF2, b"")]:
            self.assertEqual(settings.read(opcode, data), set())
        self.assertEqual((settings.values, settings.features), before)


class NoiseUpdates(unittest.TestCase):
    def test_gesture_marker_sets_the_mode(self):
        settings = loaded()
        self.assertIn("noise", settings.read(0x77, GESTURE_ANC))
        self.assertEqual(settings.values["noise"], 1)
        settings.read(0x77, GESTURE_AMBIENT)
        self.assertEqual(settings.values["noise"], 2)
        self.assertEqual(settings.read(0x77, b"\x03"), {"noise"})
        self.assertEqual(settings.values["noise"], 3)

    def test_placement_frames_keep_the_mode(self):
        settings = loaded(b12=2)
        changed = settings.read(0x77, AUTO_OFF_BOTH_IN)
        self.assertNotIn("noise", changed)
        self.assertEqual(settings.values["noise"], 2)
        settings.read(0x77, LEFT_IDLE)
        self.assertEqual((settings.get("wearL"), settings.get("wearR")), ("idle", "wearing"))
        # Fixture frame: marker 0x08, placement only.
        settings.read(*payloads(LINK[8])[0])
        self.assertEqual((settings.get("wearL"), settings.values["noise"]), ("wearing", 2))

    def test_dock_and_undock_without_a_case_byte(self):
        settings = Settings()
        settings.read(0x61, RIGHT_DOCKED)
        self.assertEqual(settings.values["case"], 100)
        settings.read(0x77, bytes.fromhex("0213010009090200020202"))
        self.assertEqual(settings.values["case"], 100)
        # The right bud leaves the case: no longer charging, the case is unread.
        settings.read(0x77, bytes.fromhex("0211010009090200020202"))
        self.assertEqual((settings.values["charging"], settings.values["case"]), (0, None))
        # A fresh dock has no case byte yet.
        settings.read(0x77, LEFT_CLOSED_CASE)
        self.assertEqual(settings.get("wearL"), "closed")
        self.assertIsNone(settings.values["case"])
        settings.read(0x60, bytes.fromhex("0164630101416401"))
        self.assertEqual(settings.values["case"], 100)

    def test_disconnected_bud_loses_its_level(self):
        settings = loaded()
        settings.read(0x77, bytes.fromhex("0201010009090200020202"))
        self.assertIsNone(settings.values["left"])
        self.assertEqual(settings.values["right"], 94)


class Commands(unittest.TestCase):
    def test_wire_bytes(self):
        settings = loaded()
        for value in range(4):
            self.assertEqual(settings.command("noise", value)[3:-3], bytes([0x78, value]))
        for value in range(6):
            self.assertEqual(settings.command("eq", value)[3:-3], bytes([0x86, value]))
        for value in range(5):
            self.assertEqual(settings.command("ambient", value)[3:-3], bytes([0x84, value]))

    def test_refused(self):
        settings = loaded(b12=1)
        self.assertRaises(ValueError, settings.command, "ambient", 1)
        for name, value in [("noise", 4), ("noise", -1), ("noise", True), ("noise", "1"),
                            ("eq", 6), ("eq", 1.0), ("touch", 1), ("holdL", "volume"),
                            ("holdR", "other"), ("holdL", 2), ("holdR", None),
                            ("edgeVolume", True), ("holdGesture", True),
                            ("holdGestureReadOnly", False), ("swipeVolumeReadOnly", False),
                            ("swipeVolume", False), ("lighting", 1)]:
            self.assertRaises(ValueError, settings.command, name, value)
        self.assertIsNone(settings.sent)
        self.assertRaises(ValueError, Settings().command, "noise", 1)


class HoldOptions(unittest.TestCase):
    def test_sides_echo_the_opposite_raw_code(self):
        settings = loaded(b11=0x29)
        self.assertEqual((settings.get("holdL"), settings.get("holdR")), ("noise", "other"))
        self.assertEqual(settings.command("holdL", "spotify")[3:-3], bytes([0x92, 4, 9]))
        self.assertEqual(settings.command("holdR", "assistant")[3:-3], bytes([0x92, 2, 1]))
        self.assertRaises(ValueError, settings.command, "holdR", "volume")

    def test_acknowledged_change(self):
        settings = loaded()
        settings.command("holdR", "spotify")
        self.assertEqual(settings.read(*ack(0x86, 4)), set())
        self.assertEqual(settings.read(0x42, bytes([0x92, 2])), set())
        self.assertEqual(settings.read(0x42, bytes([0x92, 2, 4])), {"holdL", "holdR"})
        self.assertEqual((settings.get("holdL"), settings.get("holdR")), ("noise", "spotify"))
        self.assertEqual(settings.hold, [2, 4])

    def test_contrary_acknowledgement_changes_nothing(self):
        settings = loaded()
        settings.command("holdL", "assistant")
        self.assertEqual(settings.read(0x42, bytes([0x92, 2, 2])), set())
        self.assertEqual(settings.get("holdL"), "noise")
        self.assertIsNone(settings.sent)

    def test_gesture_acknowledgement_is_read_only(self):
        settings = loaded()
        # [0x90, master, single, double, triple, hold, call double, call hold, swipe,
        #  lighting, quick launch], GalaxyBudsClient LockTouchpadTests layout.
        changed = settings.read(0x42, bytes([0x90, 1, 1, 0, 0, 0, 1, 0, 0, 2, 3]))
        self.assertEqual(changed, {"holdGestureReadOnly", "swipeVolumeReadOnly"})
        self.assertEqual((settings.get("holdGestureReadOnly"), settings.get("swipeVolumeReadOnly")),
                         (False, False))
        for bad in ([0x90, 1, 1, 0, 0, 1, 1, 0, 1, 2], [0x90, 1, 1, 0, 0, 2, 1, 0, 1, 2, 3]):
            self.assertEqual(settings.read(0x42, bytes(bad)), set())
        self.assertIsNone(settings.get("holdGesture"))


class Acknowledgements(unittest.TestCase):
    def link(self, settings, key, value, frames):
        """bluetooth_link._read's pending logic: confirmed, refused or still waiting."""
        settings.command(key, value)
        for opcode, data in frames:
            changed = settings.read(opcode, data)
            if key in changed:
                return "confirmed" if settings.get(key) == value else (
                    "refused" if opcode == 0x42 else "waiting")
        return "waiting"

    def test_noise_ack_is_a_result_code(self):
        settings = loaded(b12=2)
        self.assertEqual(self.link(settings, "noise", 1, [ack(0x78, 0)]), "confirmed")
        self.assertEqual(settings.values["noise"], 1)
        self.assertEqual(self.link(settings, "noise", 3, [ack(0x78, 3)]), "waiting")
        self.assertEqual(settings.values["noise"], 1)
        # A later gesture frame still confirms.
        self.assertEqual(self.link(settings, "noise", 2, [(0x77, GESTURE_AMBIENT)]), "confirmed")

    def test_echoed_acks(self):
        settings = loaded()
        self.assertEqual(self.link(settings, "eq", 5, [ack(0x86, 5)]), "confirmed")
        self.assertEqual(self.link(settings, "eq", 1, [ack(0x86, 0)]), "waiting")
        self.assertEqual(settings.values["eq"], 5)
        self.assertEqual(self.link(settings, "ambient", 4, [ack(0x84, 4)]), "confirmed")
        self.assertEqual(settings.values["ambient"], 4)

    def test_unrelated_or_repeated_acks(self):
        settings = loaded()
        self.assertEqual(settings.read(*ack(0x86, 1)), set())
        settings.command("eq", 1)
        self.assertEqual(settings.read(*ack(0x78, 0)), set())
        self.assertEqual(settings.read(*ack(0x90, 1)), set())
        self.assertEqual(settings.read(*ack(0x86, 1)), {"eq"})
        self.assertEqual(settings.read(*ack(0x86, 1)), set())

    def test_cancelled_command_is_not_confirmed_late(self):
        settings = loaded()
        settings.command("eq", 1)
        settings.cancel()
        self.assertEqual(settings.read(*ack(0x86, 1)), set())
        self.assertEqual(settings.values["eq"], 3)
        settings.command("noise", 1)
        settings.cancel()
        self.assertEqual(settings.read(*ack(0x78, 0)), set())
        self.assertEqual(settings.values["noise"], 2)

    def test_newer_status_supersedes_the_command(self):
        settings = loaded()
        settings.command("eq", 1)
        settings.read(0x61, esu(b9=4))
        self.assertEqual(settings.read(*ack(0x86, 1)), set())
        self.assertEqual(settings.values["eq"], 4)
        settings.command("noise", 1)
        settings.read(0x77, GESTURE_AMBIENT)
        self.assertEqual(settings.read(*ack(0x78, 0)), set())
        self.assertEqual(settings.values["noise"], 2)
        # A placement-only update does not.
        settings.command("noise", 1)
        settings.read(0x77, LEFT_IDLE)
        self.assertEqual(settings.read(*ack(0x78, 0)), {"noise"})

    def test_extended_status_confirms(self):
        settings = loaded()
        self.assertEqual(self.link(settings, "eq", 2, [(0x61, esu(b9=2))]), "confirmed")
        self.assertEqual(self.link(settings, "eq", 4, [(0x61, esu(b9=2))]), "waiting")


class Robustness(unittest.TestCase):
    def test_random_bytes_never_raise_or_invent(self):
        rng = random.Random(4)
        for _ in range(300):
            settings = loaded() if rng.random() < 0.5 else Settings()
            frames = Frames()
            blob = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))
            if rng.random() < 0.5:
                blob += encode(rng.choice([0x60, 0x61, 0x77, 0x42]),
                               bytes(rng.randrange(256) for _ in range(rng.randrange(0, 70))))
            for opcode, data in frames.feed(blob):
                self.assertIsInstance(settings.read(opcode, data), set)
            values = settings.values
            for part in ("left", "right", "case"):
                self.assertTrue(values[part] is None or 0 <= values[part] <= 100)
            for name, names in (("noise", NOISE_NAMES), ("eq", EQ_NAMES), ("ambient", LEVELS)):
                self.assertTrue(values[name] is None or 0 <= values[name] < len(names))
            self.assertIsNone(values["touch"])
            self.assertEqual(values["charging"] & ~0x15, 0)
            self.assertIn(settings.get("wearL"), buds2.PLACEMENT + ("unknown",))
            self.assertLessEqual(len(frames.buf), 1027)


if __name__ == "__main__":
    unittest.main()
