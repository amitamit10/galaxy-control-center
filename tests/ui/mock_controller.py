# SPDX-License-Identifier: GPL-3.0-or-later
# UI smoke test stand-in for bridge.py: fixed Galaxy Buds4 Pro sample data,
# no real Bluetooth, phone or settings. Actions are appended to $HOME/events;
# write scene names to $HOME/mock to change state.
import json
import sys
from pathlib import Path
from gi.repository import GLib

HEALTHY = dict(status="ready", battery=82, charging=True, network="LTE", signal=3,
               clipboardSend=True, clipboardReceive=True, clipboardPush=True, share=True,
               packet=True, messages=True, gallery=True, galleryMounted=True, canUnmount=True,
               keyboard=True, galleryBusy=False, ring=True,
               callPause=True, ringVolume="lower",
               talkPause=True, talkVolume="mute", talkMic=True,
               reconnecting=False, batteryTime=2400, batteryFull=True, batteryLow=True, laptopAlerts=False,
               link=True, sent="", media=None)
MUSIC = dict(title="Midnight Train to the North Sea (Extended Mix)", artist="Example Band", playing=True,
             toggle=True, next=True, previous=True)
SHARE = dict(packet=True, phone=True, receive=False, ready=False, name="zorin-laptop",
             screenshot="Screenshot from 2026-12-24 18-30-12.png", download="Quarterly report.pdf", sent="")
SMART_DEVICES = [
    dict(key="smartDevKey000001", label="Hall light", switchable=True),
    dict(key="smartDevKey000002", label="Desk lamp", switchable=True),
    dict(key="smartDevKey000003", label="Front door lock", switchable=False),
    dict(key="smartDevKey000004", label="Ceiling light", switchable=True),
    dict(key="smartDevKey000005", label="Ceiling light", switchable=False),
    dict(key="smartDevKey000006", label="Living Room Floor Lamp Near North Window Corner", switchable=True),
    dict(key="smartDevKey000007", label="Kitchen plug", switchable=True),
]
SMART_SCENES = [
    dict(key="smartScnKey000001", label="Movie time"),
    dict(key="smartScnKey000002", label="Good night"),
]
SMART_SIGNED_OUT = dict(status="signedOut", devices=[], scenes=[], pending=None, message="")

NOISE_OPTIONS = ["Off", "Noise cancelling", "Ambient sound", "Adaptive"]
AMBIENT_OPTIONS = ["Level 1", "Level 2", "Level 3", "Level 4", "Level 5"]
EQ_OPTIONS = ["Normal", "Bass boost", "Soft", "Dynamic", "Clear", "Treble boost"]
HOLD_OPTIONS = [
    ["noise", "Switch noise controls"],
    ["assistant", "Voice assistant"],
    ["spotify", "Spotify"],
]

BUDS4_READY = dict(
    model="Galaxy Buds4 Pro",
    targetStatus="ready",
    auto=False,
    phone="Off",
    installed=True,
    canRetry=False,
    left=88,
    right=93,
    case=62,
    budsBattery=None,
    noise=1,
    noiseOptions=list(NOISE_OPTIONS),
    ambient=2,
    ambientOptions=list(AMBIENT_OPTIONS),
    eq=3,
    eqOptions=list(EQ_OPTIONS),
    touch=None,
    charging=1,
    connected=True,
    paired=True,
    powered=True,
    linked=True,
    speaker=True,
    output="buds",
    ready=True,
    busy="",
    error="",
    wearL="wearing",
    # The case is visible here because one earbud is seated on its contacts.
    wearR="case",
    holdL="noise",
    holdR="spotify",
    holdOptions=[list(pair) for pair in HOLD_OPTIONS],
    holdGesture=None,
    swipeVolume=None,
    holdGestureReadOnly=True,
    swipeVolumeReadOnly=True,
    pauseOnRemove=True,
    lowAlerts=True,
    lowAlertPreset="standard",
    codec="AAC",
    showPopup=True,
)

state = dict(BUDS4_READY, galaxy=dict(HEALTHY), smartHome=dict(SMART_SIGNED_OUT), quickShare=dict(SHARE))
home = Path.home()
PHONE = {"phoneClipboardSend": "clipboardSend", "phoneClipboardReceive": "clipboardReceive",
         "phoneCallPause": "callPause", "phoneRingVolume": "ringVolume",
         "phoneTalkPause": "talkPause", "phoneTalkVolume": "talkVolume", "phoneTalkMic": "talkMic",
         "phoneBatteryFull": "batteryFull", "phoneBatteryLow": "batteryLow", "phoneLaptopAlerts": "laptopAlerts"}
SENDS = {"phoneClipboardPush": "clipboard", "phoneLink": "link"}
smart_authed = False
sends = 0


