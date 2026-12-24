# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
from buds2 import Frames, Settings, OP, encode
from bridge import audio_outputs

# Public sample, GalaxyBudsClient.Tests/TestData/ExtendedStatusUpdate/Buds2_rev10.bin
# https://github.com/timschneeb/GalaxyBudsClient/tree/591e724/GalaxyBudsClient.Tests
CAPTURE = bytes.fromhex(
    "fd2810610a0364640101113300033f22"
    "01003c013c0102000366000100100000"
    "000011020101000000bea3dd")
ADDRESS = "02:11:22:33:44:55"


class Protocol(unittest.TestCase):
    def test_buds2_capture_and_control_values(self):
        settings = Settings()
        for opcode, data in Frames().feed(CAPTURE):
            settings.read(opcode, data)
        self.assertEqual(settings.revision, 10)
        self.assertEqual(settings.values, dict(left=100, right=100, case=51, noise=1,
                                              eq=3, touch=0, ambient=1, charging=0))
        self.assertEqual(settings.command("noise", 2)[3:-3], bytes([0x78, 2]))
        self.assertEqual(settings.command("eq", 1)[3:-3], bytes([0x86, 1]))
        self.assertEqual(settings.command("touch", 1)[3:-3], bytes([0x90] + [1]*7))

    def test_framing_split_across_any_two_reads(self):
        for i in range(len(CAPTURE) + 1):
            frames = Frames()
            events = list(frames.feed(CAPTURE[:i])) + list(frames.feed(CAPTURE[i:]))
            self.assertEqual(events, [(0x61, CAPTURE[4:-3])])
            self.assertEqual(len(frames.buf), 0)

    def test_bad_crc_invalid_size_and_fragment_cannot_poison_next_packet(self):
        broken = CAPTURE[:-3] + b"\x00\x00\xdd"
        fragment = b"\xfd\x28\x30" + CAPTURE[3:]
        self.assertEqual(list(Frames().feed(b"junk\xfd\x01\x10" + broken + fragment + CAPTURE)),
                         [(0x61, CAPTURE[4:-3])])

    def test_invalid_and_incomplete_readings(self):
        settings = Settings()
        for i in range(24):
            self.assertFalse(settings.read(0x61, CAPTURE[4:4+i]))
        self.assertIsNone(settings.revision)
        settings.read(0x60, bytes([10, 76, 255, 0, 1, 0x11, 101, 0x10]))
        self.assertEqual(settings.values["left"], 76)
        self.assertIsNone(settings.values["right"])
        self.assertIsNone(settings.values["case"])
        self.assertEqual(settings.values["charging"], 16)
        self.assertRaises(ValueError, settings.command, "noise", 0)

    def test_ambient_and_equalizer_confirm_only_valid_values(self):
        settings = Settings()
        settings.read(0x61, CAPTURE[4:-3])
        self.assertRaises(ValueError, settings.command, "ambient", 1)
        self.assertEqual(settings.read(0x77, bytes([2, 0])), {"noise"})
        self.assertEqual(settings.command("ambient", 0), encode(0x84, [0]))
        self.assertEqual(settings.values["ambient"], 1)
        self.assertEqual(settings.read(0x42, bytes([0x84, 0])), {"ambient"})
        self.assertEqual(settings.values["ambient"], 0)
        self.assertEqual(settings.read(0x42, bytes([0x86, 5])), {"eq"})
        self.assertEqual(settings.read(0x42, bytes([0x86, 255])), set())
        self.assertEqual(settings.values["eq"], 5)
        for name, val in [("eq", -1), ("noise", 3), ("touch", True), ("ambient", 3),
                          ("reset", 0), ("other", 100), ("eq", "4"), ("touch", 2)]:
            with self.assertRaises(ValueError):
                settings.command(name, val)

    def test_touch_preserves_custom_per_gesture_flags(self):
        data = bytearray(CAPTURE[4:-3])
        data[10] = 0b10101001
        for revision, expected in [(4, [0, 1, 0, 0, 1]), (7, [0, 1, 0, 0, 1, 0, 1]),
                                   (10, [0, 1, 0, 0, 1, 0, 1])]:
            settings = Settings()
            data[0] = revision
            settings.read(0x61, data)
            self.assertEqual(settings.values["touch"], 1)
            self.assertEqual(settings.command("touch", 0), encode(OP["touch"], expected))
        data[0], data[10] = 3, 1
        settings.read(0x61, data)
        self.assertEqual(settings.values["touch"], 0)
        self.assertEqual(settings.command("touch", 1), encode(0x90, [0]))

    def test_only_matched_speaker_and_specific_buds_output(self):
        target = "bluez_output.02_11_22_33_44_55.1"
        decoy = "bluez_output.02_11_22_33_44_56.1"
        sinks = [{"name": "alsa", "active_port": "analog-output-speaker",
                  "properties": {"device.api": "alsa"}}, {"name": decoy},
                 {"name": "bluez_input.02_11_22_33_44_55.2"}]
        self.assertEqual(audio_outputs(sinks, "alsa", ADDRESS), (None, "alsa", "speaker"))
        sinks.append({"name": target})
        self.assertEqual(audio_outputs(sinks, target, ADDRESS), (target, "alsa", "buds"))
        sinks[0]["active_port"] = "analog-output-headphones"
        self.assertEqual(audio_outputs(sinks, decoy, ADDRESS), (target, None, "other"))


if __name__ == "__main__":
    unittest.main()
