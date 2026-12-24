# Galaxy Buds4 Pro settings channel

`galaxy-buds@seuil.local/buds4pro.py` reads and changes the Galaxy Buds4 Pro (SM-R640)
over Samsung's own RFCOMM service. It has the same interface as `buds2.py`:

```python
from buds4pro import SPP, A2DP, Frames, Settings, COMMANDS, HOLD_OPTIONS, EQ_NAMES, NOISE_NAMES, LEVELS
from buds4pro import HANDSHAKE   # the one status request, see "Status request" below
```

A setting goes in only when the wire meaning is confirmed for the Buds4 Pro. Everything
else stays `None` and has no command. No Buds2 write is reused because it worked on the
Buds2.

## Sources

| Source | What it gives |
|---|---|
| hmarquez-solutions/omarchy-buds 74fde21, `tests/fixtures` (MIT) | Real Buds4 Pro captures at firmware revision 4: a raw 75-second RFCOMM capture and four decoded logs (`buds4pro-capture-1..4.log`), which also show what the client sent. Its author also reports how the buds behave (noise acknowledgements, placement-only noise updates, charging before placement). `daemon/omarchy-buds` sends the MANAGER_INFO request on link up and repeats it as a status nudge. |
| timschneeb/GalaxyBudsClient 591e724 (GPL-3.0) | `Message/Encoder/ManagerInfoEncoder.cs` (the MANAGER_INFO payload) and `Message/SppMessage.cs` (a request sets no type bit). PR 689, which added the Buds4 Pro. Commit eda42d8, which corrected the touch layout and the status tail against the official app. `Buds4ProDeviceSpec`, the `ExtendedStatusUpdateDecoder` Buds4 branch, `LockTouchpadEncoder`/`LockTouchpadAckParameter` and their tests, `StandardTouchMap`, `SetTouchOptionsEncoder`. Also `TestData/ExtendedStatusUpdate/Buds4Pro_rev4.bin`, a status from a second unit. |
| Samsung support ANS10001318 | The Buds4 Pro gesture list. Pinch and hold can be set per side to noise controls, voice assistant or an app (Interpreter, Mindfulness, Voice Recorder, Spotify). Volume is a swipe, not a pinch-and-hold action. Each gesture has its own on/off switch, and there is no master touch switch. |

Both captures were checked with `buds4pro.py` in a private scratch folder. Nothing was
installed or run from either project. `tests/fixtures/buds4pro_rev4_link.hex` holds 11
of the raw captured frames with their headers unchanged. The identity (0xcd), version
string (0x68) and long sensor (0xf2) frames are left out, and the fixture has no
address, serial or name.

## Which Bluetooth device it is

`buds_target.py` picks the device from what BlueZ already lists. Checked read-only on a
paired Buds4 Pro and a paired Buds2:

| BlueZ device | Name | Modalias | Class | Services |
|---|---|---|---|---|
| Buds4 Pro, classic (the target) | `<owner>'s Buds4 Pro` | `v0075pA013d0001` | `0x244404` | A2DP sink, Samsung settings channel, LE Audio (`184e`, `1850`) |
| Buds4 Pro, LE only | the same | `v0075pA013d0100` | none | LE Audio, no A2DP sink, no settings channel |
| Buds2 | `<owner>'s Buds2` | `v0075pA013d0001` | `0x240404` | A2DP sink, Samsung settings channel, no LE Audio |

So product `A013` does not tell the models apart, and neither does a public address.

- The name must match in full: `Galaxy Buds4 Pro` with an optional owner or `(A1B2)`, or the
  short form, which always needs an owner. The alias set on this computer is ignored.
- With product `A013`, or with the short name, the device must also list the A2DP sink, the
  settings channel and both LE Audio services. The short name also needs Samsung's vendor
  id. A Buds2 renamed to "Buds4 Pro" is refused.
- Two paired sets are ambiguous, and neither is used.

This comes from one unit of each model. If a firmware or setting removes the LE Audio
services from the classic device, the panel says **Not paired** rather than guess. The
short Hebrew form (`Buds4 Pro של <owner>`) mirrors the long one and has not been seen.

## Framing

`FD | header (LE16) | id | payload | CRC-16/XMODEM (LE16) | DD`. The size is the low 10
bits of the header and counts the id, the payload and the CRC. Bit 13 marks a fragment.
These are dropped, because no status needs them.

