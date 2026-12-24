# SPDX-License-Identifier: GPL-3.0-or-later
"""Guard tests for buds_popup.py CLI arguments and missing-monitor handling."""
import importlib.util
import os
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

POPUP_PATH = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local/buds_popup.py"


class BudsPopupGuards(unittest.TestCase):
    def _load(self, display):
        gi = types.ModuleType("gi")
        gi.require_version = lambda *a, **k: None
        repo = types.ModuleType("gi.repository")
        settings = mock.MagicMock()
        settings.get_boolean.return_value = True
        repo.Gio = types.SimpleNamespace(Settings=types.SimpleNamespace(new=lambda *_: settings))
        repo.GLib = mock.MagicMock()
        win = mock.MagicMock()
        win.get_screen.return_value.get_rgba_visual.return_value = None
        win.get_scale_factor.return_value = 1
        repo.Gdk = types.SimpleNamespace(
            Display=types.SimpleNamespace(get_default=lambda: display),
            cairo_surface_create_from_pixbuf=lambda *a: None,
        )
        repo.GdkPixbuf = types.SimpleNamespace(
            Pixbuf=types.SimpleNamespace(new_from_file_at_scale=lambda *a: None)
        )
        gtk = mock.MagicMock()
        gtk.Window.return_value = win
        repo.Gtk = gtk
        gi.repository = repo
        cairo = types.ModuleType("cairo")
        cairo.Region = lambda: None
        spec = importlib.util.spec_from_file_location("buds_popup_guard_test", POPUP_PATH)
        mod = importlib.util.module_from_spec(spec)
        modules = {"gi": gi, "gi.repository": repo, "cairo": cairo}
        return mod, spec, modules, gtk, win

    def test_missing_monitor_destroys_window_and_exits_cleanly(self):
        display = mock.MagicMock()
        display.get_primary_monitor.return_value = None
        display.get_n_monitors.return_value = 0
        display.get_monitor.return_value = None
        mod, spec, modules, gtk, win = self._load(display)
        with mock.patch.dict(sys.modules, modules):
            spec.loader.exec_module(mod)
            with mock.patch.dict(os.environ, {"DISPLAY": ":0"}), \
                 mock.patch.object(mod.signal, "alarm"):
                mod.show({"left": 80, "right": 80})
            win.destroy.assert_called_once()
            gtk.main.assert_not_called()

    def test_main_rejects_bad_cli_args(self):
        display = mock.MagicMock()
        mod, spec, modules, gtk, _win = self._load(display)
        with mock.patch.dict(sys.modules, modules):
            spec.loader.exec_module(mod)
            for bad in ([], ["{not json"], ["[1,2]"], ["{}", "{}"]):
                self.assertEqual(mod.main(bad), 2, bad)
            gtk.main.assert_not_called()

    def test_only_the_users_own_picture_is_shown(self):
        import tempfile

        display = mock.MagicMock()
        mod, spec, modules, _gtk, _win = self._load(display)

        class _FakeError(Exception):
            pass

        with mock.patch.dict(sys.modules, modules):
            spec.loader.exec_module(mod)
            mod.GLib.Error = _FakeError
            with tempfile.TemporaryDirectory(prefix="buds-popup-art-") as tmp:
                mod.GLib.get_user_data_dir = lambda: tmp
                calls = []

                def ok_loader(path, w, h, preserve):
                    calls.append((path, w, h, preserve))
                    return "ok"

                pixbuf = types.SimpleNamespace(Pixbuf=types.SimpleNamespace(new_from_file_at_scale=ok_loader))
                self.assertIsNone(mod._load_art(pixbuf, 1))
                self.assertEqual(calls, [])
                self.assertTrue(mod.ICON.is_file())

                custom = Path(tmp) / "galaxy-buds-seuil" / "art" / "buds.png"
                custom.parent.mkdir(parents=True)
                custom.write_bytes(b"not-checked-here")
                self.assertEqual(mod._load_art(pixbuf, 2), "ok")
                self.assertEqual(calls[-1], (str(custom), 368, 184, True))

                # A picture that cannot be read is left out.
                seen = []

                def corrupt_loader(path, *_args):
                    seen.append(path)
                    raise _FakeError("bad png")

                pixbuf_bad = types.SimpleNamespace(Pixbuf=types.SimpleNamespace(new_from_file_at_scale=corrupt_loader))
                self.assertIsNone(mod._load_art(pixbuf_bad, 1))
                self.assertEqual(seen, [str(custom)])

    def test_popup_style_follows_zorin_and_color_scheme(self):
        display = mock.MagicMock()
        mod, spec, modules, _gtk, _win = self._load(display)
        with mock.patch.dict(sys.modules, modules):
            spec.loader.exec_module(mod)
            cases = (
                (("ZorinBlue-Light", "prefer-dark"), mod.LIGHT_STYLE),
                (("ZorinGreen-Dark", "prefer-light"), mod.STYLE),
                (("", "prefer-light"), mod.LIGHT_STYLE),
                (("", "prefer-dark"), mod.STYLE),
                (("", "default"), mod.STYLE),
                (("", ""), mod.STYLE),
            )
            for values, expected in cases:
                with mock.patch.object(mod, "_safe_setting", side_effect=list(values)):
                    self.assertEqual(mod._popup_style(), expected, values)


if __name__ == "__main__":
    unittest.main()
