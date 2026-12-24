# SPDX-License-Identifier: GPL-3.0-or-later
"""The readout and deliberately small set of Buds2 (SM-R177) controls.

Wire format checked against GalaxyBudsClient's Buds2 rev10 capture. This is
the regular Samsung SPP channel, separate from Seuil's Continuity connection.
"""
import binascii
import struct

SPP = "2e73a4ad-332d-41fc-90e2-16bef06523f2"
A2DP = "0000110b-0000-1000-8000-00805f9b34fb"
EQ_NAMES = ("Normal", "Bass boost", "Soft", "Dynamic", "Clear", "Treble boost")
NOISE_NAMES = ("Off", "Noise cancelling", "Ambient sound")
LEVELS = ("Low", "Medium", "High")
OP = {"noise": 0x78, "ambient": 0x84, "eq": 0x86, "touch": 0x90}
LIMIT = {"noise": 3, "ambient": 3, "eq": 6, "touch": 2}

# GalaxyBudsClient 591e724: SET_TOUCHPAD_OPTION 0x92 [left, right], acknowledged as
# 0x42 [0x92, left, right]; OUTSIDE_DOUBLE_TAP 0x95 [0|1], acknowledged as 0x42 [0x95, v].
# StandardTouchMap byte codes. 5 and 6 are that client's own desktop custom actions:
# they are never offered and an unknown code is echoed back unchanged.
TOUCH_OPTION = 0x92
EDGE_VOLUME = 0x95
# ExtendedStatusUpdate byte 10 from revision 4 (AdvancedTouchLock): bit 7 is the touch
# master switch, bits 3..0 single, double, triple tap and touch-and-hold, bits 4 and 5
# double tap and touch-and-hold during calls (revision 7). LOCK_TOUCHPAD 0x90 sends and
# acknowledges [master, single, double, triple, hold(, call double, call hold)].
GESTURE_BITS = (3, 2, 1, 0)
CALL_BITS = (4, 5)
HOLD_BIT = 0
HOLD_CODES = {"assistant": 1, "noise": 2, "volume": 3, "spotify": 4}
HOLD_OPTIONS = {"noise": "Switch noise controls", "assistant": "Voice assistant",
                "volume": "Volume", "spotify": "Spotify"}
# A reported touch-and-hold code this panel doesn't offer (set by another app). It is
# shown as "Other" so the side stays changeable; it is never sent, and the raw code is
# echoed unchanged when only the opposite side is changed. None means no reading yet.
HOLD_OTHER = "other"
COMMANDS = frozenset(OP) | {"holdL", "holdR", "edgeVolume", "holdGesture"}
# PlacementStates: 0 disconnected, 1 wearing, 2 idle, 3 in case, 4 case closed.
PLACEMENT = ("disconnected", "wearing", "idle", "case", "closed")
CHARGING_BITS = {"left": 0x10, "right": 0x04, "case": 0x01}


def encode(opcode, payload):
    body = bytes([opcode]) + bytes(payload)
    crc = binascii.crc_hqx(body, 0)
    return b"\xfd" + struct.pack("<H", len(body) + 2) + body + struct.pack("<H", crc) + b"\xdd"


class Frames:
    def __init__(self):
        self.buf = bytearray()

    def feed(self, block):
        self.buf.extend(block)
        while self.buf:
            start = self.buf.find(b"\xfd")
            if start == -1:
                self.buf.clear()
                break
            del self.buf[:start]
            if len(self.buf) < 3:
                break
            header = int.from_bytes(self.buf[1:3], "little")
            size = header & 0x3ff
            if size < 3 or header & ~0x33ff:
                del self.buf[0]
                continue
            end = size + 4
            if len(self.buf) < end:
                break
            body = bytes(self.buf[3:end-3])
            checksum = int.from_bytes(self.buf[end-3:end-1], "little")
            if self.buf[end-1] != 0xdd or binascii.crc_hqx(body, 0) != checksum:
                del self.buf[0]
                continue
            del self.buf[:end]
            if not header & 0x2000:
                yield body[0], body[1:]


def percent(value):
    return value if 0 <= value <= 100 else None


def placement(nibble):
    return PLACEMENT[nibble] if nibble < len(PLACEMENT) else "unknown"