**Change from the Buds2:** real Buds4 Pro frames also set header bits 10-11 and 14-15
(a rolling sequence counter). `buds2.Frames` treats those frames as invalid and, on the
raw capture, keeps 5 of 27. `buds4pro.Frames` decides by the EOM byte and the CRC, and
keeps all 27. A stray `FD` that claims a long size is skipped when a complete, valid
frame already follows it. Commands are sent with flags 0 through `buds2.encode`, the
same as omarchy-buds sends on the real device.

## Status request (MANAGER_INFO, the only unprompted frame)

`HANDSHAKE = fd 06 00 88 01 01 22 da 58 dd`: id 0x88 (MANAGER_INFO), payload
`[0x01, 0x01, 0x22]`, header flags 0.

| Evidence | What it shows |
|---|---|
| omarchy-buds captures 1-4 | 30 requests, all exactly `>> id=136 flags=0x0 payload=01 01 22`. Each of the 6 links starts with it, and in every case the next frame is a 0x61. Logs 2-4 are timed and show it 44-79 ms later. The other 24 requests are repeats on live links. In the timed logs none of the 21 repeats was followed by a 0x61 within 1.5 s. 13 of the 24 were answered next by the buds' own 0x88 response (`resp=1`, payload `00`), 12 of those within 40 ms. Log 1 also shows 0x61 frames on a live link with no request before them, so the buds send it on their own after changes. |
| GalaxyBudsClient `ManagerInfoEncoder` | The payload is `[1, ClientDeviceTypes, AndroidSdkVersion]`, defaulting to `Samsung = 1` and SDK 34 (0x22), sent as a request (no type bit), as here. That client sends it in reply to each extended status, not before the first one. |

What it identifies: the payload describes the **sender**, a manager client of type 1 on
Android SDK level 34, which is what both projects send. It does not identify,
authenticate or pair with the buds. It carries no address, name or account, and it
changes no setting. Samsung does not document it.

What is not known: every captured link sends the request first, so the captures cannot
show whether the buds would send that first 0x61 without it. They also do not show a
repeat on a live link bringing a 0x61. The one 0x61 that follows a repeat in untimed
log 1 comes ten frames later, among unprompted ones.

How `bluetooth_link.py` uses it:

- Once per socket that answers the link's own ConnectProfile, only after BlueZ (the bus
  owner of `org.bluez`) hands it over for the uniquely resolved, paired, connected Buds4
  Pro whose audio output is on this computer. BlueZ can reply to ConnectProfile before or
  after it hands over the socket. After a successful reply the dial waits
  `SOCKET_GRACE` (2 s) for the socket and reports `connect:NoSocket` only after that.
  Each dial is granted one socket. Its claim ends when the socket is delivered, on an
  error, at the end of the grace, when the audio output leaves, on disconnect, on a new
  target, or at shutdown. If a session this link hung up is still connected in BlueZ, see
  "When the audio output comes and goes".
- A socket that BlueZ hands over unasked is accepted for reading and never written to.
  So is a second socket from the same dial. Sockets from another sender, device or
  adapter path, and sockets for an unpaired, non-local or already linked target, are
  refused and closed without a byte.
- Explicit Retry on a live socket of our own that has no 0x61 yet sends one more request
  on that socket, with no new dial and no teardown. The captures suggest this may get
  only the 0x88 response. The compact 0x60 readings (battery, placement) stay in either
  case. An unasked socket is closed and replaced by a dial of our own. A socket that
  showed another model's status gets nothing.
- Nothing is sent on menu refresh, audio events, timers or polling. A failed or short
  write is not retried: the socket is closed, automatic dials stop for this Bluetooth
  connection, and only `request:WriteFailed` is logged.
- The cap of 3 dials per Bluetooth connection is reset only by a reading (left, right or
  case). A socket that opens and drops at once still counts.
- The next dial normally waits `RETRY_DELAY` (18 s). The exception is
  `org.bluez.Error.InProgress` from ConnectProfile. On a real Buds4 Pro it was the first
  answer on each new connection, while BlueZ was still connecting, and it left only the
  combined battery on show for 18 s. The first one is retried after `BUSY_DELAY` (2 s). If
  BlueZ is still busy, the normal delay applies. Both count within the cap of 3. The early
  retry is renewed only by a new Bluetooth connection, a new target, a BlueZ restart, a
  reading or the user's Retry. It is cancelled when the output leaves or the Buds
  disconnect. Late replies from the previous connection are ignored, even if the same
  earbuds reconnect immediately. Other errors, and InProgress from registering or resetting the profile, keep
  the normal delay. The early retry is checked against a simulated BlueZ only so far.

## When the audio output comes and goes

