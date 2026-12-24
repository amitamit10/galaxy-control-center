# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive the Control Center in a nested GNOME Shell with a mock controller.

Opt-in, because it starts private Xvfb + GNOME Shell sessions. The scenario has three
independent parts that run side by side (about a minute and a half per theme):

    GALAXY_UI_SMOKE=1 [XDOTOOL=/path/xdotool XDOTOOL_LIBS=dir] [GALAXY_UI_OUT=dir] \\
        /usr/bin/python3 -B -m unittest tests.test_ui_smoke

Screenshots are kept in GALAXY_UI_OUT (default: a new temporary folder, printed).
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOOLS = ("xvfb-run", "dbus-run-session", "gnome-shell", "import", "convert")

# What each scripted step must send, in order. Refreshes on open are ignored.
EXPECTED = {
    "overview": [],
    "clipboard-off": [["phoneClipboard", False]],
    "clipboard-on-after-confirm": [["phoneClipboard", True]],
    "phone-page": [["phoneClipboardPush", None], ["phoneClipboardSend", False], ["phoneRingVolume", "mute"]],
    "quick-share": [["shareLook", None],
                    ["shareLatest", {"what": "screenshot", "to": "phone",
                                     "name": "Screenshot from 2026-12-24 18-30-12.png"}],
                    ["shareReceive", True], ["shareChoose", {"to": "nearby"}],
                    ["shareLook", None], ["shareLook", None], ["shareLook", None]],
    "messages-closes-menu": [["phoneMessages", None]],
    "async-error-notification": [],
    "noise-from-overview": [["noise", 2], ["noise", 3]],
    "buds-pages": [["noise", 2], ["holdR", "assistant"]],
    "buds-unpaired": [],
    "buds-popup-connected": [],
    "keyboard": [],
    "states": [],
    "tall-buds": [],
    "buds-charging": [],
    "find-page": [["phoneRing", None], ["findWeb", None]],
    "smartthings-states": [["smartRefresh", None], ["smartCancel", None]],
    "smartthings-actions": [
        ["smartPrepare", {"key": "smartDevKey000001", "action": "on"}],
        ["smartCancel", None],
        ["smartPrepare", {"key": "smartScnKey000001", "action": "run"}],
        ["smartConfirm", "mocknonce1234567890_000001"],
        ["smartPrepare", {"key": "smartDevKey000001", "action": "off"}],
        ["smartCancel", None],
        ["smartRefresh", None],
    ],
    "done": [],
}
PARTS = ("1", "2", "3")
# Actions from the lock screen scenario. Nothing sent while locked may show up here.
EXPECTED_LOCK = {
    "lock": [],
    "unlocked": [["phoneClipboard", False]],
    "quiet": [],
    "old-error": [["shareLook", None], ["quickShare", None]],
    "crash": [],
    "done": [],
}


def steps(log):
    out, current = {}, None
    for line in log.splitlines():
        if line.startswith("--- "):
            current = line[4:]
            out[current] = []
        elif current and line.strip():
            action = json.loads(line)
            if action[0] != "refresh":
                out[current].append(action)
    return out


def sample_pictures(folder):
    """One plain colour for each picture a user can add."""
    for name, color in (("buds", "#cc3300"), ("phone", "#0033cc"), ("phone-offline", "#009933"),
                        ("phone-searching", "#993300")):
        subprocess.run(["convert", "-size", "600x300", f"xc:{color}", f"PNG32:{folder}/{name}.png"], check=True)


