# SPDX-License-Identifier: GPL-3.0-or-later
"""The readout and the verified controls of the Galaxy Buds4 Pro (SM-R640).

Same Samsung SPP channel and frame layout as the Buds2 (buds2.py keeps the shared
encoder and helpers), with the Buds4 Pro status layout and a framer that accepts the
sequence bits this model sets in the header. Sources and the evidence for each field
are in BUDS4PRO_PROTOCOL.md. Anything not confirmed for this model stays None and has
no command: no Buds2 control is carried over on trust.
"""
import binascii

from buds2 import A2DP, CHARGING_BITS, PLACEMENT, SPP, encode, percent, placement

__all__ = ("SPP", "A2DP", "Frames", "Settings", "COMMANDS", "HOLD_OPTIONS", "EQ_NAMES",
           "NOISE_NAMES", "LEVELS", "HANDSHAKE", "encode")

# Wire values index these tuples. 3 (Adaptive) is a Buds3-generation noise mode.
NOISE_NAMES = ("Off", "Noise cancelling", "Ambient sound", "Adaptive")
# 0 is the flat "Normal" curve. 7 is the custom curve (preset slot 6 + 1), which this
# panel neither offers nor names: a 7 reads as None.
EQ_NAMES = ("Normal", "Bass boost", "Soft", "Dynamic", "Clear", "Treble boost")
# Five ambient steps, 0..4. With extra-high ambient on, the Buds may report a sixth
# step, which is not offered and reads as None.
LEVELS = ("Level 1", "Level 2", "Level 3", "Level 4", "Level 5")
OP = {"noise": 0x78, "ambient": 0x84, "eq": 0x86}
LIMIT = {"noise": len(NOISE_NAMES), "ambient": len(LEVELS), "eq": len(EQ_NAMES)}

# Pinch and hold, per side: SET_TOUCHPAD_OPTION 0x92 [left, right], acknowledged as
# 0x42 [0x92, left, right]. StandardTouchMap codes; Samsung lists noise controls, voice
# assistant and Spotify (and app shortcuts without a known code) for the Buds4 Pro,
# and no volume action, so 3 is not offered. Any code not offered reads as "other",
# is never sent, and is echoed unchanged when only the opposite side changes.
TOUCH_OPTION = 0x92
HOLD_CODES = {"noise": 2, "assistant": 1, "spotify": 4}
HOLD_OPTIONS = {"noise": "Switch noise controls", "assistant": "Voice assistant",
                "spotify": "Spotify"}
HOLD_OTHER = "other"
COMMANDS = frozenset(OP) | {"holdL", "holdR"}

STATUS = 0x60
EXTENDED_STATUS = 0x61
# MANAGER_INFO request, byte for byte the one in the four omarchy-buds Buds4 Pro captures
# (30 identical requests): [1, client type 1 (ClientDeviceTypes.Samsung), Android SDK 34],
# header flags 0 (a request). Sent first on each of the 6 captured links, it was followed
# next by a 0x61 every time (44-79 ms where timed). No repeat on a live link is shown
# bringing one: the Buds answered with their own 0x88 response [0] or with other traffic,
# and sent 0x61 on their own after changes. It describes this computer to the Buds; it does
# not identify, pair with or authenticate the Buds and changes no setting. It is the only
# frame the link sends without a user command. See BUDS4PRO_PROTOCOL.md.
MANAGER_INFO = 0x88
MANAGER_INFO_PAYLOAD = (0x01, 0x01, 0x22)
HANDSHAKE = encode(MANAGER_INFO, MANAGER_INFO_PAYLOAD)
ACK = 0x42
NOISE_UPDATE = 0x77
LOCK_TOUCHPAD = 0x90
# Extended status: the shortest frame that reaches the Buds4 charging byte.
ESU_MIN = 44
CHARGING_AT = 43
# Gesture mask in status byte 10, Buds4 bit order.
HOLD_BIT, SWIPE_BIT = 0, 6
# A LOCK_TOUCHPAD acknowledgement on the Buds4 generation is exactly
# [0x90, master, single, double, triple, hold, call double, call hold, swipe,
#  lighting, quick launch].
LOCK_ACK_SIZE = 11
# Noise update byte 6: 1 marks a pinch-and-hold change (byte 0 is then the new mode);
# other markers announce placement, and byte 0 is then a temporary auto-off.
GESTURE_MARK = 1
# Earbud colour ids (little-endian words at 14 and 16) Samsung assigns to other models,
# Galaxy Buds (257) to Galaxy Buds4 (356) and the two "unknown" ids. Buds4 Pro ids are
# 359 to 361; an id outside every known range is accepted.
OTHER_COLOURS = frozenset(range(257, 357)) | {14336, 14337}

SOM, EOM = 0xFD, 0xDD
FRAGMENT = 0x2000
SIZE = 0x3FF
DOCKED = ("case", "closed")
SIDES = (("left", "wearL"), ("right", "wearR"))


