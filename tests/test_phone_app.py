# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end GTK4/libadwaita + private D-Bus + Xvfb integration test for phone.py."""

import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))

import phone  # noqa: E402
import phone_service as ps  # noqa: E402

ZORIN_XML = """
<node>
  <interface name="org.freedesktop.DBus.ObjectManager">
    <method name="GetManagedObjects">
      <arg type="a{oa{sa{sv}}}" name="objects" direction="out"/>
    </method>
    <signal name="InterfacesAdded">
      <arg type="o" name="object_path"/>
      <arg type="a{sa{sv}}" name="interfaces"/>
    </signal>
    <signal name="InterfacesRemoved">
      <arg type="o" name="object_path"/>
      <arg type="as" name="interfaces"/>
    </signal>
  </interface>
  <interface name="org.freedesktop.Application">
    <method name="Activate">
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <method name="ActivateAction">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="av" name="parameter" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
  </interface>
  <interface name="org.gtk.Actions">
    <method name="DescribeAll">
      <arg type="a{s(bgav)}" name="descriptions" direction="out"/>
    </method>
    <method name="Activate">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="av" name="parameter" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <signal name="Changed">
      <arg type="as" name="removed"/>
      <arg type="a{sb}" name="enabled_changes"/>
      <arg type="a{sv}" name="state_changes"/>
      <arg type="a{s(bgav)}" name="added"/>
    </signal>
  </interface>
</node>
"""