Seen on a paired Buds4 Pro with BlueZ 5.72: a change from A2DP to HFP, or a WirePlumber
reload, removes the Buds output for a moment while `Device1.Connected` stays true. The link
used to close its socket then. When the output came back, ConnectProfile answered success,
no NewConnection followed (`connect:NoSocket`), and Retry did the same. A manual
`Device1.DisconnectProfile` of the settings channel fixed it without touching audio.

Why: BlueZ keeps its own copy of the socket it hands over and only watches it for a hang-up
(`src/profile.c`, `ext_io_disconnected`). A plain `close()` ends nothing. The service stays
connected, `btd_service_connect` returns `-EALREADY`, and `connect_profiles` in
`src/device.c` turns that into a success without a socket.

What `bluetooth_link.py` does:

- **Output away, Buds connected:** a channel of our own with a 0x61 and no command in flight
  is kept for up to `HOLD_LIMIT` (20 s). Frames are still read, so the readings are current
  when the output returns. Until then they are not reported, and nothing is written. Any
  other socket is closed at once. A disconnect, unpairing, new target or BlueZ restart ends
  the hold at once.
- **Closing:** `hang_up()` calls `shutdown()` before `close()`. That acts on the shared
  socket, so BlueZ sees the hang-up and ends its session. The next dial waits `SETTLE`
  (0.5 s) for it.
- **Still no socket:** `DisconnectProfile` for the settings channel UUID only, on the target
  only, then one more dial. This needs a solicited session that this link itself hung up on
  the current Bluetooth connection, with no new socket since. It happens once until a
  reading arrives or the user presses Retry, and counts within the cap of 3 dials. After a
  reset that BlueZ accepted, there is none until this link has had another session. A
  failure is logged as `reset:<category>`.
- Without such a session, a success without a socket may mean that another program uses the
  channel, so nothing is reset. One case remains: if another program opens the channel right
  after this link hung up, BlueZ gives no way to tell, and the reset could close it.

Unregistering the profile instead would also drop BlueZ's copy. It was not used because only
`DisconnectProfile` has been seen to work on the real Buds. `shutdown()` and the hold are
checked against a simulated BlueZ and the BlueZ 5.72 source, not yet on the real Buds.

## Readout

| Field | Wire | Evidence |
|---|---|---|
| `revision` | 0x61 byte 0 | 4 in all captures. It is set only by an accepted 0x61, so `ready` waits for it. The buds' 0x88 response is ignored. |
| `left`, `right` | 0x61 bytes 2/3, 0x60 bytes 1/2 | Captures. `None` for a disconnected bud, a 0 while not charging, or a value over 100. |
| `case` | 0x61 byte 7, 0x60 byte 6 | Captures. Measured over the charging contacts, so it is `None` unless a bud is docked (placement in case, or charging). With both buds worn the captures show 0 or a stale 100. A 0x77 dock has no case byte, so the level waits for the next status frame. |
| `charging` | 0x61 byte **43**, 0x60 byte 7, bits L 0x10, R 0x04, case 0x01 | Captures: 0x04 and 0x14 at byte 43 when buds are docked. GalaxyBudsClient's decoder also reads byte 43. omarchy-buds reads byte 42, which is wrong. A bit set on a worn bud is dropped, and so is the case bit when no bud is docked. |
| `wearL`, `wearR` | 0x61 byte 6, 0x60 byte 5, 0x77 byte 1 (L high nibble) | Values 0 disconnected, 1 wearing, 2 idle, 3 case, 4 closed; anything else reads `"unknown"`. A charging bud that still reads idle or disconnected is shown as `"case"`, because the charging bit flips first. |
| `noise` | 0x61 byte 12; 0x77 byte 0 | 0 Off, 1 ANC, 2 Ambient, 3 Adaptive. Adaptive is in the Buds4 Pro spec and on Samsung's page. From 0x77, byte 0 is used only for the one-byte form or when the marker at byte 6 is 1 (pinch and hold, capture 4). Placement markers (2, 8, 0x0e, 0x13) carry a temporary auto-off in byte 0, which is ignored. |
| `eq` | 0x61 byte 9 | 0 Normal, 1-5 presets. The custom curve (7) reads as `None`. |
| `ambient` | 0x61 byte 23 | 0..4, five steps. A sixth step with extra-high ambient reads as `None`. |
| `holdL`, `holdR` | 0x61 byte 11 (L high nibble) | 0x22 (noise both sides) in every capture and in GalaxyBudsClient's test. 1 assistant, 2 noise, 4 Spotify. Any other code reads as `"other"`. |
| `holdGestureReadOnly`, `swipeVolumeReadOnly` | 0x61 byte 10 bit 0 / bit 6, or a 0x90 acknowledgement | GalaxyBudsClient's Buds4 bit order. The captures show 0xff. |
| `touch`, `holdGesture`, `edgeVolume` | n/a | Always `None`. These are the Buds2's writable switches. |