def _valid_at(buf, pos):
    """Length of the complete frame with a matching EOM and CRC at buf[pos], else None."""
    if pos + 3 > len(buf) or buf[pos] != SOM:
        return None
    size = int.from_bytes(buf[pos+1:pos+3], "little") & SIZE
    end = pos + size + 4
    if size < 3 or end > len(buf) or buf[end-1] != EOM:
        return None
    body = memoryview(buf)[pos+3:end-3]
    if binascii.crc_hqx(body, 0) != int.from_bytes(buf[end-3:end-1], "little"):
        return None
    return end - pos


class Frames:
    """Reassembles messages from the RFCOMM stream.

    The size is the low 10 header bits. Bits 10-11 and 14-15 (a rolling sequence
    counter) are set on real Buds4 Pro frames and do not make a frame invalid; the EOM
    byte and the CRC decide. Fragments (bit 13) are dropped, as no status needs them.
    """

    def __init__(self):
        self.buf = bytearray()

    def feed(self, block):
        self.buf.extend(block)
        while self.buf:
            start = self.buf.find(SOM)
            if start == -1:
                self.buf.clear()
                break
            del self.buf[:start]
            if len(self.buf) < 3:
                break
            header = int.from_bytes(self.buf[1:3], "little")
            size = header & SIZE
            if size < 3:
                del self.buf[0]
                continue
            if len(self.buf) < size + 4:
                # Still arriving, unless this SOM is noise claiming a long size while a
                # complete frame already sits further along.
                later = None
                pos = self.buf.find(SOM, 1)
                while pos != -1:
                    if _valid_at(self.buf, pos):
                        later = pos
                        break
                    pos = self.buf.find(SOM, pos + 1)
                if later is None:
                    break
                del self.buf[:later]
                continue
            length = _valid_at(self.buf, 0)
            if length is None:
                del self.buf[0]
                continue
            body = bytes(self.buf[3:length-3])
            del self.buf[:length]
            if not header & FRAGMENT:
                yield body[0], body[1:]