class MockZorinConnectServer:
    """Minimal mock of Zorin Connect 74 ObjectManager + Device GActions on a private bus."""

    def __init__(self, bus: Gio.DBusConnection, runtime_dir: Path) -> None:
        self.bus = bus
        self.runtime_dir = runtime_dir
        self.node = Gio.DBusNodeInfo.new_for_xml(ZORIN_XML)
        self.reg_ids: list[int] = []
        self.owner_id = 0
        self.activated_actions: list[tuple[str, str, list]] = []
        self.app_actions: list[str] = []

        self.pixel_id = "pixel8_decoy_00000000000000000000"
        self.s26_id = "s26ultra_real_000000000000000000"
        self.pixel_path = f"{ps.DEVICE_PATH_PREFIX}{self.pixel_id}"
        self.s26_path = f"{ps.DEVICE_PATH_PREFIX}{self.s26_id}"

        self.devices = {
            self.pixel_path: {
                "Id": self.pixel_id,
                "Name": "Pixel 8",
                "Paired": True,
                "Connected": True,
                "Type": "smartphone",
                "IconName": "smartphone-symbolic",
                "EncryptionInfo": "Key: AAAA1111",
            },
            self.s26_path: {
                "Id": self.s26_id,
                "Name": "Galaxy S26 Ultra",
                "Paired": False,
                "Connected": True,
                "Type": "smartphone",
                "IconName": "smartphone-symbolic",
                "EncryptionInfo": "Verification key: 1234ABCD",
            },
        }
        self.s26_actions = {
            "battery": (True, "(bsii)", [GLib.Variant("(bsii)", (True, "battery-good-symbolic", 84, 1800))]),
            "connectivityReport": (
                True,
                "(ssis)",
                [GLib.Variant("(ssis)", ("5G", "network-cellular-5g-symbolic", 4, "network-cellular-signal-excellent-symbolic"))],
            ),
            "clipboardPush": (True, "", []),
            "clipboardPull": (True, "", []),
            "muteCall": (True, "", []),
            "mount": (True, "", []),
            "unmount": (True, "", []),
            "openPath": (True, "s", []),
            "keyboard": (True, "", []),
            "sms": (True, "", []),
            "sendSms": (True, "(ss)", []),
            "ring": (True, "", []),
            "ping": (True, "s", []),
            "share": (True, "", []),
            "sendNotification": (True, "a{sv}", []),
        }

    def start(self) -> None:
        self.reg_ids.append(
            self.bus.register_object(
                ps.ZORIN_PATH,
                self.node.lookup_interface(ps.OBJECT_MANAGER_IFACE),
                self._on_om_call,
                None,
                None,
            )
        )
        self.reg_ids.append(
            self.bus.register_object(
                ps.ZORIN_PATH,
                self.node.lookup_interface(ps.APP_IFACE),
                self._on_app_call,
                None,
                None,
            )
        )
        for path in (self.pixel_path, self.s26_path):
            self.reg_ids.append(
                self.bus.register_object(
                    path,
                    self.node.lookup_interface(ps.ACTIONS_IFACE),
                    self._on_actions_call,
                    None,
                    None,
                )
            )
        self.owner_id = Gio.bus_own_name_on_connection(
            self.bus,
            ps.ZORIN_BUS,
            Gio.BusNameOwnerFlags.NONE,
            None,
            None,
        )

    def stop(self) -> None:
        if self.owner_id:
            Gio.bus_unown_name(self.owner_id)
            self.owner_id = 0
        for rid in self.reg_ids:
            self.bus.unregister_object(rid)
        self.reg_ids.clear()

    def _device_variant_dict(self, props: dict) -> dict[str, GLib.Variant]:
        return {
            "Id": GLib.Variant("s", props["Id"]),
            "Name": GLib.Variant("s", props["Name"]),
            "Paired": GLib.Variant("b", props["Paired"]),
            "Connected": GLib.Variant("b", props["Connected"]),
            "Type": GLib.Variant("s", props["Type"]),
            "IconName": GLib.Variant("s", props["IconName"]),
            "EncryptionInfo": GLib.Variant("s", props["EncryptionInfo"]),
        }

    def _on_om_call(self, _conn, _sender, _path, _iface, method, _params, inv) -> None:
        if method == "GetManagedObjects":
            payload = {
                path: {ps.DEVICE_IFACE: self._device_variant_dict(props)}
                for path, props in self.devices.items()
            }
            inv.return_value(GLib.Variant("(a{oa{sa{sv}}})", (payload,)))

    def _on_app_call(self, _conn, _sender, _path, _iface, method, params, inv) -> None:
        if method == "ActivateAction":
            self.app_actions.append(params.unpack()[0])
        elif method == "Activate":
            self.app_actions.append("Activate")
        inv.return_value(None)

    def _on_actions_call(self, _conn, _sender, path, _iface, method, params, inv) -> None:
        if method == "DescribeAll":
            actions = self.s26_actions if path == self.s26_path else {}
            inv.return_value(GLib.Variant("(a{s(bgav)})", (actions,)))
            return
        if method == "Activate":
            name, param_list, _platform = params.unpack()
            self.activated_actions.append((path, name, list(param_list)))
            if path == self.s26_path and name == "mount":
                mount_dir = self.runtime_dir / "gvfs/sftp:host=192.0.2.66,port=1741"
                (mount_dir / "storage/emulated/0/DCIM/Camera").mkdir(parents=True, exist_ok=True)
                by_name = self.runtime_dir / "zorin-connect" / "by-name"
                by_name.mkdir(parents=True, exist_ok=True)
                link = by_name / "Galaxy S26 Ultra"
                if not link.exists():
                    link.symlink_to(mount_dir)
            inv.return_value(None)

    def update_s26_props(self, **updates) -> None:
        props = self.devices[self.s26_path]
        props.update(updates)
        changed = {
            k: self._device_variant_dict(props)[k]
            for k in updates
        }
        self.bus.emit_signal(
            None,
            self.s26_path,
            ps.PROPS_IFACE,
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (ps.DEVICE_IFACE, changed, [])),
        )

    def emit_decoy_update(self) -> None:
        self.devices[self.pixel_path]["Name"] = "Pixel 8 Updated"
        self.bus.emit_signal(
            None,
            self.pixel_path,
            ps.PROPS_IFACE,
            "PropertiesChanged",
            GLib.Variant(
                "(sa{sv}as)",
                (ps.DEVICE_IFACE, {"Name": GLib.Variant("s", "Pixel 8 Updated")}, []),
            ),
        )
        self.bus.emit_signal(
            None,
            self.pixel_path,
            ps.ACTIONS_IFACE,
            "Changed",
            GLib.Variant(
                "(asa{sb}a{sv}a{s(bgav)})",
                ([], {}, {"battery": GLib.Variant("(bsii)", (False, "battery-low-symbolic", 15, 300))}, {}),
            ),
        )

    def update_s26_battery(self, level: int) -> None:
        self.bus.emit_signal(
            None,
            self.s26_path,
            ps.ACTIONS_IFACE,
            "Changed",
            GLib.Variant(
                "(asa{sb}a{sv}a{s(bgav)})",
                ([], {}, {"battery": GLib.Variant("(bsii)", (True, "battery-good-symbolic", level, 1200))}, {}),
            ),
        )