def record(req):
    with (home / 'events').open('a') as out:
        print(json.dumps(req), file=out)


def change(action, value, menu=True):
    global smart_authed, sends
    g = state.get("galaxy") or {}
    sh = state.get("smartHome") or dict(SMART_SIGNED_OUT)
    if action == "disconnect":
        state.update(targetStatus="ready", paired=True, powered=True, connected=False, ready=False,
                     linked=False, output="speaker", left=None, right=None, case=None,
                     budsBattery=None, charging=0)
    elif action == "connect":
        state.update(targetStatus="ready", paired=True, powered=True, connected=True, ready=True,
                     linked=True, output="buds", left=88, right=93, case=62,
                     budsBattery=None, charging=1)
    elif action == "phoneClipboard":
        g.update(clipboardSend=value, clipboardReceive=value)
    elif action in PHONE:
        g[PHONE[action]] = value
    elif action in ("phoneGallery", "phoneFiles"):
        g["galleryBusy"] = True
    elif action in SENDS:
        sends += 1
        g["sent"] = f"{SENDS[action]}:{sends}"
    elif action == "phoneReconnect":
        g["reconnecting"] = True
    elif action == "phoneMediaToggle" and g.get("media"):
        g["media"] = dict(g["media"], playing=not g["media"]["playing"])
    elif action == "shareReceive":
        state["quickShare"].update(receive=value, ready=value)
    elif action in ("shareLatest", "sharePaths"):
        sends += 1
        what = value.get("what", "copied")
        state["quickShare"]["sent"] = f"{what}:{sends}"
    elif action == "phoneUnmount":
        g["galleryMounted"] = False
    elif action == "smartPin" and isinstance(value, dict):
        label = value.get("label")
        pins = list(sh.get("pinned") or [])
        if isinstance(label, str) and label:
            if value.get("pinned"):
                if label not in pins:
                    pins.append(label)
            else:
                pins = [p for p in pins if p != label]
            sh["pinned"] = pins
            state["smartHome"] = sh
    elif action == "smartSignOut":
        smart_authed = False
        sh.update(status="signedOut", devices=[], scenes=[], pending=None,
                  message="Signed out of SmartThings.")
        state["smartHome"] = sh
    elif action == "smartRefresh":
        if smart_authed:
            sh.update(status="ready", devices=[dict(d) for d in SMART_DEVICES],
                      scenes=[dict(s) for s in SMART_SCENES], pending=None, message="")
        else:
            sh.update(status="loading", devices=[], scenes=[], pending=None,
                      message="Sign in to SmartThings in your browser…")
        state["smartHome"] = sh
    elif action == "smartPrepare" and isinstance(value, dict):
        key = value.get("key")
        act = value.get("action")
        item = next((d for d in sh.get("devices", []) if d["key"] == key), None)
        if item is None:
            item = next((s for s in sh.get("scenes", []) if s["key"] == key), None)
        if item is not None and act in ("on", "off", "run"):
            sh["pending"] = dict(nonce=f"mocknonce1234567890_{key[-6:]}", label=item["label"], action=act)
            sh["message"] = ""
            state["smartHome"] = sh
    elif action == "smartConfirm":
        pending = sh.get("pending")
        if pending and value == pending.get("nonce"):
            sh["pending"] = None
            sh["message"] = "Request sent."
            state["smartHome"] = sh
    elif action == "smartCancel":
        sh["pending"] = None
        sh["message"] = "Canceled."
        if sh.get("status") == "loading":
            sh["status"] = "idle" if smart_authed else "signedOut"
        state["smartHome"] = sh
    elif action in state:
        state[action] = value
    if menu:
        record([action, value])


def set_smart(status, **kw):
    global smart_authed
    smart_authed = kw.pop("authed", status == "ready")
    base = dict(status=status, devices=[], scenes=[], pending=None, message="")
    base.update(kw)
    state["smartHome"] = base