class Settings:
    def __init__(self):
        self.revision = None
        # Another model's extended status was seen on this link: nothing more is applied.
        self.foreign = False
        self.values = dict.fromkeys(("left", "right", "case", "noise", "ambient", "eq", "touch"))
        self.values["charging"] = 0
        # touch, holdGesture and edgeVolume are the Buds2 writable controls: None here.
        # The Buds4 Pro gesture switches are readable but have no safe command (the
        # write must echo a lighting byte that is only reported after a write), so they
        # appear under separate read-only names.
        self.features = {"wearL": "unknown", "wearR": "unknown", "holdL": None, "holdR": None,
                         "edgeVolume": None, "holdGesture": None,
                         "holdGestureReadOnly": None, "swipeVolumeReadOnly": None}
        self.hold = None
        # The command sent and not yet answered: (name, value).
        self.sent = None
        self._raw = {"left": None, "right": None, "case": None}

    def get(self, name):
        return self.features[name] if name in self.features else self.values[name]

    def cancel(self):
        """Forget the command in flight (timed out or abandoned): a late
        acknowledgement must not confirm it."""
        self.sent = None

    # Battery, placement and charging.

    def _wear(self, left, right):
        self.features.update(wearL=placement(left), wearR=placement(right))

    def _docked(self):
        return any(self.features[key] in DOCKED for _, key in SIDES)

    def _settle(self):
        """Derive what the raw readings support.

        A charging bud is in the case even while its placement still says idle (the
        charging bit flips first). A charging bit on a bud being worn is invalid. The
        case is read over the charging contacts: with no bud docked its level and
        charging bit are 0 or stale. A bud that is disconnected, or reads 0 while not
        charging, has no level.
        """
        charging = self.values["charging"]
        for side, key in SIDES:
            if not charging & CHARGING_BITS[side]:
                continue
            if self.features[key] in ("idle", "disconnected"):
                self.features[key] = "case"
            elif self.features[key] not in DOCKED:
                charging &= ~CHARGING_BITS[side]
        if not self._docked():
            charging &= ~CHARGING_BITS["case"]
            self._raw["case"] = None
        self.values["charging"] = charging
        levels = {}
        for part, key in SIDES + (("case", None),):
            level = percent(self._raw[part]) if self._raw[part] is not None else None
            if level == 0 and not charging & CHARGING_BITS[part]:
                level = None
            if key and self.features[key] in ("disconnected", "unknown"):
                level = None
            levels[part] = level
        self.values.update(levels)

    def _status(self, left, right, case, place, charging):
        self._raw.update(left=left, right=right, case=case)
        self.values["charging"] = charging & 0x15
        self._wear(place >> 4, place & 0x0F)
        self._settle()

    def _hold(self, left, right):
        names = {code: name for name, code in HOLD_CODES.items()}
        self.hold = [left, right]
        self.features.update(holdL=names.get(left, HOLD_OTHER), holdR=names.get(right, HOLD_OTHER))

    def _gestures(self, hold, swipe):
        self.features.update(holdGestureReadOnly=bool(hold), swipeVolumeReadOnly=bool(swipe))

    @staticmethod
    def _other_model(data):
        colours = (int.from_bytes(data[14:16], "little"), int.from_bytes(data[16:18], "little"))
        return any(colour in OTHER_COLOURS for colour in colours)

    def _settled(self, *names):
        """A status reading supersedes the command in flight for the same setting."""
        if self.sent and self.sent[0] in names:
            self.sent = None

    # Incoming frames.

    def read(self, opcode, data):
        """Apply one validated frame and return the names it confirmed."""
        if self.foreign:
            return set()
        if opcode == EXTENDED_STATUS:
            return self._extended(data)
        if opcode == STATUS and len(data) >= 8:
            # The compact status applies from the first frame on this paired Buds4 Pro;
            # controls wait for the extended status.
            self._status(data[1], data[2], data[6], data[5], data[7])
            return {"left", "right", "case", "charging", "wearL", "wearR"}
        if self.revision is None:
            return set()
        if opcode == NOISE_UPDATE:
            return self._noise_update(data)
        if opcode == ACK and data:
            return self._ack(data)
        return set()

    def _extended(self, data):
        if len(data) < ESU_MIN:
            return set()
        if self._other_model(data):
            self.__init__()
            self.foreign = True
            return set()
        self.revision = data[0]
        self._status(data[2], data[3], data[7], data[6], data[CHARGING_AT])
        for name, offset in (("noise", 12), ("eq", 9), ("ambient", 23)):
            self.values[name] = data[offset] if data[offset] < LIMIT[name] else None
        self._hold(data[11] >> 4, data[11] & 0x0F)
        self._gestures(data[10] >> HOLD_BIT & 1, data[10] >> SWIPE_BIT & 1)
        self._settled(*COMMANDS)
        return set(COMMANDS) | {"left", "right", "case", "charging", "wearL", "wearR",
                                "holdGestureReadOnly", "swipeVolumeReadOnly"}

    def _noise_update(self, data):
        """0x77: [mode] alone, or [mode, placement, ..., marker at 6, ...].

        Byte 0 is the chosen mode only on a pinch-and-hold (marker 1). On a placement
        change it is the Buds' temporary auto-off and is not reported. This frame has no
        case or charging byte: a bud it shows out of the case stops charging, and a case
        level waits for the next status frame unless a bud was already docked.
        """
        if len(data) == 1:
            if data[0] >= LIMIT["noise"]:
                return set()
            self.values["noise"] = data[0]
            self._settled("noise")
            return {"noise"}
        if len(data) < 7:
            return set()
        changed = set()
        left, right = data[1] >> 4, data[1] & 0x0F
        if left < len(PLACEMENT) and right < len(PLACEMENT):
            if not self._docked():
                self._raw["case"] = None
            self._wear(left, right)
            for side, key in SIDES:
                if self.features[key] not in DOCKED:
                    self.values["charging"] &= ~CHARGING_BITS[side]
            self._settle()
            changed |= {"left", "right", "case", "charging", "wearL", "wearR"}
        if data[6] == GESTURE_MARK and data[0] < LIMIT["noise"]:
            self.values["noise"] = data[0]
            self._settled("noise")
            changed.add("noise")
        return changed

    def _ack(self, data):
        """Acknowledgements confirm only this panel's own last command.

        The Buds4 Pro answers a noise command with a result code (0), not the mode, so
        a 0 confirms the mode just sent. Ambient, equaliser and pinch-and-hold
        acknowledgements echo the values; an echo of anything else, or any other code,
        confirms nothing. A gesture acknowledgement only refreshes the read-only switches.
        """
        code = data[0]
        if code == LOCK_TOUCHPAD:
            if len(data) != LOCK_ACK_SIZE or max(data[1:9]) > 1:
                return set()
            self._gestures(data[5], data[8])
            return {"holdGestureReadOnly", "swipeVolumeReadOnly"}
        if self.sent is None:
            return set()
        name, wanted = self.sent
        if name in ("holdL", "holdR"):
            if code != TOUCH_OPTION or len(data) < 3:
                return set()
            self.sent = None
            if list(data[1:3]) != wanted:
                return set()
            self._hold(*wanted)
            return {"holdL", "holdR"}
        if code != OP[name] or len(data) < 2:
            return set()
        self.sent = None
        if data[1] != (0 if name == "noise" else wanted):
            return set()
        self.values[name] = wanted
        return {name}

    # Outgoing commands.

    def command(self, name, value):
        """The frame for one change. Every refusal raises ValueError."""
        if name in ("holdL", "holdR"):
            if (self.revision is None or not self.hold or type(value) is not str
                    or value not in HOLD_CODES):
                raise ValueError("Control unavailable")
            payload = list(self.hold)
            payload[1 if name == "holdR" else 0] = HOLD_CODES[value]
            self.sent = (name, payload)
            return encode(TOUCH_OPTION, payload)
        if (name not in OP or type(value) is not int or not 0 <= value < LIMIT[name]
                or self.revision is None or self.values[name] is None):
            raise ValueError("Control unavailable")
        if name == "ambient" and self.values["noise"] != 2:
            raise ValueError("Ambient sound is off")
        self.sent = (name, value)
        return encode(OP[name], [value])
