# SPDX-License-Identifier: GPL-3.0-or-later
"""package.py: a checked archive and a repeatable install into a temporary data folder only."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from zipfile import ZipFile

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("package", HERE / "package.py")
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


@unittest.skipUnless(shutil.which("gnome-extensions"), "needs gnome-extensions to pack")
class Package(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="buds-package-")
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data)})
        self.env.start()
        self.archive = package.pack(self.root / "out")
        self.directory = self.data / "gnome-shell/extensions" / package.UUID

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def install(self):
        with mock.patch("builtins.print"):
            package.install(self.archive)

    def test_archive_holds_only_sources_and_art(self):
        with ZipFile(self.archive) as doc:
            names = {i.filename for i in doc.infolist() if not i.is_dir()}
        self.assertIn("bridge.py", names)
        self.assertIn("buds_history.py", names)
        self.assertIn("phone.py", names)
        # Galaxy Control Center: Shell modules, Buds4 Pro / target backends, phone/SmartThings backends and icons.
        for name in ("LICENSE", "prefs.js", "prefs_pictures.js", "pictures.js",
                     "schemas/org.gnome.shell.extensions.galaxy-buds.gschema.xml",
                     "schemas/gschemas.compiled", "center.js", "find_view.js", "phone_view.js",
                     "smartthings_view.js", "state.js", "widgets.js", "motion.js",
                     "view.js", "connection.js", "buds2.py", "buds4pro.py", "buds_target.py",
                     "buds_features.py", "buds_popup.py", "bluetooth_link.py",
                     "phone_center.py", "device_art.py", "quick_share.py", "share_view.js",
                     "phone_media.py", "phone_service.py", "smartthings.py",
                     "icons/charging-symbolic.svg", "icons/find-symbolic.svg",
                     "icons/galaxy-phone-symbolic.svg", "icons/quick-share-symbolic.svg",
                     "icons/ring-symbolic.svg", "icons/smartthings-symbolic.svg",
                     "icons/pin-symbolic.svg", "icons/pinned-symbolic.svg",
                     "icons/sign-out-symbolic.svg", "icons/battery-alert-symbolic.svg",
                     *(f"icons/signal-{n}-symbolic.svg" for n in range(5))):
            self.assertIn(name, names)
        self.assertFalse([n for n in names if n.startswith("icons/") and not n.endswith(".svg")])
        with ZipFile(self.archive) as doc:
            meta = json.loads(doc.read("metadata.json"))
            schema = doc.read("schemas/org.gnome.shell.extensions.galaxy-buds.gschema.xml").decode()
            license_text = doc.read("LICENSE").decode()
        self.assertEqual((meta["uuid"], meta["name"]), (package.UUID, "Galaxy Control Center"))
        self.assertIn("GNU GENERAL PUBLIC LICENSE", license_text)
        self.assertEqual(schema.count("<default>[]</default>"), 2, "Shortcuts must stay unbound by default")
        self.assertFalse({n for n in names if n.endswith((".json", ".toml", ".conf"))} - {"metadata.json"})
        self.assertFalse([n for n in names if "__pycache__" in n or n.startswith("tests")])
        stamp = self.archive.stat().st_mtime_ns
        package.pack(self.root / "out")
        self.assertEqual(self.archive.stat().st_mtime_ns, stamp, "Unchanged archive is not rewritten")

    def test_install_is_repeatable_and_removes_only_stale_owned_files(self):
        self.install()
        source = package.SOURCE
        self.assertEqual((self.directory / "bridge.py").read_bytes(), (source / "bridge.py").read_bytes())
        launchers = sorted((self.data / "applications").glob("local.seuil.*.desktop"))
        self.assertEqual([p.name for p in launchers],
                         ["local.seuil.BudsHistory.desktop", "local.seuil.GalaxyPhone.desktop"])
        times = {p: p.stat().st_mtime_ns for p in self.directory.rglob("*") if p.is_file()}
        (self.directory / "old_module.py").write_text("left over")
        (self.directory / "icons/old-symbolic.svg").write_text("<svg/>")
        (self.directory / "gone").mkdir()
        (self.directory / "gone/file").write_text("x")
        neighbour = self.data / "gnome-shell/extensions/other@example.com"
        neighbour.mkdir(parents=True)
        (neighbour / "extension.js").write_text("// someone else's")
        mine = self.data / "applications/user.desktop"
        mine.write_text("[Desktop Entry]\n")
        self.install()
        self.assertFalse((self.directory / "old_module.py").exists())
        self.assertFalse((self.directory / "icons/old-symbolic.svg").exists())
        self.assertFalse((self.directory / "gone").exists())
        self.assertTrue((neighbour / "extension.js").exists(), "Other extensions are not ours")
        self.assertTrue(mine.exists(), "Other launchers are not ours")
        for path, stamp in times.items():
            self.assertEqual(path.stat().st_mtime_ns, stamp, f"{path} rewritten without a change")
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_launchers_are_valid_and_point_into_the_extension(self):
        self.install()
        for desktop in (self.data / "applications").glob("local.seuil.*.desktop"):
            text = desktop.read_text()
            self.assertNotIn("Buds2", text, desktop.name)
            self.assertIn(f'Exec=/usr/bin/python3 -B "{self.directory}/', text)
            script = text.split(f'"{self.directory}/', 1)[1].split('"', 1)[0]
            self.assertTrue((self.directory / script).is_file(), script)
            icon = text.split("Icon=", 1)[1].splitlines()[0]
            self.assertTrue(Path(icon).is_file(), icon)
            if shutil.which("desktop-file-validate"):
                subprocess.run(["desktop-file-validate", str(desktop)], check=True)
        history_desktop = (self.data / "applications/local.seuil.BudsHistory.desktop").read_text()
        self.assertIn("Galaxy Buds4 Pro", history_desktop)
        self.assertIn("SM-R640", history_desktop)

    def test_install_leaves_config_state_and_bluetooth_untouched(self):
        config_home = self.root / "config"
        state_home = self.root / "state"
        seuil_cfg = config_home / "seuil/config.toml"
        seuil_cfg.parent.mkdir(parents=True)
        seuil_cfg.write_text('buds_mac = "AA:BB:CC:DD:EE:FF"\nphone_mac = "11:22:33:44:55:66"\n')
        buds_state = state_home / "galaxy-buds-seuil/buds4-pro/history.json"
        buds_state.parent.mkdir(parents=True)
        buds_state.write_text("[]")
        calls = []
        real_run = subprocess.run

        def guarded_run(cmd, *args, **kwargs):
            calls.append(cmd)
            return real_run(cmd, *args, **kwargs)

        with mock.patch.dict(os.environ, {
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(config_home),
            "XDG_STATE_HOME": str(state_home),
        }), mock.patch.object(package.subprocess, "run", side_effect=guarded_run):
            self.install()

        self.assertEqual(calls, [], "Installer must not invoke Bluetooth or service commands")
        self.assertEqual(seuil_cfg.read_text(),
                         'buds_mac = "AA:BB:CC:DD:EE:FF"\nphone_mac = "11:22:33:44:55:66"\n')
        self.assertEqual(buds_state.read_text(), "[]")

    def test_never_writes_through_links_or_into_odd_paths(self):
        source = self.root / "checkout"
        source.mkdir()
        self.directory.parent.mkdir(parents=True)
        self.directory.symlink_to(source, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(list(source.iterdir()), [], "Nothing written through the link")
        self.directory.unlink()
        self.directory.mkdir()
        (self.directory / "icons").symlink_to(source, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(list(source.iterdir()), [])
        for bad in ("relative/path", str(self.root / 'quo"te'), str(self.root / "per%cent")):
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": bad}), self.assertRaises(ValueError):
                self.install()


if __name__ == "__main__":
    unittest.main()
