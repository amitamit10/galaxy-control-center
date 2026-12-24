# SPDX-License-Identifier: GPL-3.0-or-later
"""SmartThings backend tests: private temporary HOME, fake CLI, no network, no browser."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from gi.repository import GLib

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))

import smartthings as st  # noqa: E402

U = [f"{n:08x}-0000-4000-8000-{n:012x}" for n in range(1, 40)]
SECRET = "LEAKY-SECRET-a1b2c3d4"

# The fake CLI reads its scenario from <install>/fake.json and logs every call to
# <install>/fake-log.jsonl. It plays the real CLI's part: list commands sign in through
# `xdg-open http://localhost:61973/start` when there is no credentials file.
FAKE_CLI = r'''#!/usr/bin/python3 -I
import json, os, subprocess, sys, time
from pathlib import Path
here = Path(__file__).resolve().parents[1]
cfg = json.loads((here / "fake.json").read_text())
args = sys.argv[1:]
umask = os.umask(0o077); os.umask(umask)
record = {"args": args, "argv0": sys.argv[0], "env": dict(os.environ), "umask": umask,
          "cwd": os.getcwd(), "pid": os.getpid(), "pgid": os.getpgid(0),
          "stdin_tty": os.isatty(0)}
log = here / "fake-log.jsonl"
def write_log(extra=None):
    with open(log, "a") as handle:
        handle.write(json.dumps(dict(record, **(extra or {}))) + "\n")
creds = Path(os.environ["XDG_DATA_HOME"]) / "@smartthings/cli/credentials.json"
# A child that stands in for the CLI's OAuth listener, in the same process group.
listener = subprocess.Popen(["/bin/sleep", "600"])
record["listener"] = listener.pid
def login():
    write_log({"login": True})
    subprocess.run(["xdg-open", "http://localhost:%d/start" % cfg.get("port", 61973)])
    until = time.time() + 20
    while time.time() < until:
        if (here / "approved").exists():
            creds.parent.mkdir(parents=True, exist_ok=True)
            creds.write_text(json.dumps({"default:api.smartthings.com": {"refreshToken": "x" * 32}}))
            return True
        if (here / "denied").exists():
            return False
        time.sleep(0.05)
    return False
def need_auth():
    return not creds.exists() or cfg.get("expired")
write_log()
mode = cfg.get(args[0] if args else "", {})
if args in (["devices", "--json"], ["scenes", "--json"]):
    if need_auth():
        if cfg.get("login") == "hang":
            time.sleep(600)
        if not login():
            print("unable to get authentication info " + cfg.get("secret", ""), file=sys.stderr)
            sys.exit(1)
    fail = mode.get("fail")
    if fail:
        count = here / ("fails-" + args[0])
        n = int(count.read_text()) if count.exists() else 0
        count.write_text(str(n + 1))
        if n < mode.get("times", 99):
            print(fail + " " + cfg.get("secret", ""), file=sys.stderr)
            sys.exit(2)
    if "raw" in mode:
        sys.stdout.write(mode["raw"])
    else:
        sys.stdout.write(json.dumps(mode.get("items", [])))
    print("stderr chatter " + cfg.get("secret", ""), file=sys.stderr)
    sys.exit(0)
if args and args[0] in ("devices:commands", "scenes:execute"):
    if need_auth():
        login()
        write_log({"executed": False, "note": "login wanted"})
        sys.exit(1)
    if mode.get("hang"):
        time.sleep(600)
    write_log({"executed": True})
    if mode.get("fail"):
        print(mode["fail"], file=sys.stderr)
        sys.exit(1)
    print("Scene executed successfully" if args[0] == "scenes:execute" else "Command executed successfully")
    sys.exit(0)
sys.exit(64)
'''


def device(uuid, label, caps=("switch",), categories=(), extra_components=()):
    components = [{"id": "main", "capabilities": [{"id": c, "version": 1} for c in caps],
                   "categories": [{"name": c, "categoryType": "manufacturer"} for c in categories]}]
    for comp_id, comp_caps in extra_components:
        components.append({"id": comp_id, "capabilities": [{"id": c, "version": 1} for c in comp_caps],
                           "categories": []})
    return {"deviceId": uuid, "name": "raw-name", "label": label, "components": components}


DEVICES = [
    device(U[0], "Hall light", ("switch", "switchLevel", "refresh", "healthCheck"), ("Light",)),
    device(U[1], "Front door", ("lock", "battery"), ("SmartLock",)),
    device(U[2], "Desk plug", ("switch", "powerMeter"), ("SmartPlug",)),
    device(U[3], "Power strip", ("switch",), (), [("outlet1", ("switch",))]),
    device(U[4], "Oven", ("switch", "ovenOperatingState"), ("Oven",)),
    device(U[5], "Heater plug", ("switch",), ("Heater",)),
    device(U[6], "Evil‮\nname\x07 " + "x" * 200, ("switch",)),
    {"deviceId": "not-a-uuid", "label": "Bad id", "components": []},
    {"deviceId": U[7], "label": "", "name": "Fallback name", "components": []},
]
SCENES = [{"sceneId": U[20], "sceneName": "Good night"},
          {"sceneId": "../../etc", "sceneName": "Bad"},
          {"sceneId": U[21], "sceneName": None}]


def iterate_until(predicate, timeout=10.0):
    context = GLib.MainContext.default()
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        while context.pending():
            context.iteration(False)
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def install_fake(home: Path, cfg: dict, binary_text: str = FAKE_CLI) -> st.Paths:
    paths = st.Paths(home)
    paths.binary.parent.mkdir(parents=True, mode=0o700)
    for directory in (paths.install.parent, paths.install, paths.binary.parent):
        directory.chmod(0o700)
    paths.binary.write_text(binary_text)
    paths.binary.chmod(0o700)
    (paths.install / "fake.json").write_text(json.dumps(cfg))
    paths.manifest.write_text(json.dumps({"version": st.CLI_VERSION,
                                          "sha256": st.sha256_file(paths.binary),
                                          "size": paths.binary.stat().st_size}))
    paths.manifest.chmod(0o600)
    return paths


class Harness:
    def __init__(self, home: Path, approve=True, clock=None):
        self.home = home
        self.paths = st.Paths(home)
        self.updates = 0
        self.opened = []
        self.approve = approve
        kwargs = {"clock": clock} if clock else {}
        self.smart = st.SmartHome(self.update, home=home, open_uri=self.open_uri, **kwargs)

    def update(self):
        self.updates += 1
        state = self.smart.state
        assert set(state) == {"status", "devices", "scenes", "pending", "message", "pinned"}
        assert state["status"] in st.STATUSES

    def open_uri(self, uri, done):
        self.opened.append(uri)
        if self.approve is True:
            (self.paths.install / "approved").touch()
        elif self.approve is False:
            (self.paths.install / "denied").touch()
        done(self.approve != "fail")

    @property
    def state(self):
        return self.smart.state

    def calls(self):
        log = self.paths.install / "fake-log.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def act(self, name, value=None):
        assert self.smart.handle_action(name, value)

    def refresh_ready(self):
        self.act("smartRefresh")
        iterate_until(lambda: self.state["status"] not in ("loading",))
        assert self.state["status"] == "ready", self.state

    def key(self, label):
        for item in self.state["devices"] + self.state["scenes"]:
            if item["label"] == label:
                return item["key"]
        raise KeyError(label)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().split()[2] != "Z"
    except OSError:
        return False


class SmartThingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="smartthings-test-")
        self.home = Path(self.tmp.name)
        self.cfg = {"devices": {"items": DEVICES}, "scenes": {"items": SCENES}, "secret": SECRET}

    def tearDown(self):
        self.tmp.cleanup()

    def setup_cli(self, **changes):
        self.cfg.update(changes)
        return install_fake(self.home, self.cfg)

    def assert_no_leak(self, harness):
        text = json.dumps(harness.state)
        for secret in [SECRET] + U:
            self.assertNotIn(secret, text)

    # Initial state: never signs in, lists or even runs the CLI.

    def test_initial_status_without_running_cli(self):
        h = Harness(self.home)
        self.assertEqual(h.state, {"status": "missing", "devices": [], "scenes": [],
                                   "pending": None, "message": "", "pinned": []})
        paths = self.setup_cli()
        h.smart.recheck()
        self.assertEqual(h.state["status"], "signedOut")
        paths.credentials.parent.mkdir(parents=True)
        paths.credentials.write_text('{"x": 1}')
        h.smart.recheck()
        self.assertEqual(h.state["status"], "idle")
        self.assertEqual(Harness(self.home).state["status"], "idle")
        self.assertEqual(h.calls(), [])
        self.assertFalse(paths.root.exists() and any(paths.run.glob("login-*")))

    def test_refresh_when_missing(self):
        h = Harness(self.home)
        h.act("smartRefresh")
        self.assertEqual(h.state["status"], "missing")
        self.assertEqual(h.state["message"], st.MESSAGES["missing"])

    def test_sign_in_and_list(self):
        paths = self.setup_cli()
        h = Harness(self.home)
        self.assertEqual(h.state["status"], "signedOut")
        h.act("smartRefresh")
        self.assertEqual(h.state["status"], "loading")
        iterate_until(lambda: h.state["status"] != "loading")
        state = h.state
        self.assertEqual(state["status"], "ready", state)
        self.assertEqual(h.opened, ["http://localhost:61973/start"])
        labels = [d["label"] for d in state["devices"]]
        self.assertEqual([x for x in labels if not x.startswith("Evil")],
                         ["Desk plug", "Fallback name", "Front door", "Hall light", "Heater plug",
                          "Oven", "Power strip"])
        switchable = {d["label"]: d["switchable"] for d in state["devices"]}
        self.assertTrue(switchable["Hall light"])
        self.assertTrue(switchable["Desk plug"])
        for label in ("Front door", "Power strip", "Oven", "Heater plug", "Fallback name"):
            self.assertFalse(switchable[label], label)
        evil = [d for d in state["devices"] if d["label"].startswith("Evil")][0]
        self.assertTrue(len(evil["label"]) <= st.MAX_LABEL)
        self.assertFalse(any(ord(c) < 32 or c == "‮" for c in evil["label"]))
        self.assertNotIn("Bad id", labels)
        self.assertEqual(sorted(s["label"] for s in state["scenes"]), ["Good night", "Unnamed scene"])
        keys = [d["key"] for d in state["devices"]] + [s["key"] for s in state["scenes"]]
        self.assertEqual(len(set(keys)), len(keys))
        for item in state["devices"]:
            self.assertEqual(set(item), {"key", "label", "switchable"})
        self.assertTrue(all(st.KEY_RE.fullmatch(k) for k in keys))
        self.assert_no_leak(h)

        # Exact credentials file of CLI v3.0.1, private.
        self.assertEqual(paths.credentials, self.home / ".config/galaxy-control-center/smartthings"
                         "/data/@smartthings/cli/credentials.json")
        self.assertEqual(stat.S_IMODE(paths.credentials.stat().st_mode), 0o600)
        for directory in paths.private_dirs():
            self.assertEqual(stat.S_IMODE(directory.lstat().st_mode), 0o700, directory)
        self.assertIn('level: "off"', paths.logging.read_text())
        self.assertEqual(list(paths.run.glob("login-*")), [])

        calls = h.calls()
        self.assertEqual([c["args"] for c in calls if "login" not in c],
                         [["devices", "--json"], ["scenes", "--json"]])
        for call in calls:
            env = call["env"]
            self.assertEqual(call["umask"], 0o077)
            self.assertEqual(env["HOME"], str(paths.home))
            self.assertEqual(env["XDG_CONFIG_HOME"], str(paths.config))
            self.assertEqual(env["XDG_DATA_HOME"], str(paths.data))
            self.assertEqual(env["XDG_STATE_HOME"], str(paths.state))
            self.assertEqual(env["XDG_CACHE_HOME"], str(paths.cache))
            self.assertEqual(env["TMPDIR"], str(paths.tmp))
            self.assertTrue(env["PATH"].startswith(str(paths.shim_dir) + ":"))
            self.assertEqual(env["NO_COLOR"], "1")
            allowed = {"HOME", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                       "XDG_CACHE_HOME", "TMPDIR", "LANG", "LC_ALL", "TERM", "NO_COLOR",
                       "FORCE_COLOR", "CI", "GCC_SMARTTHINGS_FIFO"}
            self.assertLessEqual(set(env) - {"PWD", "SHLVL", "_"}, allowed)
            self.assertEqual(call["cwd"], str(paths.home))
            self.assertEqual(call["pgid"], call["pid"])
            self.assertFalse(call["stdin_tty"])
            self.assertFalse(alive(call["listener"]))
        # Signed in now: a second refresh lists without the browser.
        h.refresh_ready()
        self.assertEqual(len(h.opened), 1)

    def test_environment_ignores_inherited_overrides(self):
        self.setup_cli()
        saved = dict(os.environ)
        os.environ.update(SMARTTHINGS_TOKEN="tok", SMARTTHINGS_PROFILE="p", NODE_OPTIONS="--x",
                          XDG_CONFIG_HOME="/nope", DISPLAY=":9", WAYLAND_DISPLAY="w",
                          DBUS_SESSION_BUS_ADDRESS="unix:path=/nope", HTTPS_PROXY="http://p",
                          BROWSER="evil")
        try:
            h = Harness(self.home)
            h.refresh_ready()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        for call in h.calls():
            for name in ("SMARTTHINGS_TOKEN", "SMARTTHINGS_PROFILE", "NODE_OPTIONS", "DISPLAY",
                         "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "HTTPS_PROXY", "BROWSER"):
                self.assertNotIn(name, call["env"])
            self.assertNotEqual(call["env"]["XDG_CONFIG_HOME"], "/nope")

    def test_login_denied(self):
        self.setup_cli()
        h = Harness(self.home, approve=False)
        h.act("smartRefresh")
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["loginCanceled"])
        self.assertEqual(h.state["devices"], [])
        self.assert_no_leak(h)

    def test_browser_failure_stops_sign_in(self):
        self.setup_cli()
        h = Harness(self.home, approve="fail")
        h.act("smartRefresh")
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["browserFailed"])
        time.sleep(0.3)
        self.assertTrue(all(not alive(c["listener"]) for c in h.calls()))

    def test_cancel_sign_in_kills_listener(self):
        self.setup_cli()
        h = Harness(self.home, approve=None)  # browser opened, user never finishes
        h.act("smartRefresh")
        iterate_until(lambda: h.opened and h.calls())
        listener = h.calls()[0]["listener"]
        self.assertTrue(alive(listener))
        h.act("smartCancel")
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["canceled"])
        iterate_until(lambda: not alive(listener))
        iterate_until(lambda: not list(h.paths.run.glob("login-*")))

    def test_stop_during_sign_in_kills_cli(self):
        self.setup_cli(login="hang")
        h = Harness(self.home)
        h.act("smartRefresh")
        iterate_until(lambda: h.calls())
        call = h.calls()[0]
        h.smart.stop()
        self.assertFalse(alive(call["pid"]))
        iterate_until(lambda: not alive(call["listener"]), 3)
        self.assertTrue(h.smart.handle_action("smartRefresh"))  # closed: swallowed, no run
        time.sleep(0.2)
        self.assertEqual(len(h.calls()), 1)

    def test_login_timeout(self):
        self.setup_cli(login="hang")
        old = st.LIST_TIMEOUT
        st.LIST_TIMEOUT = 0.5
        try:
            h = Harness(self.home)
            h.act("smartRefresh")
            iterate_until(lambda: h.state["status"] != "loading")
        finally:
            st.LIST_TIMEOUT = old
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["timeout"])
        iterate_until(lambda: not alive(h.calls()[0]["listener"]))

    def test_busy_guard_and_single_run(self):
        self.setup_cli(login="hang")
        h = Harness(self.home)
        h.act("smartRefresh")
        h.act("smartRefresh")
        self.assertEqual(h.state["message"], st.MESSAGES["busy"])
        h.act("smartPrepare", {"key": "A" * 24, "action": "on"})
        self.assertIsNone(h.state["pending"])
        time.sleep(0.4)
        self.assertEqual(len(h.calls()), 1)
        h.smart.stop()

    def _ready(self, **changes):
        self.setup_cli(**changes)
        h = Harness(self.home)
        h.refresh_ready()
        return h

    def test_prepare_confirm_device(self):
        h = self._ready()
        before = len(h.calls())
        h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
        pending = h.state["pending"]
        self.assertEqual(set(pending), {"nonce", "label", "action"})
        self.assertEqual((pending["label"], pending["action"]), ("Hall light", "on"))
        self.assertEqual(len(h.calls()), before)  # preparing sends nothing
        h.act("smartConfirm", pending["nonce"])
        self.assertIsNone(h.state["pending"])
        iterate_until(lambda: h.state["status"] == "ready" and h.state["message"])
        self.assertEqual(h.state["message"], st.MESSAGES["done"])
        executed = [c for c in h.calls() if c.get("executed")]
        self.assertEqual([c["args"] for c in executed], [["devices:commands", U[0], "main:switch:on"]])
        # Single use: the same nonce never acts again.
        h.act("smartConfirm", pending["nonce"])
        time.sleep(0.3)
        self.assertEqual(len([c for c in h.calls() if c.get("executed")]), 1)
        h.act("smartPrepare", {"key": h.key("Desk plug"), "action": "off"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready")
        executed = [c["args"] for c in h.calls() if c.get("executed")]
        self.assertEqual(executed[-1], ["devices:commands", U[2], "main:switch:off"])
        self.assert_no_leak(h)

    def test_scene_run(self):
        h = self._ready()
        h.act("smartPrepare", {"key": h.key("Good night"), "action": "run"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready")
        self.assertEqual([c["args"] for c in h.calls() if c.get("executed")],
                         [["scenes:execute", U[20]]])
        self.assertEqual(h.state["message"], st.MESSAGES["done"])

    def test_invalid_prepare_and_confirm_never_act(self):
        h = self._ready()
        light, lock, scene = h.key("Hall light"), h.key("Front door"), h.key("Good night")
        bad = [None, "x", [], {"key": light}, {"key": light, "action": "on", "x": 1},
               {"key": light, "action": "toggle"}, {"key": light, "action": "run"},
               {"key": scene, "action": "on"}, {"key": lock, "action": "off"},
               {"key": "A" * 24, "action": "on"}, {"key": U[0], "action": "on"},
               {"key": light + ";rm", "action": "on"}, {"key": 5, "action": "on"}]
        for value in bad:
            h.act("smartPrepare", value)
            self.assertIsNone(h.state["pending"], value)
        h.act("smartPrepare", {"key": light, "action": "on"})
        nonce = h.state["pending"]["nonce"]
        h.act("smartConfirm", nonce[:-1] + ("A" if nonce[-1] != "A" else "B"))
        self.assertIsNone(h.state["pending"])  # a wrong nonce spends the confirmation
        h.act("smartConfirm", nonce)
        for value in (None, 1, {"nonce": nonce}):
            h.act("smartConfirm", value)
        h.act("smartPrepare", {"key": light, "action": "on"})
        h.act("smartCancel")
        self.assertEqual(h.state["message"], st.MESSAGES["canceled"])
        h.act("smartConfirm", nonce)
        h.act("smartRefresh", "now")
        time.sleep(0.3)
        self.assertFalse([c for c in h.calls() if c.get("executed")])

    def test_confirmation_expires(self):
        now = [1000.0]
        self.setup_cli()
        h = Harness(self.home, clock=lambda: now[0])
        h.refresh_ready()
        h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
        nonce = h.state["pending"]["nonce"]
        now[0] += st.PENDING_TTL + 0.1
        h.act("smartConfirm", nonce)
        self.assertEqual(h.state["message"], st.MESSAGES["expired"])
        time.sleep(0.3)
        self.assertFalse([c for c in h.calls() if c.get("executed")])

    def test_pending_timer_clears(self):
        old = st.PENDING_TTL
        st.PENDING_TTL = 0.2
        try:
            h = self._ready()
            h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
            iterate_until(lambda: h.state["pending"] is None)
            self.assertEqual(h.state["message"], st.MESSAGES["expired"])
        finally:
            st.PENDING_TTL = old

    def test_keys_change_on_refresh(self):
        h = self._ready()
        old = h.key("Hall light")
        h.refresh_ready()
        self.assertNotEqual(old, h.key("Hall light"))
        h.act("smartPrepare", {"key": old, "action": "on"})
        self.assertEqual(h.state["message"], st.MESSAGES["unknownItem"])

    def test_command_with_expired_sign_in_never_logs_in(self):
        h = self._ready()
        cfg = json.loads((h.paths.install / "fake.json").read_text())
        cfg["expired"] = True
        (h.paths.install / "fake.json").write_text(json.dumps(cfg))
        opened = len(h.opened)
        h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["status"], "error")
        self.assertEqual(h.state["message"], st.MESSAGES["loginExpired"])
        self.assertEqual(h.state["devices"], [])
        self.assertEqual(len(h.opened), opened)
        self.assertFalse([c for c in h.calls() if c.get("executed")])
        self.assertTrue(all(not alive(c["listener"]) for c in h.calls()))

    def test_command_failure_is_not_retried(self):
        h = self._ready(**{"devices:commands": {"fail": "500 Internal " + SECRET}})
        h.act("smartPrepare", {"key": h.key("Hall light"), "action": "off"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready" and h.state["message"])
        self.assertEqual(h.state["message"], st.MESSAGES["failed"])
        time.sleep(1.5)
        self.assertEqual(len([c for c in h.calls() if c.get("executed")]), 1)
        self.assertTrue(h.state["devices"])
        self.assert_no_leak(h)

    def test_command_timeout(self):
        h = self._ready(**{"scenes:execute": {"hang": True}})
        old = st.COMMAND_TIMEOUT
        st.COMMAND_TIMEOUT = 0.5
        try:
            h.act("smartPrepare", {"key": h.key("Good night"), "action": "run"})
            h.act("smartConfirm", h.state["pending"]["nonce"])
            iterate_until(lambda: h.state["status"] != "loading")
        finally:
            st.COMMAND_TIMEOUT = old
        self.assertEqual(h.state["message"], st.MESSAGES["commandUnknown"])
        self.assertTrue(all(not alive(c["pid"]) for c in h.calls()))

    def test_network_retry_once_for_lists(self):
        self.setup_cli(devices={"items": DEVICES, "fail": "getaddrinfo ENOTFOUND", "times": 1})
        h = Harness(self.home)
        h.refresh_ready()
        self.assertEqual([c["args"] for c in h.calls() if "login" not in c].count(["devices", "--json"]), 2)

    def test_network_failure(self):
        self.setup_cli(devices={"items": DEVICES, "fail": "getaddrinfo ENOTFOUND"})
        paths = st.Paths(self.home)
        prepare = paths.credentials.parent
        prepare.mkdir(parents=True)
        paths.credentials.write_text('{"k": 1}')
        h = Harness(self.home)
        h.act("smartRefresh")
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["status"], "error")
        self.assertEqual(h.state["message"], st.MESSAGES["network"])
        self.assertEqual(h.opened, [])
        self.assert_no_leak(h)

    def test_bad_data(self):
        self.setup_cli(devices={"raw": "{not json " + SECRET})
        h = Harness(self.home)
        h.act("smartRefresh")
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["message"], st.MESSAGES["badData"])
        self.assert_no_leak(h)

    def test_large_account(self):
        many = [device(f"{n:08x}-1111-4111-8111-{n:012x}", f"Light {n:05d}") for n in range(2500)]
        self.setup_cli(devices={"items": many})
        h = Harness(self.home)
        started = time.monotonic()
        h.refresh_ready()
        self.assertLess(time.monotonic() - started, 8)
        self.assertEqual(len(h.state["devices"]), st.MAX_DEVICES)
        self.assertIn("first items", h.state["message"])

    def test_tampered_binary_is_not_run(self):
        paths = self.setup_cli()
        text = paths.binary.read_text()
        paths.binary.write_text(text.replace("sys.exit(64)", "sys.exit(65)"))
        h = Harness(self.home)
        h.act("smartRefresh")
        iterate_until(lambda: h.state["status"] != "loading")
        self.assertEqual(h.state["message"], st.MESSAGES["badCli"])
        self.assertEqual(h.calls(), [])

    def test_shim_accepts_only_login_page(self):
        paths = st.Paths(self.home)
        st.prepare_environment(paths)
        fifo = paths.run / "login-test"
        os.mkfifo(fifo, 0o600)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            env = st.cli_environment(paths, fifo)
            for arg in (["http://localhost:61973/start?x=1"], ["https://evil.example/"],
                        ["http://localhost:1/start"], ["file:///etc/passwd"], [],
                        ["http://localhost:61973/start", "x"]):
                code = subprocess.run([str(paths.shim)] + arg, env=env).returncode
                self.assertEqual(code, 3, arg)
            self.assertEqual(os.read(reader, 100), b"")  # nothing was written
            self.assertEqual(subprocess.run([str(paths.shim), "http://localhost:61975/start"],
                                            env=env).returncode, 0)
            self.assertEqual(os.read(reader, 100), b"61975\n")
            env.pop("GCC_SMARTTHINGS_FIFO")
            self.assertEqual(subprocess.run([str(paths.shim), "http://localhost:61975/start"],
                                            env=env).returncode, 3)
        finally:
            os.close(reader)

    def test_unsafe_directory_refused(self):
        paths = self.setup_cli()
        paths.root.parent.mkdir(parents=True)
        other = self.home / "elsewhere"
        other.mkdir()
        paths.root.symlink_to(other)
        h = Harness(self.home)
        h.act("smartRefresh")
        self.assertEqual(h.state["status"], "error")
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(h.calls(), [])

    def test_unrelated_actions_are_not_claimed(self):
        h = Harness(self.home)
        for name in ("refresh", "phoneMessages", "noise", "auto", "smart", "smartrefresh"):
            self.assertFalse(h.smart.handle_action(name, None))

    def test_credentials_links_and_project_parent_rejected(self):
        paths = self.setup_cli()
        st.prepare_environment(paths)
        target = self.home / "outside-creds.json"
        target.write_text('{"secret": 1}')
        target.chmod(0o644)

        # 1. Symlink to existing file
        paths.credentials.symlink_to(target)
        self.assertFalse(st.credentials_present(paths))
        with self.assertRaises(PermissionError):
            st.prepare_environment(paths)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        paths.credentials.unlink()

        # 2. Dangling symlink
        paths.credentials.symlink_to(self.home / "missing-target")
        self.assertFalse(st.credentials_present(paths))
        with self.assertRaises(PermissionError):
            st.prepare_environment(paths)
        paths.credentials.unlink()

        # 3. Hard link (st_nlink > 1)
        os.link(target, paths.credentials)
        self.assertFalse(st.credentials_present(paths))
        with self.assertRaises(PermissionError):
            st.prepare_environment(paths)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        paths.credentials.unlink()

        # 4. Non-regular file (directory / FIFO)
        paths.credentials.mkdir(mode=0o700)
        self.assertFalse(st.credentials_present(paths))
        with self.assertRaises(PermissionError):
            st.prepare_environment(paths)
        paths.credentials.rmdir()

        os.mkfifo(paths.credentials, 0o600)
        with self.assertRaises(PermissionError):
            st.prepare_environment(paths)
        paths.credentials.unlink()

        # 5. Unowned credentials file (simulated via lstat)
        paths.credentials.write_text('{"x": 1}')
        paths.credentials.chmod(0o644)
        real_lstat = os.lstat

        def fake_lstat(p):
            res = real_lstat(p)
            if Path(p) == paths.credentials:
                vals = list(res)
                vals[4] = os.getuid() + 1  # st_uid
                return os.stat_result(vals)
            return res

        orig_lstat = st.os.lstat
        st.os.lstat = fake_lstat
        try:
            self.assertFalse(st.credentials_present(paths))
            with self.assertRaises(PermissionError):
                st.prepare_environment(paths)
            self.assertEqual(stat.S_IMODE(real_lstat(paths.credentials).st_mode), 0o644)
        finally:
            st.os.lstat = orig_lstat

        # 6. Valid single-link owned credentials file with 0644 is tightened to 0600
        st.prepare_environment(paths)
        self.assertEqual(stat.S_IMODE(paths.credentials.lstat().st_mode), 0o600)

    def test_symlinked_project_parent_refused_without_following(self):
        paths = self.setup_cli()
        paths.root.parent.parent.mkdir(parents=True, mode=0o700)
        outside = self.home / "outside-parent"
        outside.mkdir(mode=0o755)
        paths.root.parent.symlink_to(outside)
        h = Harness(self.home)
        h.act("smartRefresh")
        self.assertEqual(h.state["status"], "error")
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(h.calls(), [])

    def test_wrong_directory_permissions_repaired_or_refused(self):
        paths = self.setup_cli()
        st.prepare_environment(paths)
        paths.root.parent.chmod(0o755)
        paths.cli_data.chmod(0o775)
        st.prepare_environment(paths)
        self.assertEqual(stat.S_IMODE(paths.root.parent.lstat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(paths.cli_data.lstat().st_mode), 0o700)

        # Unrepairable: read-only ~/.config when project parent is missing
        paths2 = st.Paths(self.home / "ro")
        install_fake(self.home / "ro", self.cfg)
        cfg_dir = paths2.root.parent.parent
        cfg_dir.mkdir(parents=True, mode=0o700)
        cfg_dir.chmod(0o500)
        try:
            h = Harness(self.home / "ro")
            h.act("smartRefresh")
            self.assertEqual(h.state["status"], "error")
            self.assertEqual(h.calls(), [])
        finally:
            cfg_dir.chmod(0o700)

    def test_post_approval_command_rejects_tampered_credentials_and_dirs(self):
        for kind in ("symlink", "dangling", "hardlink", "dir_link"):
            with self.subTest(kind=kind):
                sub = self.home / f"sub-{kind}"
                sub.mkdir()
                install_fake(sub, self.cfg)
                h = Harness(sub)
                h.refresh_ready()
                before = len(h.calls())
                h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
                nonce = h.state["pending"]["nonce"]
                if kind == "symlink":
                    target = sub / "target.json"
                    target.write_text('{"x": 1}')
                    h.paths.credentials.unlink()
                    h.paths.credentials.symlink_to(target)
                elif kind == "dangling":
                    h.paths.credentials.unlink()
                    h.paths.credentials.symlink_to(sub / "missing")
                elif kind == "hardlink":
                    other = sub / "shared.json"
                    os.link(h.paths.credentials, other)
                elif kind == "dir_link":
                    import shutil
                    shutil.rmtree(h.paths.root)
                    outside = sub / "outside"
                    outside.mkdir()
                    h.paths.root.symlink_to(outside)
                h.act("smartConfirm", nonce)
                self.assertEqual(h.state["status"], "error")
                self.assertEqual(h.state["devices"], [])
                self.assertEqual(len(h.calls()), before)

    def test_hebrew_and_ambiguous_labels_including_truncated(self):
        long_prefix = "Living room ceiling chandelier smart dimmer "  # 42 chars
        hebrew_long = "מנורת תקרה ראשית בסלון הגדול ליד המרפסת " * 2
        devices = [
            device(U[0], "אור סלון\u202e\x07", ("switch",), ("Light",)),
            device(U[1], "שקע מטבח", ("switch", "powerMeter"), ("SmartPlug",)),
            device(U[2], "Desk lamp", ("switch",), ("Light",)),
            device(U[3], "desk lamp", ("switch",), ("Light",)),
            device(U[4], long_prefix + "left switch 1", ("switch",), ("Light",)),
            device(U[5], long_prefix + "left switch 2", ("switch",), ("Light",)),
            device(U[6], hebrew_long + "א", ("switch",), ("Light",)),
            device(U[7], hebrew_long + "ב", ("switch",), ("Light",)),
        ]
        scenes = [
            {"sceneId": U[20], "sceneName": "לילה טוב\u200f"},
            {"sceneId": U[21], "sceneName": "Movie night"},
            {"sceneId": U[22], "sceneName": "movie night"},
            {"sceneId": U[23], "sceneName": long_prefix + "evening mode A"},
            {"sceneId": U[24], "sceneName": long_prefix + "evening mode B"},
        ]
        self.setup_cli(devices={"items": devices}, scenes={"items": scenes})
        h = Harness(self.home)
        h.refresh_ready()
        by_label = [(d["label"], d["switchable"]) for d in h.state["devices"]]
        self.assertIn(("אור סלון", True), by_label)
        self.assertIn(("שקע מטבח", True), by_label)
        for lbl, sw in by_label:
            if lbl not in ("אור סלון", "שקע מטבח"):
                self.assertFalse(sw, lbl)
                self.assertNotIn("\u202e", lbl)

        # Unique Hebrew scene runs after confirmation
        h.act("smartPrepare", {"key": h.key("לילה טוב"), "action": "run"})
        self.assertEqual(h.state["pending"]["label"], "לילה טוב")
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready" and h.state["message"])
        self.assertEqual(h.state["message"], "Request sent.")

        # Ambiguous scenes (exact/case-only and truncated) are blocked before confirm
        before = len([c for c in h.calls() if c.get("executed")])
        for scene in h.state["scenes"]:
            if scene["label"] != "לילה טוב":
                h.act("smartPrepare", {"key": scene["key"], "action": "run"})
                self.assertIsNone(h.state["pending"])
                self.assertEqual(h.state["message"], st.MESSAGES["ambiguous"])
        self.assertEqual(len([c for c in h.calls() if c.get("executed")]), before)

    def test_ambiguous_collision_across_truncation_limit(self):
        # Collision at index >= MAX_DEVICES still disables the surviving device
        many = [device(f"{n:08x}-1111-4111-8111-{n:012x}", f"Lamp {n:05d}") for n in range(300)]
        many.append(device(U[30], "Lamp 00000"))
        self.setup_cli(devices={"items": many})
        h = Harness(self.home)
        h.refresh_ready()
        lamp0 = next(d for d in h.state["devices"] if d["label"] == "Lamp 00000")
        self.assertFalse(lamp0["switchable"])

    def test_command_missing_success_line_and_denied_handling(self):
        # Device command exiting 0 without "Command executed successfully" fails safely
        no_ack_cli = FAKE_CLI.replace(
            'print("Scene executed successfully" if args[0] == "scenes:execute" else "Command executed successfully")',
            'print("unexpected ok")'
        )
        install_fake(self.home, self.cfg, binary_text=no_ack_cli)
        h = Harness(self.home)
        h.refresh_ready()
        h.act("smartPrepare", {"key": h.key("Hall light"), "action": "on"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready" and h.state["message"])
        self.assertEqual(h.state["message"], st.MESSAGES["failed"])

        # Scene execute exiting 0 with error line (no "Scene executed successfully") fails safely
        h.act("smartPrepare", {"key": h.key("Good night"), "action": "run"})
        h.act("smartConfirm", h.state["pending"]["nonce"])
        iterate_until(lambda: h.state["status"] == "ready" and h.state["message"] == st.MESSAGES["failed"])

        # 401 on command drops lists and sets error state with denied message
        h2_home = self.home / "denied"
        h2_home.mkdir()
        install_fake(h2_home, {**self.cfg, "devices:commands": {"fail": "Request failed with status code 401"}})
        h2 = Harness(h2_home)
        h2.refresh_ready()
        h2.act("smartPrepare", {"key": h2.key("Hall light"), "action": "on"})
        h2.act("smartConfirm", h2.state["pending"]["nonce"])
        iterate_until(lambda: h2.state["status"] != "loading")
        self.assertEqual(h2.state["status"], "error")
        self.assertEqual(h2.state["message"], st.MESSAGES["denied"])
        self.assertEqual(h2.state["devices"], [])

    def test_bin_dist_bin_xdg_open_refused(self):
        paths = self.setup_cli()
        self.assertTrue(st.binary_present(paths))
        dist_bin = paths.binary.parent / "dist_bin"
        dist_bin.mkdir(mode=0o700)
        local_xdg = dist_bin / "xdg-open"
        local_xdg.write_text("#!/bin/sh\nexit 99\n")
        local_xdg.chmod(0o700)
        self.assertFalse(st.binary_present(paths))
        h = Harness(self.home)
        h.act("smartRefresh")
        self.assertEqual(h.state["status"], "missing")
        self.assertEqual(h.calls(), [])

    def test_xdg_open_selection_prefers_shim_and_blocks_bundled(self):
        # Simulate Node `open` selection: when bin/dist_bin/xdg-open is absent (enforced
        # by binary_present), `open` falls back to `xdg-open` on PATH -> our private shim.
        paths = self.setup_cli()
        st.prepare_environment(paths)
        fifo = paths.run / "login-open-test"
        os.mkfifo(fifo, 0o600)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            env = st.cli_environment(paths, fifo)
            local_xdg = paths.binary.parent / "dist_bin/xdg-open"
            self.assertFalse(os.access(local_xdg, os.X_OK))
            # Even if PATH had no overrides, paths.shim_dir is first on PATH
            cmd = str(local_xdg) if os.access(local_xdg, os.X_OK) else "xdg-open"
            self.assertEqual(cmd, "xdg-open")
            res = subprocess.run([cmd, "http://localhost:61974/start"], env=env)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(os.read(reader, 64), b"61974\n")
        finally:
            os.close(reader)

    def test_portal_open_uri_and_response_semantics(self):
        script = f'''
import os, sys, time
from pathlib import Path
import dbus, dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib
sys.path.insert(0, {str(ROOT)!r})
import smartthings as st

DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()

class MockPortal(dbus.service.Object):
    def __init__(self, b):
        super().__init__(b, "/org/freedesktop/portal/desktop")
        self.response_code = 0
        self.calls = []
        self._name = dbus.service.BusName("org.freedesktop.portal.Desktop", b, do_not_queue=True)

    @dbus.service.method("org.freedesktop.portal.OpenURI", in_signature="ssa{{sv}}", out_signature="o")
    def OpenURI(self, parent, uri, options):
        self.calls.append((str(parent), str(uri), dict(options)))
        path = dbus.ObjectPath(f"/org/freedesktop/portal/desktop/request/test/r{{len(self.calls)}}")
        code = self.response_code
        GLib.idle_add(lambda: self.emit_response(path, code) or False)
        return path

    def emit_response(self, path, code):
        msg = dbus.lowlevel.SignalMessage(path, "org.freedesktop.portal.Request", "Response")
        msg.append(dbus.UInt32(code), dbus.Dictionary({{}}, signature="sv"))
        bus.send_message(msg)

portal = MockPortal(bus)
ctx = GLib.MainContext.default()

for code in (0, 1, 2):
    portal.response_code = code
    results = []
    st.open_in_session_browser("http://localhost:61973/start", results.append)
    until = time.monotonic() + 5
    while not results and time.monotonic() < until:
        ctx.iteration(False)
        time.sleep(0.01)
    assert results == [code == 0], (code, results)
    assert portal.calls[-1][0] == ""
    assert portal.calls[-1][1] == "http://localhost:61973/start"
    assert "handle_token" in portal.calls[-1][2]

# Portal unavailable -> Gio fallback (fails cleanly when no browser desktop handler exists)
portal.remove_from_connection()
del portal._name
bus.release_name("org.freedesktop.portal.Desktop")
fallback_results = []
st.open_in_session_browser("http://localhost:61973/start", fallback_results.append)
until = time.monotonic() + 5
while not fallback_results and time.monotonic() < until:
    ctx.iteration(False)
    time.sleep(0.01)
assert len(fallback_results) == 1 and isinstance(fallback_results[0], bool)

# Invalid URI rejected without D-Bus
bad = []
st.open_in_session_browser("https://evil.example/start", bad.append)
assert bad == [False]
'''
        with tempfile.TemporaryDirectory(prefix="smartthings-portal-") as tmp:
            proc = subprocess.run(
                ["dbus-run-session", "--config-file", str(TESTS_DIR / "session.conf"), "--",
                 sys.executable, "-B", "-c", script],
                env={"PATH": "/usr/bin:/bin", "HOME": tmp, "XDG_DATA_HOME": tmp + "/data",
                     "XDG_CONFIG_HOME": tmp + "/cfg", "GSETTINGS_BACKEND": "memory",
                     "GIO_USE_VFS": "local"},
                capture_output=True, text=True, check=False, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class HelpersTest(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(st.sanitize_text("a‏b\tc\n\nd", 48, "-"), "a b c d")
        self.assertEqual(st.sanitize_text("   ", 48, "-"), "-")
        self.assertEqual(st.sanitize_text(None, 48, "-"), "-")
        self.assertEqual(len(st.sanitize_text("y" * 500, 48, "-")), 48)

    def test_classify(self):
        self.assertEqual(st.classify_failure(b"Request failed with status code 401"), "denied")
        self.assertEqual(st.classify_failure(b"connect ECONNREFUSED"), "network")
        self.assertEqual(st.classify_failure(b"whatever"), "failed")

    def test_parse_rejects_shapes(self):
        self.assertIsNone(st.parse_devices(b'{"items": []}'))
        self.assertIsNone(st.parse_devices(b'[1, 2]'))
        self.assertEqual(st.parse_devices(b"[]"), [])
        self.assertIsNone(st.parse_scenes(b"\xff"))
        dup = json.dumps([{"deviceId": U[0], "label": "a", "components": []}] * 2).encode()
        self.assertEqual(len(st.parse_devices(dup)), 1)
        upper = json.dumps([{"deviceId": "ABCDEF01-0000-4000-8000-00000000000A", "label": "a"}]).encode()
        self.assertEqual(st.parse_devices(upper), [])

    def test_is_switchable_edge_cases(self):
        # Valid light / switch / outlet
        self.assertTrue(st.is_switchable(device(U[0], "Lamp", ("switch",), ("Light",))))
        self.assertTrue(st.is_switchable(device(U[0], "Wall", ("switch",), ("Switch",))))
        self.assertTrue(st.is_switchable(device(U[0], "Outlet", ("switch",), ("Outlet",))))
        # Unknown capability / execute / momentary rejected
        self.assertFalse(st.is_switchable(device(U[0], "AC", ("switch", "thermostatMode"), ("Light",))))
        self.assertFalse(st.is_switchable(device(U[0], "TV", ("switch", "execute"), ())))
        self.assertFalse(st.is_switchable(device(U[0], "Btn", ("switch", "momentary"), ())))
        # Unknown and formatted unsafe categories rejected
        for cat in ("CoffeeMaker", "Television", "Fireplace", "Other",
                    "Garage Door", "Water-Valve", "smart_lock"):
            self.assertFalse(st.is_switchable(device(U[0], "X", ("switch",), (cat,))), cat)
        # Empty capabilities on main or aux component rejected
        self.assertFalse(st.is_switchable(device(U[0], "EmptyMain", (), ("Light",))))
        self.assertFalse(st.is_switchable(device(U[0], "EmptyAux", ("switch",), ("Light",), [("aux", ())])))
        # Duplicate main or duplicate aux component rejected
        dup_main = {"deviceId": U[0], "label": "Dup", "components": [
            {"id": "main", "capabilities": [{"id": "switch", "version": 1}], "categories": []},
            {"id": "main", "capabilities": [{"id": "refresh", "version": 1}], "categories": []},
        ]}
        self.assertFalse(st.is_switchable(dup_main))
        dup_aux = device(U[0], "DupAux", ("switch",), (), [("aux", ("refresh",)), ("aux", ("battery",))])
        self.assertFalse(st.is_switchable(dup_aux))
        # Malformed categories rejected
        bad_cat = {"deviceId": U[0], "label": "BadCat", "components": [
            {"id": "main", "capabilities": [{"id": "switch", "version": 1}], "categories": "Light"}
        ]}
        self.assertFalse(st.is_switchable(bad_cat))
        bad_cat2 = {"deviceId": U[0], "label": "BadCat2", "components": [
            {"id": "main", "capabilities": [{"id": "switch", "version": 1}], "categories": [{}]}
        ]}
        self.assertFalse(st.is_switchable(bad_cat2))


class PinAndSignOutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="smartthings-pin-")
        self.home = Path(self.tmp.name)
        self.cfg = {"devices": {"items": DEVICES}, "scenes": {"items": SCENES}, "secret": SECRET}

    def tearDown(self):
        self.tmp.cleanup()

    def test_pins_validate_persist_and_fail_closed(self):
        paths = install_fake(self.home, self.cfg)
        h = Harness(self.home)
        # No pins.json created on init.
        self.assertFalse(paths.pins.exists())
        self.assertEqual(h.state["pinned"], [])

        # Reject invalid payloads, empty strings, and UUIDs.
        for bad in (
            None,
            [],
            {"label": "Lamp"},
            {"label": "Lamp", "pinned": 1},
            {"label": 123, "pinned": True},
            {"label": "   \u202e\n", "pinned": True},
            {"label": f"bad {U[0]}", "pinned": True},
        ):
            h.act("smartPin", bad)
            self.assertEqual(h.state["pinned"], [], bad)

        # Sanitize and persist at 0600; dedupe silently.
        h.act("smartPin", {"label": "Hall\nLight\u202e", "pinned": True})
        self.assertEqual(h.state["pinned"], ["Hall Light"])
        h.act("smartPin", {"label": "Hall Light", "pinned": True})
        self.assertEqual(h.state["pinned"], ["Hall Light"])
        self.assertEqual(stat.S_IMODE(os.lstat(paths.pins).st_mode), 0o600)

        # Reloads from disk in a fresh SmartHome instance.
        h2 = Harness(self.home)
        self.assertEqual(h2.state["pinned"], ["Hall Light"])

        # Unpin removes and persists.
        h2.act("smartPin", {"label": "Hall Light", "pinned": False})
        self.assertEqual(h2.state["pinned"], [])
        self.assertEqual(Harness(self.home).state["pinned"], [])

        # Corrupt JSON and symlink fail closed to [].
        paths.pins.write_text("{not json")
        self.assertEqual(Harness(self.home).state["pinned"], [])
        outside = self.home / "outside.json"
        outside.write_text('["Secret"]')
        paths.pins.unlink()
        paths.pins.symlink_to(outside)
        self.assertEqual(Harness(self.home).state["pinned"], [])

    def test_pin_cap_enforced(self):
        install_fake(self.home, self.cfg)
        h = Harness(self.home)
        for i in range(st.MAX_PINS):
            h.act("smartPin", {"label": f"Item {i}", "pinned": True})
        self.assertEqual(len(h.state["pinned"]), st.MAX_PINS)
        h.act("smartPin", {"label": "One Too Many", "pinned": True})
        self.assertEqual(len(h.state["pinned"]), st.MAX_PINS)
        self.assertEqual(h.state["message"], st.MESSAGES["invalid"])

    def test_sign_out_removes_only_credentials_and_keeps_pins(self):
        paths = install_fake(self.home, self.cfg)
        paths.credentials.parent.mkdir(parents=True, mode=0o700)
        paths.credentials.write_text('{"default:api.smartthings.com":{"refreshToken":"x"}}')
        paths.credentials.chmod(0o600)
        h = Harness(self.home)
        h.act("smartPin", {"label": "Hall light", "pinned": True})
        h.refresh_ready()
        self.assertEqual(h.state["status"], "ready")
        self.assertTrue(paths.credentials.exists())

        # Invalid value rejected without removing credentials.
        h.act("smartSignOut", True)
        self.assertTrue(paths.credentials.exists())

        # Valid sign-out removes only credentials.json and keeps pins + binary.
        h.act("smartSignOut", None)
        self.assertFalse(paths.credentials.exists())
        self.assertTrue(paths.binary.exists())
        self.assertTrue(paths.pins.exists())
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["devices"], [])
        self.assertEqual(h.state["scenes"], [])
        self.assertEqual(h.state["pending"], None)
        self.assertEqual(h.state["pinned"], ["Hall light"])
        self.assertEqual(h.state["message"], st.MESSAGES["signedOut"])

        # Repeating when already signed out succeeds cleanly.
        h.act("smartSignOut", None)
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["signedOut"])

    def test_sign_out_refuses_active_command_and_unsafe_credentials(self):
        self.cfg["devices:commands"] = {"hang": True}
        paths = install_fake(self.home, self.cfg)
        paths.credentials.parent.mkdir(parents=True, mode=0o700)
        paths.credentials.write_text('{"default:api.smartthings.com":{"refreshToken":"x"}}')
        paths.credentials.chmod(0o600)
        h = Harness(self.home)
        h.refresh_ready()
        key = h.key("Hall light")
        h.act("smartPrepare", {"key": key, "action": "on"})
        nonce = h.state["pending"]["nonce"]
        h.act("smartConfirm", nonce)
        self.assertEqual(h.state["status"], "loading")
        try:
            h.act("smartSignOut", None)
            self.assertTrue(paths.credentials.exists())
            self.assertEqual(h.state["message"], st.MESSAGES["signOutBusy"])
        finally:
            h.smart.stop()

        # Symlink credentials.json is never followed or unlinked.
        h2 = Harness(self.home)
        target = self.home / "real-target.json"
        target.write_text('{"keep": true}')
        paths.credentials.unlink()
        paths.credentials.symlink_to(target)
        h2.act("smartSignOut", None)
        self.assertTrue(target.exists())
        self.assertTrue(paths.credentials.is_symlink())
        self.assertEqual(h2.state["message"], st.MESSAGES["signOutFailed"])

    def test_sign_out_cancels_active_list_job(self):
        self.cfg["login"] = "hang"
        paths = install_fake(self.home, self.cfg)
        h = Harness(self.home)
        h.act("smartRefresh", None)
        self.assertEqual(h.state["status"], "loading")
        h.act("smartSignOut", None)
        self.assertEqual(h.state["status"], "signedOut")
        self.assertEqual(h.state["message"], st.MESSAGES["signedOut"])
        self.assertFalse(paths.credentials.exists())


if __name__ == "__main__":
    unittest.main()
