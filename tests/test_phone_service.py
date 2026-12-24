# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for phone_service.py using isolated temp dirs and in-memory GSettings."""

from pathlib import Path
import sys
import tempfile
import unittest

from gi.repository import Gio

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))

import phone_service as ps  # noqa: E402


def make_device(
    dev_id: str,
    name: str,
    paired: bool = True,
    connected: bool = True,
    device_type: str = "smartphone",
    actions: dict | None = None,
) -> ps.ZorinDeviceState:
    return ps.ZorinDeviceState(
        object_path=f"{ps.DEVICE_PATH_PREFIX}{ps.sanitize_device_id(dev_id)}",
        device_id=dev_id,
        name=name,
        paired=paired,
        connected=connected,
        device_type=device_type,
        actions=actions or {},
    )


class PhoneServiceUnitTests(unittest.TestCase):
    def test_select_s26_ultra_never_falls_back_to_arbitrary_device(self):
        decoy = make_device("pixel8_id_00000000000000000000000", "Pixel 8", paired=True, connected=True)
        tablet = make_device("tab_s9_id_0000000000000000000000", "Galaxy Tab S9", paired=True, connected=True, device_type="tablet")
        sel = ps.select_s26_ultra([decoy, tablet], service_active=True)
        self.assertIsNone(sel.device)
        self.assertEqual(sel.status, "not_found")

        unpaired_s26 = make_device("s26_id_00000000000000000000000000", "Galaxy S26 Ultra", paired=False, connected=True)
        sel_unpaired = ps.select_s26_ultra([decoy, unpaired_s26], service_active=True)
        self.assertIsNone(sel_unpaired.device)
        self.assertEqual(sel_unpaired.status, "not_paired")

        paired_s26_offline = make_device("s26_id_00000000000000000000000000", "Galaxy S26 Ultra", paired=True, connected=False)
        sel_off = ps.select_s26_ultra([decoy, paired_s26_offline], service_active=True)
        self.assertIs(sel_off.device, paired_s26_offline)
        self.assertEqual(sel_off.status, "offline")

        paired_s26_online = make_device("s26_id_00000000000000000000000000", "My Galaxy S26 Ultra", paired=True, connected=True)
        sel_ok = ps.select_s26_ultra([decoy, paired_s26_online], service_active=True)
        self.assertIs(sel_ok.device, paired_s26_online)
        self.assertEqual(sel_ok.status, "ready")

        sel_srv_off = ps.select_s26_ultra([paired_s26_online], service_active=False)
        self.assertIsNone(sel_srv_off.device)
        self.assertEqual(sel_srv_off.status, "service_offline")

    def test_select_override_still_requires_paired(self):
        unpaired = make_device("dev_override_111111111111111111111", "Personal S26 Ultra", paired=False, connected=True)
        sel = ps.select_s26_ultra([unpaired], service_active=True, target_override="Personal S26 Ultra")
        self.assertIsNone(sel.device)
        self.assertEqual(sel.status, "not_paired")

        paired = make_device("dev_override_111111111111111111111", "Personal S26 Ultra", paired=True, connected=True)
        sel2 = ps.select_s26_ultra([paired], service_active=True, target_override="dev_override_111111111111111111111")
        self.assertIs(sel2.device, paired)
        self.assertEqual(sel2.status, "ready")

    def test_ambiguous_or_wrong_phone_is_not_selected(self):
        both = [make_device("first", "Galaxy S26 Ultra"), make_device("second", "Other S26 Ultra")]
        self.assertIsNone(ps.select_s26_ultra(both).device)
        self.assertIs(ps.select_s26_ultra(both, target_override="second").device, both[1])
        different = make_device("third", "Unrelated Phone")
        self.assertIsNone(ps.select_s26_ultra([different], target_override="third").device)

    def test_battery_and_connectivity_decoding(self):
        dev = make_device(
            "s26_id_00000000000000000000000000",
            "Galaxy S26 Ultra",
            actions={
                "battery": ps.ActionState(True, "(bsii)", (True, "battery-good-symbolic", 78, 2700)),
                "connectivityReport": ps.ActionState(True, "(ssis)", ("5G", "network-cellular-5g-symbolic", 4, "network-cellular-signal-excellent-symbolic")),
            },
        )
        self.assertEqual(dev.battery.level, 78)
        self.assertTrue(dev.battery.charging)
        self.assertIn("78%", dev.battery.summary)
        self.assertEqual(dev.connectivity.network_type, "5G")
        self.assertEqual(dev.connectivity.signal_strength, 4)
        self.assertEqual(dev.connectivity.summary, "5G (4/4)")

    def test_device_settings_isolated_memory_backend(self):
        backend = Gio.memory_settings_backend_new()
        settings = ps.DeviceSettings("s26_test_000000000000000000000000", backend=backend)
        self.assertTrue(settings.available())
        # Defaults remain untouched on read
        self.assertFalse(settings.get_clipboard_send())
        self.assertTrue(settings.get_clipboard_receive())
        tel = settings.get_telephony_state()
        self.assertFalse(tel["ringing_pause"])
        self.assertEqual(tel["ringing_volume"], "lower")

        # User actions mutate only expected keys
        settings.device.set_strv("supported-plugins", ["clipboard", "telephony", "notification", "sftp", "sms", "mousepad"])
        settings.device.set_strv("disabled-plugins", ["telephony"])
        self.assertFalse(settings.is_plugin_enabled("telephony"))

        self.assertTrue(settings.enable_plugin("telephony"))
        self.assertTrue(settings.set_telephony_key("ringing-pause", True))
        self.assertTrue(settings.is_plugin_enabled("telephony"))
        updated_tel = settings.get_telephony_state()
        self.assertTrue(updated_tel["ringing_pause"])
        self.assertEqual(updated_tel["ringing_volume"], "lower")
        self.assertTrue(updated_tel["talking_pause"])
        self.assertEqual(updated_tel["talking_volume"], "mute")

        with self.assertRaises(ValueError):
            settings.set_telephony_key("ringing-volume", "loud")

        settings.set_clipboard_send(True)
        self.assertTrue(settings.get_clipboard_send())
        settings.set_notification_app_enabled("Signal", False)
        self.assertFalse(settings.get_notification_applications()["Signal"]["enabled"])

    def test_device_settings_write_failures_and_change_sync(self):
        null_backend = Gio.null_settings_backend_new()
        ro = ps.DeviceSettings("s26_ro_00000000000000000000000000", backend=null_backend)
        self.assertTrue(ro.available())
        self.assertFalse(ro.set_clipboard_send(True))
        self.assertFalse(ro.set_clipboard_receive(False))
        self.assertFalse(ro.set_telephony_key("ringing-pause", True))
        self.assertFalse(ro.set_telephony_key("ringing-volume", "mute"))
        self.assertFalse(ro.set_sftp_automount(False))
        self.assertFalse(ro.set_notification_send(False))
        self.assertFalse(ro.set_notification_app_enabled("Signal", False))

        mem_backend = Gio.memory_settings_backend_new()
        s1 = ps.DeviceSettings("s26_sync_000000000000000000000000", backend=mem_backend)
        s2 = ps.DeviceSettings("s26_sync_000000000000000000000000", backend=mem_backend)
        changes = []
        s1.connect_changed(lambda: changes.append(True))
        try:
            self.assertTrue(s2.set_clipboard_send(True))
            self.assertGreaterEqual(len(changes), 1)
            self.assertTrue(s1.get_clipboard_send())
        finally:
            s1.disconnect_all()

    def test_gallery_path_resolution_and_safe_symlink(self):
        self.assertEqual(ps.safe_device_symlink_name("A/B"), "A\u2215B")
        self.assertEqual(ps.safe_device_symlink_name("."), "\u00b7")
        self.assertEqual(ps.safe_device_symlink_name(".."), "\u00b7\u00b7")

        with tempfile.TemporaryDirectory(prefix="phone-gallery-") as tmp:
            root = Path(tmp) / "run/gvfs/sftp:host=192.0.2.55,port=1741"
            dcim_cam = root / "DCIM" / "Camera"
            dcim_cam.mkdir(parents=True)
            mount = Gio.File.new_for_path(str(root))
            self.assertEqual(ps.resolve_gallery_gio(mount).get_path(), str(dcim_cam))
            native = root / "storage/emulated/0/DCIM/Camera"
            native.mkdir(parents=True)
            self.assertEqual(ps.resolve_gallery_gio(mount).get_path(), str(native))

            # Missing root returns None rather than pretending it succeeded
            missing = Gio.File.new_for_path(str(Path(tmp) / "nonexistent-mount"))
            self.assertIsNone(ps.resolve_gallery_gio(missing))

            rt = Path(tmp) / "run"
            by_name = rt / "zorin-connect" / "by-name"
            by_name.mkdir(parents=True)
            (by_name / "Galaxy S26 Ultra").symlink_to(root)
            gfile, lpath = ps.find_existing_sftp_mount("Galaxy S26 Ultra", runtime_dir=rt)
            self.assertIsNotNone(gfile)
            self.assertEqual(lpath, root.resolve())
            self.assertIsNotNone(ps.find_existing_sftp_mount("Galaxy S26 Ultra", host="192.0.2.55", runtime_dir=rt)[0])
            self.assertIsNone(ps.find_existing_sftp_mount("Galaxy S26 Ultra", host="192.0.2.99", runtime_dir=rt)[0])

            # IPv6 host matching
            v6_root = rt / "gvfs" / "sftp:host=[fe80::1],port=1742"
            v6_root.mkdir(parents=True)
            (by_name / "Galaxy S26 Ultra V6").symlink_to(v6_root)
            self.assertIsNotNone(ps.find_existing_sftp_mount("Galaxy S26 Ultra V6", host="fe80::1", runtime_dir=rt)[0])

            # Stale/dangling symlink after unmount must be rejected
            stale_target = rt / "gvfs" / "sftp:host=192.0.2.55,port=1745"
            (by_name / "Stale S26 Ultra").symlink_to(stale_target)
            self.assertIsNone(ps.find_existing_sftp_mount("Stale S26 Ultra", host="192.0.2.55", runtime_dir=rt)[0])

            wrong = by_name / "Other S26 Ultra"
            wrong.symlink_to(Path(tmp))
            self.assertIsNone(ps.find_existing_sftp_mount(wrong.name, runtime_dir=rt)[0])

    def test_gallery_controller_disconnect_and_cancel_guards(self):
        from gi.repository import GLib

        class FakeClient:
            def __init__(self, dev, settings):
                self.dev = dev
                self._settings = settings
                self.actions = []

            @property
            def selection(self):
                if self.dev and self.dev.connected:
                    return ps.DeviceSelection(self.dev, "ready", "Connected")
                if self.dev:
                    return ps.DeviceSelection(self.dev, "offline", "Offline")
                return ps.DeviceSelection(None, "not_found", "Not found")

            def get_settings(self, _did=None):
                return self._settings

            def activate_device_action(self, name, param, cb):
                self.actions.append((name, param))
                cb(True, "")

        with tempfile.TemporaryDirectory(prefix="phone-ctrl-") as tmp:
            rt = Path(tmp) / "run"
            gvfs = rt / "gvfs" / "sftp:host=192.0.2.77,port=1741"
            (gvfs / "DCIM/Camera").mkdir(parents=True)
            by_name = rt / "zorin-connect" / "by-name"
            by_name.mkdir(parents=True)
            (by_name / "Galaxy S26 Ultra").symlink_to(gvfs)

            backend = Gio.memory_settings_backend_new()
            settings = ps.DeviceSettings("s26_ctrl_000000000000000000000000", backend=backend)
            settings.device.set_string("last-connection", "bluetooth://00:11:22:33:44:55")

            dev = make_device(
                "s26_ctrl_000000000000000000000000",
                "Galaxy S26 Ultra",
                paired=True,
                connected=True,
                actions={"mount": ps.ActionState(True, "", None), "unmount": ps.ActionState(True, "", None)},
            )
            client = FakeClient(dev, settings)
            opened = []
            gallery = ps.GalleryController(client, runtime_dir=rt, uri_opener=lambda u: opened.append(u))

            # Bluetooth connection must not treat LAN symlink as mounted
            self.assertFalse(gallery.is_mounted())

            # Switch to LAN and test disconnect abort during async lookup
            settings.device.set_string("last-connection", "lan://192.0.2.77:1716")
            self.assertTrue(gallery.is_mounted())

            results = []
            gallery.browse_gallery(lambda ok, msg: results.append((ok, msg)), root_only=False)
            self.assertTrue(gallery.busy)
            dev.connected = False
            self.assertTrue(gallery.abort_if_stale())
            self.assertFalse(gallery.busy)
            self.assertEqual(results, [(False, "The phone disconnected.")])
            self.assertEqual(opened, [])

            # Pump main loop briefly to ensure cancelled worker doesn't fire a second callback
            ctx = GLib.MainContext.default()
            while ctx.pending():
                ctx.iteration(False)
            self.assertEqual(len(results), 1)

            # Unmount reports honest request message
            dev.connected = True
            unmount_res = []
            gallery.unmount(lambda ok, msg: unmount_res.append((ok, msg)))
            self.assertEqual(unmount_res[0][0], True)
            self.assertIn("Requested", unmount_res[0][1])
            gallery.close()

    def test_quick_share_packet_explicit_invocation_only(self):
        called = []
        ok, msg = ps.launch_quick_share(spawner=lambda argv: called.append(argv))
        self.assertTrue(ok)
        self.assertEqual(called, [["/usr/bin/flatpak", "run", "io.github.nozwock.Packet"]])

        def fail(_argv):
            raise FileNotFoundError("no flatpak")

        ok2, msg2 = ps.launch_quick_share(spawner=fail)
        self.assertFalse(ok2)
        self.assertIn("Packet", msg2)

        with tempfile.TemporaryDirectory(prefix="phone-flatpak-") as tmp:
            base = Path(tmp)
            self.assertFalse(ps.is_packet_installed([base]))
            (base / "app" / ps.PACKET_APP_ID).mkdir(parents=True)
            if Path(ps.FLATPAK_BIN).exists():
                self.assertTrue(ps.is_packet_installed([base]))

    def test_permissions_diagnostics_reflect_capabilities_and_offline(self):
        backend = Gio.memory_settings_backend_new()
        settings = ps.DeviceSettings("s26_diag_000000000000000000000000", backend=backend)
        settings.device.set_strv("incoming-capabilities", ["kdeconnect.clipboard", "kdeconnect.mousepad.request"])
        settings.device.set_strv("outgoing-capabilities", ["kdeconnect.telephony", "kdeconnect.notification"])
        settings.device.set_strv("disabled-plugins", ["sftp"])
        settings.device.set_string("last-connection", "bluetooth://00:11:22:33:44:55")

        dev = make_device(
            "s26_diag_000000000000000000000000",
            "Galaxy S26 Ultra",
            paired=True,
            connected=True,
            actions={
                "sms": ps.ActionState(True, "", None),
                "mount": ps.ActionState(False, "", None),
                "keyboard": ps.ActionState(True, "", None),
            },
        )
        checks = {c.key: c for c in ps.diagnose_permissions(ps.DeviceSelection(dev, "ready", "ok"), settings, False)}
        self.assertEqual(checks["clipboard"].status, "ready")
        self.assertEqual(checks["telephony"].status, "ready")
        self.assertEqual(checks["sftp"].status, "warning")
        self.assertIn("disabled", checks["sftp"].summary.lower())
        self.assertEqual(checks["quick_share"].status, "warning")
        self.assertIn("Notification access", checks["notification"].fix_steps)
        self.assertEqual(checks["sms"].status, "ready")
        self.assertIn("All files access", checks["sftp"].fix_steps)

        # Enabled SFTP over Bluetooth warns about Wi-Fi
        settings.device.set_strv("disabled-plugins", [])
        bt_checks = {c.key: c for c in ps.diagnose_permissions(ps.DeviceSelection(dev, "ready", "ok"), settings, True)}
        self.assertIn("Wi-Fi", bt_checks["sftp"].summary)

        # Call audio turned off warns
        for key in ("ringing-pause", "talking-pause", "talking-microphone"):
            settings.set_telephony_key(key, False)
        settings.set_telephony_key("ringing-volume", "nothing")
        settings.set_telephony_key("talking-volume", "nothing")
        muted_off = {c.key: c for c in ps.diagnose_permissions(ps.DeviceSelection(dev, "ready", "ok"), settings, True)}
        self.assertEqual(muted_off["telephony"].status, "warning")

        # Partial startup (actions not yet loaded)
        partial_dev = make_device("s26_diag_000000000000000000000000", "Galaxy S26 Ultra", paired=True, connected=True)
        partial_dev.actions_loaded = False
        partial = {c.key: c for c in ps.diagnose_permissions(ps.DeviceSelection(partial_dev, "ready", "ok"), settings, True)}
        self.assertIn("Checking", partial["sms"].summary)

        offline = ps.DeviceSelection(None, "service_offline", "offline")
        self.assertEqual(ps.diagnose_permissions(offline, None, True)[-1].status, "ready")


if __name__ == "__main__":
    unittest.main()