@unittest.skipUnless(os.environ.get("GALAXY_UI_SMOKE") == "1", "set GALAXY_UI_SMOKE=1 to run")
@unittest.skipUnless(all(shutil.which(t) for t in TOOLS), "needs Xvfb, D-Bus, GNOME Shell, ImageMagick")
class UiSmoke(unittest.TestCase):
    def session(self, out, variant, **env):
        """One nested session. Returns the actions the menu sent, by step."""
        result = subprocess.run([str(HERE / "ui/run.sh"), str(out), variant],
                                env={**os.environ, **env}, timeout=600, check=False)
        if result.returncode == 77:
            self.skipTest("xdotool not available")
        self.assertEqual(result.returncode, 0, (out / "session.log").read_text()[-3000:])
        shell = (out / "shell.log").read_text()
        errors = [l for l in shell.splitlines() if "JS ERROR" in l or "galaxy-buds@seuil.local" in l and
                  "Error" in l]
        self.assertEqual(errors, [])
        return steps((out / "events.log").read_text())

    def test_own_pictures(self):
        out = Path(os.environ.get("GALAXY_UI_OUT") or tempfile.mkdtemp(prefix="galaxy-ui-")) / "art"
        art = os.environ.get("GALAXY_UI_ART")
        with tempfile.TemporaryDirectory() as tmp:
            sample_pictures(tmp)
            # The opening: green cells, except a blue frame 13.
            subprocess.run(["convert", "-size", "2208x736", "xc:#00cc33", "-fill", "#3300cc", "-draw",
                            "rectangle 368,368 735,551", f"PNG32:{tmp}/buds-open.png"], check=True)
            self.session(out, "dark", SCENARIO="art.sh", ART=art or tmp)
        seen = dict(line.split(" ", 1) for line in (out / "art.txt").read_text().splitlines())
        print(f"\npicture results: {seen}")
        if not art:
            self.assertEqual(seen, {
                "phone": "0033CC", "buds": "CC3300", "offline": "009933", "searching": "993300",
                "search-moves": "true", "search-stops": "false", "opening": "true", "popup": "CC3300", "after": "false",
                "frame13": "3300CC", "reduced": "false", "still": "CC3300", "replaced": "7700AA",
                "kept-state": "true", "not-mixed": "true", "own-again": "0033CC"})

    def test_motion_comes_to_rest(self):
        out = Path(os.environ.get("GALAXY_UI_OUT") or tempfile.mkdtemp(prefix="galaxy-ui-")) / "motion"
        with tempfile.TemporaryDirectory() as art:
            sample_pictures(art)
            events = self.session(out, "dark", SCENARIO="motion.sh", ART=art)
        seen = dict(line.split(" ", 1) for line in (out / "motion.txt").read_text().splitlines())
        print(f"\nmotion results: {seen}")
        for name in ("moving-on-open", "hovering", "clicked-away", "mode",
                     "closed-flushed", "hidden-buds-flushed", "hidden-phone-flushed", "dancing", "still-dancing",
                     "sent", "sent-over", "ring-asks", "alert-level",
                     "nothing-copied", "copied-files", "copied-asked",
                     "copied-honest", "copied-sent"):
            self.assertEqual(seen.pop(name), "true", name)
        for name in ("still-when-closed", "no-hover", "no-panel-fade"):
            self.assertEqual(seen.pop(name), "false", name)
        self.assertEqual(len(seen), 21)
        self.assertEqual({k: v for k, v in seen.items() if v != '"none"'}, {})
        self.assertEqual(events, {"motion": [["shareLook", None]], "mode": [["noise", 2]],
                                  "alerts": [["lowAlertPreset", "early"]], "level": [], "ring": [["phoneRing", None]],
                                  "phone": [["phoneMediaToggle", None], ["phoneLink", "https://example.com/a?b=c"]],
                                  "share": [["shareLook", None], ["shareLook", None],
                                            ["sharePaths", {"uris": ["file:///tmp/a%20b.txt", "file:///tmp/c.png"],
                                                            "to": "phone"}]],
                                  "dirty": [], "off": [["noise", 0]], "done": []})

    def test_lock_screen_and_restarts(self):
        out = Path(os.environ.get("GALAXY_UI_OUT") or tempfile.mkdtemp(prefix="galaxy-ui-")) / "lock"
        events = self.session(out, "dark", SCENARIO="lock.sh")
        seen = dict(line.split(" ", 1) for line in (out / "lock.txt").read_text().splitlines())
        print(f"\nlock results: {seen}")
        self.assertEqual(seen["open-before"], "true")
        self.assertEqual(seen["mode-locked"], '"unlock-dialog"')
        # The controller keeps running, so pause on removal and battery alerts keep working...
        self.assertEqual((seen["starts-before"], seen["starts-locked"], seen["starts-unlocked"]),
                         ("1", "1", "1"))
        # ...while nothing of the panel can be seen or used from the lock screen.
        self.assertEqual((seen["button-locked"], seen["open-locked"], seen["card-locked"]),
                         ("false", "false", "false"))
        self.assertEqual((seen["button-unlocked"], seen["open-after"]), ("true", "true"))
        self.assertEqual(events, EXPECTED_LOCK)
        self.assertEqual((seen["quiet-off"], seen["quiet-on"]), ('"false,false"', '"true,true"'))
        self.assertEqual(seen["old-error-notified"], "false")
        self.assertIn(int(seen["restarts-in-13s"]), (2, 3))

    def run_variant(self, variant):
        root = Path(os.environ.get("GALAXY_UI_OUT") or tempfile.mkdtemp(prefix="galaxy-ui-")) / variant
        with ThreadPoolExecutor(len(PARTS)) as pool:
            done = list(pool.map(lambda part: self.session(root / part, variant, PART=part), PARTS))
        print(f"\n{variant} screenshots: {root}")
        events = {}
        for part_events in done:
            events.update(part_events)
        self.assertEqual(events, EXPECTED)
        shots = {path.stem: path for path in root.glob("*/*.png")}
        for name in ("overview", "clipboard-confirm", "phone", "phone-sent", "phone-link-tip",
                     "phone-ring-confirm", "phone-settings", "share", "share-sent", "share-receiving", "share-nearby",
                     "share_no_packet", "share_nothing", "phone-ring-open", "phone-music", "phone-searching", "buds", "buds-settings",
                     "buds-settings-hold-picked", "buds-settings-hold-off",
                     "buds-unpaired", "overview-buds-unpaired", "popup-connected",
                     "overview-adaptive", "overview-battery", "overview-offline", "phone-offline",
                     "error-notification", "buds-tall-focus-scrolled", "bar-healthy", "bar-offline",
                     "find-ready", "find-ring-confirm", "find-offline",
                     "smart-missing", "smart-signed-out", "smart-loading-browser", "smart-error",
                     "smart-ready", "smart-page2", "smart-pending", "smart-done", "smart-refreshed",
                     "overview-charging", "buds-charging", "popup-charging"):
            self.assertIn(name, shots)
            self.assertGreater(shots[name].stat().st_size, 1000, name)

    def test_dark(self):
        self.run_variant("dark")

    def test_light(self):
        self.run_variant("light")


if __name__ == "__main__":
    unittest.main()