def pump_until(predicate, timeout: float = 5.0) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


def run_private_scenario(tmpdir: Path) -> None:
    Adw.init()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    cache_dir = tmpdir / "cache"
    runtime_dir = tmpdir / "run"
    cache_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    server = MockZorinConnectServer(bus, runtime_dir)
    server.start()

    mem_backend = Gio.memory_settings_backend_new()
    packet_calls: list[list[str]] = []
    app = phone.PhoneApplication(
        non_unique=True,
        window_kwargs={
            "settings_backend": mem_backend,
            "runtime_dir": runtime_dir,
            "packet_spawner": lambda argv: packet_calls.append(argv),
            "packet_installed": True,
        },
    )
    app.register(None)
    app.activate()
    win = app.window
    assert win is not None

    try:
        # 1. Decoy Pixel 8 is ignored; unpaired S26 Ultra is NOT auto-selected
        pump_until(lambda: win.client.service_active and win.banner.get_revealed())
        assert win.client.selection.status == "not_paired"
        assert not win.keyboard_tile.get_sensitive()
        assert not win.gallery_tile.get_sensitive()
        assert not packet_calls, "Packet must never auto-launch on startup"
        assert not server.activated_actions, "No auto-browsing or remote actions on startup"

        # Verify no settings mutated on startup
        s = ps.DeviceSettings(server.s26_id, backend=mem_backend)
        assert s.get_clipboard_send() is False
        assert s.get_telephony_state()["ringing_pause"] is False

        # 2. Pair S26 Ultra -> UI becomes connected & live telemetry populates
        server.update_s26_props(Paired=True, Connected=True)
        pump_until(lambda: win.client.selection.status == "ready" and "84%" in win.battery_label.get_label())
        assert "5G (4/4)" in win.signal_label.get_label()
        assert win.battery_box.get_visible() and win.battery_time.get_label() == "Full in about 30 min"
        pump_until(lambda: abs(win.battery_bar.get_fraction() - .84) < .001)
        assert win.battery_bar.has_css_class("galaxy-meter-charging")
        assert (win.hero_picture is not None) == (tmpdir / "data/galaxy-buds-seuil/art/phone.png").exists()
        assert "1234ABCD" not in win.hero_subtitle.get_label()
        assert "Zorin Connect" in win.hero_subtitle.get_label()
        assert not server.activated_actions
        assert not (cache_dir / "zorin-connect").exists()
        assert not win.banner.get_revealed()
        assert win.keyboard_tile.get_sensitive()
        assert win.gallery_tile.get_sensitive()

        # 3. Clipboard privacy toggle & manual push
        win.clip_send_row.set_active(True)
        assert s.get_clipboard_send() is True
        win.clip_push_btn.emit("clicked")
        pump_until(lambda: any(a[1] == "clipboardPush" for a in server.activated_actions))

        # 4. Change incoming call audio without overwriting the in-call setting.
        win.ring_pause_row.set_active(True)
        win.ring_vol_row.set_selected(phone.VOLUME_MODES.index("lower"))
        tel = s.get_telephony_state()
        assert tel["ringing_pause"] and tel["ringing_volume"] == "lower"
        assert tel["talking_pause"] and tel["talking_volume"] == "mute"

        # 5. Remote keyboard
        win.keyboard_tile.emit("clicked")
        pump_until(lambda: any(a[1] == "keyboard" for a in server.activated_actions))

        # 6. Browse gallery -> mount -> open DCIM/Camera
        win.gallery_tile.emit("clicked")
        pump_until(lambda: any(a[1] == "openPath" for a in server.activated_actions))
        open_calls = [a for a in server.activated_actions if a[1] == "openPath"]
        assert open_calls[-1][2][0].endswith("/DCIM/Camera"), open_calls[-1]

        # 7. Quick Share Packet only on explicit click
        assert not packet_calls
        win.quickshare_tile.emit("clicked")
        assert packet_calls == [["/usr/bin/flatpak", "run", "io.github.nozwock.Packet"]]

        # 8. Open the live SMS UI on the intended phone. Never send an SMS.
        assert win.messages_tile.get_sensitive()
        win.messages_tile.emit("clicked")
        pump_until(lambda: any(a[1] == "sms" for a in server.activated_actions))
        assert all(a[0] == server.s26_path for a in server.activated_actions)
        assert not any(a[1] in ("sendSms", "sendNotification", "ring") for a in server.activated_actions)

        # 9. Setup switches only change local settings, no network test messages.
        win.select_page("setup")
        win.notif_send_row.set_active(False)
        assert not s.get_notification_send()
        full, low = "full-battery-notification", "low-battery-notification"
        before = s.get_switch("battery", low)
        win.battery_rows[full].set_active(not s.get_switch("battery", full))
        assert win.battery_rows[full].get_active() == s.get_switch("battery", full)
        assert s.get_switch("battery", low) == before == win.battery_rows[low].get_active()
        s.set_switch("battery", low, not before)
        pump_until(lambda: win.battery_rows[low].get_active() is not before)
        assert not list(cache_dir.glob("zorin-connect/**/*"))

        # 9b. Expanded setup help must stay expanded across decoy, encryption, and battery updates.
        sftp_row = win._diag_items["sftp"][0]
        sftp_row.set_expanded(True)
        assert sftp_row.get_expanded()
        server.emit_decoy_update()
        server.update_s26_props(EncryptionInfo="Verification key: 9999ZZZZ")
        server.update_s26_battery(85)
        pump_until(lambda: "85%" in win.battery_label.get_label())
        assert win._diag_items["sftp"][0].get_expanded(), "Expanded setup help collapsed on D-Bus update"
        assert "9999ZZZZ" not in win.hero_subtitle.get_label()
        assert "Pixel" not in win.hero_name.get_label()

        # 9c. External GSettings change syncs into UI without clobbering expanded setup help
        s.set_clipboard_receive(False)
        pump_until(lambda: not win.clip_recv_row.get_active())
        assert win._diag_items["sftp"][0].get_expanded()

        # 9d. Stale SFTP mount link is ignored rather than treated as mounted
        stale_link = runtime_dir / "zorin-connect" / "by-name" / "Galaxy S26 Ultra"
        mount_dir = runtime_dir / "gvfs/sftp:host=192.0.2.66,port=1741"
        if mount_dir.exists():
            import shutil
            shutil.rmtree(mount_dir)
        assert stale_link.is_symlink()
        win._refresh_ui()
        assert not win.unmount_btn.get_sensitive()

        # 10. CLI navigation
        for alias, expected in (("notifications", "setup"), ("overview", "overview")):
            win.select_page(alias)
            assert win.stack.get_visible_child_name() == expected

        # 11. Offline clears stale battery/signal, Refresh triggers app.refresh, and reconnect recovers
        server.update_s26_props(Connected=False)
        pump_until(lambda: win.client.selection.status == "offline" and win.banner.get_revealed())
        assert not win.keyboard_tile.get_sensitive()
        assert win.battery_label.get_label() == "Battery —"
        assert not win.battery_box.get_visible()
        assert win.signal_label.get_label() == "Signal —"

        server.app_actions.clear()
        win.refresh_btn.emit("clicked")
        pump_until(lambda: "refresh" in server.app_actions)

        server.update_s26_props(Connected=True)
        pump_until(lambda: win.client.selection.status == "ready" and not win.banner.get_revealed())
        assert win.keyboard_tile.get_sensitive()

        # 12. Service vanished handling
        server.stop()
        pump_until(lambda: win.client.selection.status == "service_offline" and win.banner.get_revealed())
        assert win.banner.get_button_label() == "Start Zorin Connect"
    finally:
        win.close()
        server.stop()

    # 13. Read-only GSettings write failure reverts switch and does not crash
    win2 = phone.PhoneWindow(
        app,
        settings_backend=Gio.null_settings_backend_new(),
        runtime_dir=runtime_dir,
        packet_installed=False,
    )
    win2.select_page("setup")
    win2.present()
    server2 = MockZorinConnectServer(bus, runtime_dir)
    server2.devices[server2.s26_path]["Paired"] = True
    server2.devices[server2.s26_path]["Connected"] = True
    server2.start()
    try:
        assert win2.stack.get_visible_child_name() == "setup"
        pump_until(lambda: win2.client.selection.status == "ready")
        assert not win2.clip_send_row.get_active()
        win2.clip_send_row.set_active(True)
        assert not win2.clip_send_row.get_active(), "Failed GSettings write must revert UI switch"
    finally:
        win2.close()
        server2.stop()