Rules that prevent false readings:

- A 0x61 shorter than 44 bytes is not applied, which covers the Buds2's 37-byte layout.
- A 0x61 whose colour ids (bytes 14-17, LE16) belong to another model (257-356, 14336,
  14337) sets `foreign`. Every later frame on that `Settings` is then ignored, and its
  values reset. Buds4 Pro ids are 359-361, and ids nobody uses are accepted.
- A 0x60 is applied from the first frame, because the target was paired as a Buds4 Pro.
  0x77, acknowledgements and every command wait for an accepted 0x61.
- 0x84 sent by the buds, 0x2d touch events, sensor streams and the other ids are ignored.

## Commands (`COMMANDS = {"noise", "ambient", "eq", "holdL", "holdR"}`)

| Name | Value | Frame | Confirmed by |
|---|---|---|---|
| `noise` | int 0..3 | 0x78 [mode] | Ack 0x42 [0x78, **0**]. The Buds4 Pro sends a result code, not the mode (seen by omarchy-buds), so a 0 confirms the mode just sent. Also a 0x77 gesture frame or a 0x61. |
| `ambient` | int 0..4, only while `noise == 2` | 0x84 [level] | Ack [0x84, level] when it echoes the level sent, or a 0x61. |
| `eq` | int 0..5 | 0x86 [preset] | Ack [0x86, preset] when it echoes the preset sent, or a 0x61. |
| `holdL` / `holdR` | `"noise"`, `"assistant"`, `"spotify"` | 0x92 [left, right], with the other side's raw code echoed unchanged | Ack [0x92, left, right] when it matches what was sent, or a 0x61. |

Every refusal raises `ValueError`. That covers unknown names, wrong types (a bool is
not an int), values out of range, a missing reading, no 0x61 yet, a foreign model,
ambient outside Ambient mode, and `"other"` or `"volume"` for a hold side. An
acknowledgement confirms only the last command `Settings` sent. If it differs from what
was sent, nothing changes and the link times out.

`Settings.sent` holds the command still in flight. It is cleared by its
acknowledgement, by a newer 0x61, by a 0x77 noise reading, or by `Settings.cancel()`.
**The link should call `settings.cancel()` when its acknowledgement timer expires**, so
that a late 0x42 cannot confirm an old request.

## Not supported, on purpose

- **Gesture switches (touch lock, pinch and hold on/off, swipe volume, call gestures).**
  The Buds4 0x90 write is 12 bytes:
  `[0, master, single, double, triple, hold, call double, call hold, swipe, call double, lighting, quick launch]`.
  The lighting byte is reported only in the acknowledgement of a 0x90 write, so the
  first write would have to guess it. A wrong guess could reset the buds' other
  settings. The state is shown read-only instead.
- **Double-tap edge volume (0x95):** GalaxyBudsClient confirmed it unsupported on the
  Buds4 Pro (2026-06-21). `edgeVolume` is always `None`.
- **Volume as a pinch-and-hold action:** it is not on Samsung's Buds4 list.
  Interpreter, Mindfulness and Voice Recorder have no known wire code, so they read as
  `"other"`.
- **Custom EQ, adaptive EQ, extra-high ambient, voice detect, one-bud ANC, siren
  detect, the noise-control cycle and spatial audio:** none of these is confirmed on
  this model's wire.

## For the bridge and the UI

- `NOISE_NAMES = ("Off", "Noise cancelling", "Ambient sound", "Adaptive")`, indexed by
  wire value. The panel shows them in Samsung's order: Off, Ambient, Adaptive, ANC
  (`orderedNoise` in `state.js`).
- `EQ_NAMES` is the six Buds2 names, indexed by wire value 0..5.
- `LEVELS = ("Level 1", …, "Level 5")`: five ambient steps. The panel
  draws as many as the bridge reports.
- `HOLD_OPTIONS = {"noise": "Switch noise controls", "assistant": "Voice assistant", "spotify": "Spotify"}`.
  `holdL`/`holdR` can also read `"other"`: show it, but do not offer it.
- `holdGestureReadOnly` and `swipeVolumeReadOnly` are display only. They are not in
  `COMMANDS` and must not be shown as switches. `holdGesture` and `edgeVolume` are
  always `None`, which hides the Buds2 switch rows.
- On ack timeout, call `settings.cancel()`.