class Settings:
    def __init__(self):
        self.revision = None
        self.gestures = None
        self.values = dict.fromkeys(("left", "right", "case", "noise", "ambient", "eq", "touch"))
        self.values["charging"] = 0
        self.hold = None
        self.features = {"wearL": "unknown", "wearR": "unknown", "holdL": None, "holdR": None,
                         "edgeVolume": None, "holdGesture": None}

    def get(self, name):
        return self.features[name] if name in self.features else self.values[name]

    def _batteries(self, left, right, case, flags, place):
        """An earbud off the link, or a 0 that is not charging, is a missing reading.

        The Buds report 0 (or the last cached level) for an earbud that is not connected
        and 0 for a case they cannot reach. Showing, logging or alerting on those would
        be a fake reading.
        """
        charging = flags & 0x15
        levels = {"left": percent(left), "right": percent(right), "case": percent(case)}
        sides = {"left": place >> 4, "right": place & 0x0f}
        for part, level in levels.items():
            if level == 0 and not charging & CHARGING_BITS[part]:
                levels[part] = None
            elif part in sides and sides[part] == 0:
                levels[part] = None
        self.values.update(levels, charging=charging)

    def _placement(self, byte):
        self.features.update(wearL=placement(byte >> 4), wearR=placement(byte & 0x0f))

    def _gesture_flags(self):
        if self.revision is None or self.revision < 4 or self.gestures is None:
            return None
        return GESTURE_BITS + (CALL_BITS if self.revision >= 7 else ())

    def _hold(self, left, right):
        names = {code: name for name, code in HOLD_CODES.items()}
        self.hold = [left, right]
        self.features.update(holdL=names.get(left, HOLD_OTHER), holdR=names.get(right, HOLD_OTHER))

    def read(self, opcode, data):
        """Return the names explicitly confirmed in this validated frame."""
        if opcode == 0x61 and len(data) >= 24:
            self.revision = data[0]
            flags = data[36] if self.revision >= 10 and len(data) >= 37 else 0
            self._batteries(data[2], data[3], data[7], flags, data[6])
            for name, offset in (("noise", 12), ("eq", 9), ("ambient", 23)):
                self.values[name] = data[offset] if data[offset] < LIMIT[name] else None
            self.gestures = data[10]
            enabled = bool(data[10] & 0x80) if self.revision >= 4 else not data[10]
            self.values["touch"] = int(enabled)
            self.features["holdGesture"] = (bool(data[10] & 1 << HOLD_BIT)
                                            if self.revision >= 4 else None)
            self._placement(data[6])
            self._hold(data[11] >> 4, data[11] & 0x0f)
            # Edge double tap exists from Buds2 revision 5, at offset 32.
            self.features["edgeVolume"] = (bool(data[32]) if self.revision >= 5 and len(data) >= 33
                                           and data[32] <= 1 else None)
            return set(COMMANDS)
        if opcode == 0x60 and len(data) >= 7:
            # The charging byte (ChargingState) is only defined from revision 10.
            revision = self.revision if self.revision is not None else data[0]
            flags = data[7] if revision >= 10 and len(data) >= 8 else 0
            self._batteries(data[1], data[2], data[6], flags, data[5])
            self._placement(data[5])
        if opcode == 0x42 and len(data) >= 3 and data[0] == TOUCH_OPTION and self.hold:
            self._hold(data[1], data[2])
            return {"holdL", "holdR"}
        if opcode == 0x42 and len(data) >= 2 and data[0] == EDGE_VOLUME and data[1] <= 1:
            if self.features["edgeVolume"] is None:
                return set()
            self.features["edgeVolume"] = bool(data[1])
            return {"edgeVolume"}
        if opcode == 0x42 and len(data) > 2 and data[0] == OP["touch"] and self._gesture_flags():
            # Full acknowledgement: [0x90, master, single, double, triple, hold(, calls)].
            # Only the exact size for this revision is applied. A partial one (for example
            # without the in-call gestures on revision 7+) would otherwise clear the bits it
            # left out and the next command would turn those gestures off.
            flags = self._gesture_flags()
            if len(data) != 2 + len(flags) or any(b > 1 for b in data[1:]):
                return set()
            gestures = self.gestures & ~(0x80 | sum(1 << b for b in flags))
            gestures |= data[1] << 7
            for bit, value in zip(flags, data[2:]):
                gestures |= value << bit
            self.gestures = gestures
            self.values["touch"] = data[1]
            self.features["holdGesture"] = bool(gestures & 1 << HOLD_BIT)
            return {"touch", "holdGesture"}
        if opcode == 0x77 and data and data[0] <= 2:
            self.values["noise"] = data[0]
            return {"noise"}
        if opcode == 0x42 and len(data) >= 2:
            for name, code in OP.items():
                if code != data[0] or data[1] >= LIMIT[name]:
                    continue
                value = data[1]
                if name == "touch" and self.revision is not None and self.revision < 4:
                    value = 1 - value
                self.values[name] = value
                return {name}
        return set()

    def command(self, name, value):
        if name in ("holdL", "holdR"):
            if self.revision is None or not self.hold or not isinstance(value, str) or value not in HOLD_CODES:
                raise ValueError("Control unavailable")
            payload = list(self.hold)
            payload[1 if name == "holdR" else 0] = HOLD_CODES[value]
            return encode(TOUCH_OPTION, payload)
        if name == "holdGesture":
            flags = self._gesture_flags()
            if (flags is None or type(value) is not bool or self.values["touch"] is None
                    or self.features["holdGesture"] is None):
                raise ValueError("Control unavailable")
            gestures = self.gestures & ~(1 << HOLD_BIT) | int(value) << HOLD_BIT
            return encode(OP["touch"], [self.values["touch"], *((gestures >> b) & 1 for b in flags)])
        if name == "edgeVolume":
            if self.revision is None or self.features["edgeVolume"] is None or type(value) is not bool:
                raise ValueError("Control unavailable")
            return encode(EDGE_VOLUME, [int(value)])
        if (name not in OP or type(value) is not int or not 0 <= value < LIMIT[name]
                or self.revision is None or self.values[name] is None):
            raise ValueError("Control unavailable")
        if name == "ambient" and self.values["noise"] != 2:
            raise ValueError("Ambient sound is off")
        payload = [value]
        if name == "touch":
            # Echo each existing gesture preference, including in-call gestures.
            if self.revision < 4:
                payload = [1 - value]
            else:
                payload.extend((self.gestures >> bit) & 1 for bit in self._gesture_flags())
        return encode(OP[name], payload)