SCENES = {
    "healthy": lambda: state.update(galaxy=dict(HEALTHY), quickShare=dict(SHARE), error=""),
    "share_no_packet": lambda: state["quickShare"].update(packet=False),
    "share_nothing": lambda: state["quickShare"].update(packet=False, phone=False),
    "share_no_phone": lambda: state["quickShare"].update(phone=False),
    "share_empty": lambda: state["quickShare"].update(screenshot="", download=""),
    # Battery only: Zorin reports battery but no network or signal.
    "battery": lambda: state.update(galaxy=dict(HEALTHY, battery=47, charging=False, batteryTime=20400, network="",
                                                 signal=None)),
    "low": lambda: state.update(galaxy=dict(HEALTHY, battery=9, charging=False, batteryTime=None,
                                             network="5G", signal=1)),
    "music": lambda: state.update(galaxy=dict(HEALTHY, media=dict(MUSIC), galleryMounted=False)),
    "searching": lambda: state.update(galaxy=dict(HEALTHY, status="offline", ring=False, reconnecting=True)),
    # Offline keeps old numbers in the payload on purpose: the UI must not show them.
    "offline": lambda: state.update(galaxy=dict(HEALTHY, status="offline", ring=False)),
    "unpaired": lambda: state.update(galaxy=dict(HEALTHY, status="unpaired", ring=False, clipboardSend=None,
                                                  clipboardReceive=None, callPause=None, ringVolume=None,
                                                  talkPause=None, talkVolume=None, talkMic=None,
                                                  batteryFull=None, batteryLow=None, laptopAlerts=None)),
    # Legacy helper payload: omits all new group-1 fields to verify no empty cards/sections show.
    "legacy_phone": lambda: state.update(galaxy=dict(
        status="ready", battery=82, charging=True, network="LTE", signal=3,
        clipboardSend=True, clipboardReceive=True, packet=True, messages=True,
        gallery=True, keyboard=True, galleryBusy=False, ring=True,
        callPause=True, ringVolume="lower")),
    "nogalaxy": lambda: state.pop("galaxy", None),
    "hostile": lambda: state.update(galaxy=dict(HEALTHY, network="<b>x</b>/../../icon", signal=7,
                                                 battery=140)),
    "clipoff": lambda: state["galaxy"].update(clipboardSend=False, clipboardReceive=False),
    "sendonly": lambda: state["galaxy"].update(clipboardSend=True, clipboardReceive=False),
    "error": lambda: state.update(error="Could not open Messages. Unlock your phone and try again."),
    "finderror": lambda: state.update(error="Couldn’t open Samsung Find in your browser."),
    "noerror": lambda: state.update(error=""),
    "budsoff": lambda: change("disconnect", None, menu=False),
    "budson": lambda: change("connect", None, menu=False),
    "buds_ready": lambda: state.update(BUDS4_READY),
    "buds_unpaired": lambda: state.update(
        targetStatus="unpaired", powered=True, paired=False, connected=False, ready=False,
        linked=False, output="speaker", left=None, right=None, case=None, budsBattery=None,
        charging=0, error="",
    ),
    "buds_adaptive": lambda: state.update(BUDS4_READY, noise=3),
    "buds_ambient": lambda: state.update(BUDS4_READY, noise=2, ambient=3),
    "buds_hold_off": lambda: state.update(holdGestureReadOnly=False, swipeVolumeReadOnly=True),
    "buds_single": lambda: state.update(
        targetStatus="ready", powered=True, paired=True, connected=True, ready=False,
        linked=True, output="buds", left=None, right=None, case=None, budsBattery=84, charging=0,
    ),
    # Both earbuds charging in the open case, at the widest percentages.
    "buds_charging": lambda: state.update(BUDS4_READY, left=100, right=100, case=100, charging=21,
                                          wearL="case", wearR="case"),
    "smart_old_error": lambda: set_smart("error", authed=True, message="Old SmartThings problem."),
    "exit": lambda: sys.exit(1),
    "buds_no_auto": lambda: state.update(installed=False, auto=False, canRetry=False),
    "all": lambda: state.update(ambient=2, noise=2, phone="Waiting for phone", canRetry=True, auto=False),
    "smart_missing": lambda: set_smart("missing", authed=False,
                                       message="Install the SmartThings CLI to use home controls."),
    "smart_signed_out": lambda: set_smart("signedOut", authed=False),
    "smart_error": lambda: set_smart("error", authed=True,
                                     message="Couldn’t reach SmartThings. Check the connection and refresh."),
    "smart_ready": lambda: set_smart("ready", authed=True, devices=[dict(d) for d in SMART_DEVICES],
                                     scenes=[dict(s) for s in SMART_SCENES]),
}

if __name__ == '__main__':
    def report(line):
        print(json.dumps(line), flush=True)

    def read_cmd(*_):
        line = sys.stdin.readline()
        if not line:
            loop.quit()
            return False
        req = json.loads(line)
        change(req['action'], req.get('value'))
        report(state)
        return True

    def check():
        command = home / 'mock'
        if command.exists():
            for key in command.read_text().split():
                if key == 'popup':
                    report(dict(state, event="connected"))
                else:
                    SCENES[key]()
            command.unlink()
            report(state)
        return True
    with (home / 'starts').open('a') as out:
        print("start", file=out)
    report(state)
    if (home / 'crash').exists():
        sys.exit(1)
    loop = GLib.MainLoop()
    GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, 0, GLib.IO_IN | GLib.IO_HUP, read_cmd)
    GLib.timeout_add(100, check)
    loop.run()