def run_cli_setup_check(tmpdir: Path) -> None:
    Adw.init()
    app = phone.PhoneApplication(
        non_unique=True,
        window_kwargs={
            "settings_backend": Gio.memory_settings_backend_new(),
            "runtime_dir": tmpdir / "run",
            "packet_installed": True,
        },
    )

    def _check_and_quit() -> bool:
        win = app.window
        assert win is not None
        assert win.stack.get_visible_child_name() == "setup"
        win.close()
        app.quit()
        return False

    GLib.timeout_add(150, _check_and_quit)
    rc = app.run(["phone.py", "--non-unique", "--page", "setup"])
    assert rc == 0, rc


# One blue pixel, as a stand-in for the user's own phone.png.
SOURCE_PICTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg==")


class PhoneAppIntegrationTest(unittest.TestCase):
    def _isolated_env(self, tmp: str) -> dict[str, str]:
        run_dir = Path(tmp) / "run"
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        return {
            "PATH": "/usr/bin:/bin",
            "HOME": tmp,
            "XDG_CACHE_HOME": f"{tmp}/cache",
            "XDG_CONFIG_HOME": f"{tmp}/config",
            "XDG_DATA_HOME": f"{tmp}/data",
            "XDG_RUNTIME_DIR": str(run_dir),
            "GSETTINGS_BACKEND": "memory",
            "GTK_A11Y": "none",
            "GSK_RENDERER": "cairo",
            "GIO_USE_VFS": "local",
            "GDK_DEBUG": "gl-disable",
        }

    def test_isolated_dbus_and_gtk4_app(self):
        for picture in (None, SOURCE_PICTURE):
            with self.subTest(picture=bool(picture)):
                self._isolated_app(picture)

    def _isolated_app(self, picture):
        with tempfile.TemporaryDirectory(prefix="phone-int-") as tmp:
            if picture:
                art = Path(tmp) / "data/galaxy-buds-seuil/art"
                art.mkdir(parents=True)
                (art / "phone.png").write_bytes(picture)
            proc = subprocess.run(
                ["xvfb-run", "-a", "dbus-run-session", "--config-file", str(Path(__file__).with_name("session.conf")),
                 "--", sys.executable, "-B", __file__, "--private", tmp],
                env=self._isolated_env(tmp),
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn("Traceback", proc.stdout + proc.stderr)
            self.assertNotIn("Failed to set text", proc.stderr)
            self.assertNotIn("error parsing markup", proc.stderr)

    def test_cli_page_setup_isolated(self):
        with tempfile.TemporaryDirectory(prefix="phone-cli-") as tmp:
            proc = subprocess.run(
                ["xvfb-run", "-a", "dbus-run-session", "--config-file", str(Path(__file__).with_name("session.conf")),
                 "--", sys.executable, "-B", __file__, "--private-setup", tmp],
                env=self._isolated_env(tmp),
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn("Traceback", proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--private":
        run_private_scenario(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--private-setup":
        run_cli_setup_check(Path(sys.argv[2]))
    else:
        unittest.main()
