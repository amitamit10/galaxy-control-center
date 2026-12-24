# SPDX-License-Identifier: GPL-3.0-or-later
"""Galaxy Control Center Shell code: state rules (plain gjs), popup, and static checks."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "galaxy-buds@seuil.local"
JS = sorted(SOURCE.glob("*.js"))


class State(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gjs"), "needs gjs")
    def test_state_rules(self):
        result = subprocess.run(
            ["gjs", "-m", str(HERE / "js/state_test.js")],
            capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"^ok \d+")


class Static(unittest.TestCase):
    def test_metadata(self):
        meta = json.loads((SOURCE / "metadata.json").read_text())
        self.assertEqual(meta["uuid"], "galaxy-buds@seuil.local")
        self.assertEqual(meta["name"], "Galaxy Control Center")
        self.assertEqual(meta["shell-version"], ["46"])
        self.assertEqual(meta["settings-schema"], "org.gnome.shell.extensions.galaxy-buds")
        self.assertEqual(meta["version"], 6)
        # The controller must survive a screen lock (tests/ui/lock.sh covers what is hidden).
        self.assertEqual(meta["session-modes"], ["user", "unlock-dialog"])
        self.assertIn("Galaxy Buds4 Pro", meta["description"])

    def test_local_modules_and_icons_exist(self):
        for path in JS:
            text = path.read_text()
            for module in re.findall(r"from '\./([\w.]+)'", text):
                self.assertTrue((SOURCE / module).is_file(), f"{path.name} imports {module}")
            # Own icons are looked up as icons/<name>-symbolic.svg.
            for name in re.findall(r"(?:icon|_icon|fileIcon)\((?:this\.dir|dir), '([\w-]+)'", text) + \
                    re.findall(r"this\._icon\('([\w-]+)'", text) + \
                    re.findall(r"row\(this\.dir, \w+, '[^']+', '([\w-]+)'", text):
                if not name.endswith("-symbolic"):
                    self.assertTrue((SOURCE / f"icons/{name}-symbolic.svg").is_file(), f"{path.name}: {name}")
        for level in range(5):
            self.assertTrue((SOURCE / f"icons/signal-{level}-symbolic.svg").is_file())
        for name in ("adaptive", "anc", "ambient", "quiet", "buds", "buds-case"):
            self.assertTrue((SOURCE / f"icons/{name}-symbolic.svg").is_file(), name)
        # The user threw the drawn earbuds out: without a picture of their own nothing is drawn.
        self.assertFalse((SOURCE / "icons/pair.svg").exists())

    def test_signal_icon_is_never_named_by_the_phone(self):
        center = (SOURCE / "center.js").read_text()
        uses = re.findall(r"fileIcon\(this\.dir, `signal-\$\{([\w.]+)\}`\)", center)
        self.assertTrue(uses)
        self.assertEqual(set(uses), {"g.signal"}, "only the sanitised 0..4 level picks the icon")
        self.assertNotIn("icon_name = g.", center)

    def test_one_top_bar_button(self):
        extension = (SOURCE / "extension.js").read_text()
        self.assertEqual(extension.count("new PanelMenu.Button("), 1)
        self.assertEqual(extension.count("addToStatusArea("), 1)

    def test_render_never_sends(self):
        # Settings and commands are sent only from click/dismissal handlers, never while drawing state.
        for path in (SOURCE / "center.js", SOURCE / "view.js", SOURCE / "find_view.js",
                     SOURCE / "smartthings_view.js", SOURCE / "phone_view.js", SOURCE / "share_view.js"):
            text = path.read_text()
            for match in re.finditer(r"\n    (render\w*|_render\w*|_rebuild\w*|collapse)\([^)]*\) \{\n(.*?)\n    \}\n",
                                     text, re.S):
                self.assertNotIn("send(", match.group(2), f"{path.name}:{match.group(1)}")
                self.assertNotIn("_external(", match.group(2), f"{path.name}:{match.group(1)}")
                self.assertNotIn(".external(", match.group(2), f"{path.name}:{match.group(1)}")

    def test_launches_close_the_menu_and_use_fixed_commands(self):
        center = (SOURCE / "center.js").read_text()
        phone = (SOURCE / "phone_view.js").read_text()
        for action in ("phoneMessages", "phoneGallery", "phoneFiles", "phoneKeyboard"):
            self.assertIn(f"this.external('{action}')", phone)
        share = (SOURCE / "share_view.js").read_text()
        for action in ("quickShare", "shareInstall", "shareFolder"):
            self.assertIn(f"this.external('{action}')", share)
        # The laptop clipboard is read in one place, after a click on Open link.
        self.assertEqual(sum(p.read_text().count("St.Clipboard.get_default().get_text(") for p in JS), 1)
        # Copied files are read in one place too, after a click; before it only their type is known.
        self.assertEqual(sum(p.read_text().count(".get_content(") for p in JS), 1)
        self.assertEqual(share.count("this._sendCopied()"), 1)
        self.assertEqual(phone.count("this._openLink()"), 1)
        # Ringing always goes through the question on the Find page.
        self.assertNotIn("phoneRing'", phone + center)
        self.assertIn("this.host.menu.close();", center)
        extension = (SOURCE / "extension.js").read_text()
        self.assertIn("'--page', 'setup'", extension)
        self.assertNotRegex(extension, r"spawn_command_line|Util\.spawnCommandLine")

    def test_samsung_find_explicit_ring_and_web_guards(self):
        find_js = (SOURCE / "find_view.js").read_text()
        self.assertIn("Samsung Find → Devices", find_js)
        self.assertIn("Galaxy Wearable → Find My Earbuds", find_js)
        self.assertIn("this.external('findWeb')", find_js)
        self.assertIn("this.send('phoneRing', null)", find_js)
        # Ring requires live && ring, opens confirmation with Cancel focus, clears when stale or collapsed.
        self.assertIn("this.galaxy?.live && this.galaxy?.ring", find_js)
        self.assertIn("this.ringCancel.grab_key_focus()", find_js)
        self.assertIn("if (!canRing)\n            this._confirm(false);", find_js)
        self.assertIn("collapse() {\n        this._confirm(false);", find_js)

    def test_smartthings_explicit_actions_and_safe_confirm(self):
        st_js = (SOURCE / "smartthings_view.js").read_text()
        center_js = (SOURCE / "center.js").read_text()
        # Connect closes menu before browser OAuth; Refresh/Prepare/Confirm/Cancel only on explicit clicks.
        self.assertIn("this.external('smartRefresh')", st_js)
        self.assertIn("this.send('smartRefresh', null)", st_js)
        self.assertIn("this._prepare(dev.key, 'on')", st_js)
        self.assertIn("this.send('smartPrepare', {key, action})", st_js)
        self.assertIn("this.send('smartConfirm', nonce)", st_js)
        self.assertEqual(st_js.count("smartConfirm"), 1, "smartConfirm only sent from explicit confirm handler")
        self.assertIn("this.confirmCancel.grab_key_focus()", st_js)
        self.assertIn("this._spentNonce = nonce", st_js)
        # Dismissal away from SmartThings cancels pending/in-flight prepares; stale
        # nonces across menu close are blocked; browser auth closes menu only on transition.
        self.assertIn("this.smartThings?.hasPending() || this.smartThings?.isAwaitingPrepare()", center_js)
        self.assertIn("this.smartThings?.markDismissed()", center_js)
        self.assertIn("this.send('smartCancel', null)", center_js)
        self.assertIn("!wasBrowserAuth && isBrowserAuth && this.host.menu.isOpen", center_js)
        self.assertIn("Request sent.", st_js)
        # Signed-out explanation mentions both control+read grant and list-only Connect.
        self.assertIn("read and control", st_js)
        self.assertIn("only lists", st_js)

    def test_no_logging_of_state(self):
        for path in JS:
            for line in path.read_text().splitlines():
                if re.search(r"console\.(log|warn|error|debug)|\blog\(|\bprint\(", line):
                    self.assertNotRegex(
                        line, r"state|galaxy|line\b|smartHome|device|scene|pending|nonce|label|key\b",
                        f"{path.name}: {line.strip()}")

    def test_buds_battery_fallback_and_retry_contract(self):
        for name in ("center.js", "view.js", "connection.js"):
            text = (SOURCE / name).read_text()
            self.assertIn("budsBatteryState(", text, name)
            self.assertIn("budsBatteryAccessible(", text, name)
        view = (SOURCE / "view.js").read_text()
        self.assertNotIn("Waiting for earbud settings", view)
        self.assertIn("reveal(this.profile, connected && !ready)", view)

    def test_buds4_pro_upgrade_and_safety_guards(self):
        for path in JS:
            text = path.read_text()
            self.assertNotIn("Buds2", text, path.name)
            self.assertNotIn("edgeVolume", text, path.name)
        view = (SOURCE / "view.js").read_text()
        self.assertIn("Bluetooth settings", view)
        self.assertIn("Pinch and hold", view)
        self.assertIn("Swipe for volume", view)
        self.assertIn("swipeVolumeReadOnly", view)
        self.assertIn("holdGestureReadOnly", view)
        self.assertIn("Settings → Galaxy Buds4 Pro → Earbud controls", view)
        self.assertIn("this.auto.visible = controls.installed", view)
        self.assertEqual(view.count("launch('bluetooth')"), 1, "Bluetooth settings launched only from button click")
        ext = (SOURCE / "extension.js").read_text()
        self.assertIn("gnome-control-center", ext)


class BudsPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gi = types.ModuleType("gi")
        repo = types.ModuleType("gi.repository")
        repo.Gio = mock.MagicMock()
        repo.GLib = types.SimpleNamespace(Variant=lambda sig, val: (sig, val))
        gi.repository = repo
        spec = importlib.util.spec_from_file_location("buds_popup_under_test", SOURCE / "buds_popup.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"gi": gi, "gi.repository": repo}):
            spec.loader.exec_module(module)
        cls.m = module

    def test_readings_fallback_per_ear_and_validation(self):
        self.assertEqual(
            list(self.m.readings({"left": None, "right": None, "case": None, "charging": 0x15, "budsBattery": 86})),
            [("Buds", "86%", "")],
        )
        self.assertEqual(
            list(self.m.readings({"left": None, "right": None, "case": 62, "charging": 1, "budsBattery": 86})),
            [("Buds", "86%", ""), ("Case", "ϟ 62%", "charge")],
        )
        self.assertEqual(
            list(self.m.readings({"budsBattery": 0, "charging": 16})),
            [("Buds", "0%", "low")],
        )
        self.assertEqual(
            list(self.m.readings({"left": 88, "right": 93, "case": 62, "charging": 1, "budsBattery": 86})),
            [("Left", "88%", ""), ("Right", "93%", ""), ("Case", "ϟ 62%", "charge")],
        )
        self.assertEqual(
            list(self.m.readings({"left": 88, "right": None, "case": None, "charging": None})),
            [("Left", "88%", ""), ("Right", "—", "")],
        )
        self.assertEqual(list(self.m.readings({"connected": False, "budsBattery": 86, "left": 88})), [])
        for bad in (-1, 101, True, False, 50.5, "86", None):
            self.assertEqual(list(self.m.readings({"budsBattery": bad, "left": bad, "right": bad, "case": bad})), [], bad)

    def test_banner_uses_fallback_without_ear_or_charging_labels(self):
        bus = mock.MagicMock()
        with mock.patch.object(self.m.Gio, "bus_get_sync", return_value=bus):
            self.m.banner({"left": None, "right": None, "case": None, "charging": 16, "budsBattery": 86})
        args = bus.call_sync.call_args[0][4][1]
        self.assertEqual(args[3], "Galaxy Buds4 Pro connected")
        self.assertEqual(args[4], "Buds 86%")

        bus.reset_mock()
        with mock.patch.object(self.m.Gio, "bus_get_sync", return_value=bus):
            self.m.banner({"left": None, "right": None, "case": 40, "charging": 1, "budsBattery": 86})
        args = bus.call_sync.call_args[0][4][1]
        self.assertEqual(args[4], "Buds 86%  ·  Case ϟ 40%")


if __name__ == "__main__":
    unittest.main()
