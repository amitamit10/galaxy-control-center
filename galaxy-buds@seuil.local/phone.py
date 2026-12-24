#!/usr/bin/python3 -B
# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone GTK4/libadwaita Galaxy S26 Ultra companion powered by Zorin Connect 74."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

MODULE_DIR = Path(__file__).resolve().parent
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

import device_art  # noqa: E402
from phone_service import (  # noqa: E402
    DeviceSelection,
    DeviceSettings,
    GalleryController,
    ZorinConnectClient,
    diagnose_permissions,
    is_packet_installed,
    launch_quick_share,
)

APP_ID = "local.seuil.GalaxyPhone"
APP_VERSION = "1.0.0"

VOLUME_MODES = ("lower", "mute", "nothing", "restore")
VOLUME_LABELS = (
    "Lower to 15%",
    "Mute audio",
    "Leave unchanged",
    "Restore immediately",
)

PAGE_ALIASES = {
    "overview": "overview",
    "phone": "overview",
    "clipboard": "overview",
    "calls": "overview",
    "setup": "setup",
    "alerts": "setup",
    "notifications": "setup",
    "permissions": "setup",
}

GALAXY_CSS = """
.galaxy-hero {
    background-color: alpha(@accent_bg_color, 0.10);
    border-radius: 18px;
    padding: 14px 16px;
    border: 1px solid alpha(@accent_bg_color, 0.20);
}
.galaxy-chip {
    background-color: alpha(@card_fg_color, 0.08);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}
.status-pill {
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
    color: @window_fg_color;
}
.status-ready {
    background-color: alpha(#168d80, 0.18);
    border: 1px solid alpha(#168d80, 0.38);
}
.status-warning {
    background-color: alpha(#c88a00, 0.18);
    border: 1px solid alpha(#c88a00, 0.38);
}
.status-offline {
    background-color: alpha(#d64933, 0.18);
    border: 1px solid alpha(#d64933, 0.38);
}
.galaxy-tile {
    border-radius: 16px;
    padding: 12px 10px;
}
.badge-circle {
    border-radius: 999px;
    padding: 8px;
    color: white;
}
.badge-blue { background-color: #326cde; }
.badge-mint { background-color: #168d80; }
.badge-violet { background-color: #8a5cd9; }
.badge-amber { background-color: #c86f2d; }
.galaxy-meter > trough, .galaxy-meter > trough > progress { min-height: 7px; border-radius: 4px; }
.galaxy-meter > trough > progress { background-color: #3776eb; }
.galaxy-meter-charging > trough > progress { background-color: #2fb388; }
.galaxy-meter-low > trough > progress { background-color: #fa7758; }
"""


def esc(text: str) -> str:
    """Escape plain text for Adw rows/groups whose labels default to Pango markup."""
    return GLib.markup_escape_text(text or "", -1)


def set_accessible(widget: Gtk.Widget, label: str, description: str | None = None) -> None:
    """Attach clear GTK4 accessibility metadata."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
    if description:
        widget.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])


def normalize_page_name(value: str | None) -> str:
    if not value:
        return "overview"
    return PAGE_ALIASES.get(value.strip().lower(), "overview")


class PhoneWindow(Adw.ApplicationWindow):
    """Compact Galaxy-style S26 Ultra companion window."""

    def __init__(
        self,
        application: Adw.Application,
        target_override: str | None = None,
        client: ZorinConnectClient | None = None,
        settings_backend: Gio.SettingsBackend | None = None,
        schema_source: Gio.SettingsSchemaSource | None = None,
        runtime_dir: Path | None = None,
        packet_spawner: Callable[[list[str]], Any] | None = None,
        uri_opener: Callable[[str], None] | None = None,
        packet_installed: bool | None = None,
    ) -> None:
        super().__init__(
            application=application,
            title="Galaxy S26 Ultra",
            default_width=472,
            default_height=700,
        )
        self.set_size_request(392, 480)

        self._syncing = False
        self._packet_spawner = packet_spawner
        self._packet_installed_override = packet_installed
        self._app_filter_rows: list[Gtk.Widget] = []
        self._app_filter_map: dict[str, Adw.SwitchRow] = {}
        self._app_filter_empty: Gtk.Widget | None = None
        self._diag_items: dict[str, tuple[Adw.ExpanderRow, Gtk.Label, Adw.ActionRow]] = {}
        self._diag_order: list[str] = []
        self._expanded_diag_keys: set[str] = set()

        self.client = client or ZorinConnectClient(
            self._on_backend_update,
            target_override=target_override,
            settings_backend=settings_backend,
            schema_source=schema_source,
        )
        if client is not None:
            client._on_update = self._on_backend_update

        self.gallery = GalleryController(
            self.client,
            runtime_dir=runtime_dir,
            uri_opener=uri_opener,
        )
        self.gallery.connect_mount_signals(self._on_mount_changed)

        self._install_css()
        self._build_ui()
        self.connect("close-request", self._on_close_request)

        # Start watching D-Bus passively; no settings mutation or auto-browsing on startup.
        self.client.start()
        self._refresh_ui()

    def _install_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(GALAXY_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar)

        self.stack = Adw.ViewStack()
        self.switcher = Adw.ViewSwitcher(
            stack=self.stack,
            policy=Adw.ViewSwitcherPolicy.NARROW,
        )

        header = Adw.HeaderBar()
        header.set_title_widget(self.switcher)

        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh device state")
        set_accessible(self.refresh_btn, "Refresh device state")
        self.refresh_btn.connect("clicked", self._on_refresh_clicked)
        header.pack_start(self.refresh_btn)

        self.prefs_btn = Gtk.Button(
            icon_name="preferences-system-symbolic",
            tooltip_text="Open Zorin Connect settings",
        )
        set_accessible(self.prefs_btn, "Open Zorin Connect settings")
        self.prefs_btn.connect("clicked", lambda *_: self.client.activate_app_action("preferences", None, self._toast_result))
        header.pack_end(self.prefs_btn)

        toolbar.add_top_bar(header)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        toolbar.set_content(content_box)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self._on_banner_action)
        content_box.append(self.banner)

        content_box.append(self.stack)

        self._build_overview_page()
        self._build_setup_page()

    def _make_scrolled_page(self) -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
            hexpand=True,
        )
        clamp = Adw.Clamp(maximum_size=520, tightening_threshold=380)
        scrolled.set_child(clamp)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
            margin_top=12,
            margin_bottom=18,
            margin_start=14,
            margin_end=14,
        )
        clamp.set_child(box)
        return scrolled, box

    def _build_overview_page(self) -> None:
        scrolled, root = self._make_scrolled_page()

        # Hero Card
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hero.add_css_class("galaxy-hero")
        root.append(hero)

        self.hero_picture = self._own_picture()
        if self.hero_picture:
            hero.append(self.hero_picture)

        hero_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hero.append(hero_top)

        icon_bin = Gtk.Box()
        icon_bin.add_css_class("badge-circle")
        icon_bin.add_css_class("badge-blue")
        icon_bin.set_valign(Gtk.Align.CENTER)
        icon_bin.append(Gtk.Image(icon_name="smartphone-symbolic", pixel_size=22))
        if not self.hero_picture:
            hero_top.append(icon_bin)

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        hero_top.append(title_col)

        self.hero_name = Gtk.Label(label="Galaxy S26 Ultra", xalign=0)
        self.hero_name.add_css_class("title-3")
        self.hero_name.set_ellipsize(Pango.EllipsizeMode.END)
        title_col.append(self.hero_name)

        self.hero_subtitle = Gtk.Label(label="Checking Zorin Connect…", xalign=0, wrap=True)
        self.hero_subtitle.add_css_class("dim-label")
        self.hero_subtitle.add_css_class("caption")
        title_col.append(self.hero_subtitle)

        self.hero_pill = Gtk.Label(label="Checking")
        self.hero_pill.add_css_class("status-pill")
        self.hero_pill.set_valign(Gtk.Align.CENTER)
        hero_top.append(self.hero_pill)

        chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hero.append(chips)

        self.battery_chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.battery_chip.add_css_class("galaxy-chip")
        self.battery_icon = Gtk.Image(icon_name="battery-missing-symbolic", pixel_size=14)
        self.battery_label = Gtk.Label(label="Battery —")
        self.battery_chip.append(self.battery_icon)
        self.battery_chip.append(self.battery_label)
        chips.append(self.battery_chip)

        self.signal_chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.signal_chip.add_css_class("galaxy-chip")
        self.signal_icon = Gtk.Image(icon_name="network-cellular-offline-symbolic", pixel_size=14)
        self.signal_label = Gtk.Label(label="Signal —")
        self.signal_chip.append(self.signal_icon)
        self.signal_chip.append(self.signal_label)
        chips.append(self.signal_chip)

        self.battery_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, visible=False)
        self.battery_bar = Gtk.ProgressBar()
        self.battery_bar.add_css_class("galaxy-meter")
        self.battery_box.append(self.battery_bar)
        self.battery_time = Gtk.Label(xalign=0)
        self.battery_time.add_css_class("caption")
        self.battery_box.append(self.battery_time)
        hero.append(self.battery_box)
        # Glides to each new level, unless animations are off in GNOME.
        self.battery_glide = Adw.TimedAnimation.new(
            self.battery_bar, 0, 0, 700, Adw.PropertyAnimationTarget.new(self.battery_bar, "fraction"))

        # Quick Action Tiles (2x2)
        grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        root.append(grid)

        self.gallery_tile, self.gallery_tile_sub = self._make_tile(
            "Gallery",
            "Open camera folder",
            "folder-pictures-symbolic",
            "badge-mint",
            self._on_browse_gallery,
        )
        self.keyboard_tile, self.keyboard_tile_sub = self._make_tile(
            "Remote keyboard",
            "Type on your phone",
            "input-keyboard-symbolic",
            "badge-violet",
            lambda *_: self.client.activate_device_action("keyboard", None, self._toast_result),
        )
        self.quickshare_tile, self.quickshare_tile_sub = self._make_tile(
            "Quick Share",
            "Send or receive files",
            "send-to-symbolic",
            "badge-blue",
            self._on_quick_share,
        )
        self.messages_tile, self.messages_tile_sub = self._make_tile(
            "Messages",
            "Read and reply",
            "chat-message-new-symbolic",
            "badge-amber",
            lambda *_: self.client.activate_device_action("sms", None, self._toast_result),
        )

        grid.attach(self.messages_tile, 0, 0, 1, 1)
        grid.attach(self.gallery_tile, 1, 0, 1, 1)
        grid.attach(self.quickshare_tile, 0, 1, 1, 1)
        grid.attach(self.keyboard_tile, 1, 1, 1, 1)

        # Universal Clipboard Card
        clip_group = Adw.PreferencesGroup(
            title="Universal clipboard",
        )
        root.append(clip_group)

        self.clip_send_row = Adw.SwitchRow(
            title="Laptop to phone",
            subtitle="Send copied text automatically, including sensitive text",
        )
        self.clip_send_row.connect("notify::active", self._on_clip_send_toggled)
        clip_group.add(self.clip_send_row)

        self.clip_recv_row = Adw.SwitchRow(
            title="Phone to laptop",
            subtitle="Tap “Send Clipboard” in the Zorin Connect notification on your phone",
        )
        self.clip_recv_row.connect("notify::active", self._on_clip_recv_toggled)
        clip_group.add(self.clip_recv_row)

        clip_manual_row = Adw.ActionRow(title="Send current text once")
        self.clip_push_btn = Gtk.Button(label="Send to phone", valign=Gtk.Align.CENTER)
        self.clip_push_btn.connect("clicked", self._on_clip_push)
        clip_manual_row.add_suffix(self.clip_push_btn)
        clip_group.add(clip_manual_row)

        # Call Audio (Telephony) Card
        call_group = Adw.PreferencesGroup(
            title="Phone calls",
            description="Zorin restores your audio when the call ends.",
        )
        root.append(call_group)

        self.ring_pause_row = Adw.SwitchRow(
            title="Pause media when the phone rings",
        )
        self.ring_pause_row.connect("notify::active", lambda row, *_: self._on_telephony_bool("ringing-pause", row.get_active()))
        call_group.add(self.ring_pause_row)

        self.ring_vol_row = Adw.ComboRow(
            title="Volume while ringing",
            model=Gtk.StringList.new(list(VOLUME_LABELS)),
        )
        self.ring_vol_row.connect("notify::selected", lambda row, *_: self._on_telephony_combo("ringing-volume", row.get_selected()))
        call_group.add(self.ring_vol_row)

        self.talk_pause_row = Adw.SwitchRow(
            title="Pause media during calls",
        )
        self.talk_pause_row.connect("notify::active", lambda row, *_: self._on_telephony_bool("talking-pause", row.get_active()))
        call_group.add(self.talk_pause_row)

        self.talk_vol_row = Adw.ComboRow(
            title="Volume during calls",
            model=Gtk.StringList.new(list(VOLUME_LABELS)),
        )
        self.talk_vol_row.connect("notify::selected", lambda row, *_: self._on_telephony_combo("talking-volume", row.get_selected()))
        call_group.add(self.talk_vol_row)

        self.talk_mic_row = Adw.SwitchRow(
            title="Mute laptop microphone during calls",
        )
        self.talk_mic_row.connect("notify::active", lambda row, *_: self._on_telephony_bool("talking-microphone", row.get_active()))
        call_group.add(self.talk_mic_row)

        page = self.stack.add_titled_with_icon(scrolled, "overview", "Phone", "smartphone-symbolic")
        page.set_needs_attention(False)

    @staticmethod
    def _own_picture() -> Gtk.Picture | None:
        """The phone picture the user added for the top bar menu, if there is one."""
        path = device_art.picture("phone", GLib.get_user_data_dir())
        if path is None:
            return None
        try:
            texture = Gdk.Texture.new_from_filename(str(path))
        except GLib.Error:
            return None
        picture = Gtk.Picture(paintable=texture, content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                              halign=Gtk.Align.CENTER, height_request=104, width_request=208)
        set_accessible(picture, "Galaxy S26 Ultra")
        return picture

    def _show_battery(self, dev: Any) -> None:
        bat = dev.battery if dev and dev.connected else None
        known = bat is not None and 0 <= bat.level <= 100
        self.battery_box.set_visible(known)
        if not known:
            self.battery_glide.reset()
            return
        for name, on in (("galaxy-meter-charging", bat.charging),
                         ("galaxy-meter-low", bat.level <= 15 and not bat.charging)):
            (self.battery_bar.add_css_class if on else self.battery_bar.remove_css_class)(name)
        self.battery_time.set_label(bat.time_text)
        self.battery_bar.update_property([Gtk.AccessibleProperty.LABEL], [f"Phone battery {bat.level} percent"])
        level = bat.level / 100
        if self.battery_glide.get_value_to() != level:
            self.battery_glide.set_value_from(self.battery_bar.get_fraction())
            self.battery_glide.set_value_to(level)
            self.battery_glide.play()

    def _make_tile(
        self,
        title: str,
        subtitle: str,
        icon_name: str,
        badge_cls: str,
        on_click: Callable[..., None],
    ) -> tuple[Gtk.Button, Gtk.Label]:
        btn = Gtk.Button()
        btn.add_css_class("card")
        btn.add_css_class("galaxy-tile")
        btn.connect("clicked", on_click)
        set_accessible(btn, title, subtitle)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn.set_child(box)

        badge = Gtk.Box()
        badge.add_css_class("badge-circle")
        badge.add_css_class(badge_cls)
        badge.set_valign(Gtk.Align.CENTER)
        badge.append(Gtk.Image(icon_name=icon_name, pixel_size=18))
        box.append(badge)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        text_col.set_valign(Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title_lbl.add_css_class("heading")
        sub_lbl = Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        sub_lbl.add_css_class("caption")
        sub_lbl.add_css_class("dim-label")
        text_col.append(title_lbl)
        text_col.append(sub_lbl)
        box.append(text_col)
        return btn, sub_lbl

    def _build_setup_page(self) -> None:
        scrolled, root = self._make_scrolled_page()

        notif_group = Adw.PreferencesGroup(
            title="Notifications",
            description=(
                "See phone alerts in the top bar. Expand a notification and choose Reply "
                "when the phone app supports it."
            ),
        )
        root.append(notif_group)

        self.notif_send_row = Adw.SwitchRow(
            title="Also send laptop alerts to the phone",
        )
        self.notif_send_row.connect("notify::active", self._on_notif_send_toggled)
        notif_group.add(self.notif_send_row)

        self.notif_active_row = Adw.SwitchRow(
            title="Send even when using the laptop",
        )
        self.notif_active_row.connect("notify::active", self._on_notif_active_toggled)
        notif_group.add(self.notif_active_row)

        self.app_filters_expander = Adw.ExpanderRow(
            title="Choose which laptop apps to share",
        )
        notif_group.add(self.app_filters_expander)

        battery_group = Adw.PreferencesGroup(title="Phone battery alerts")
        root.append(battery_group)
        self.battery_rows: dict[str, Adw.SwitchRow] = {}
        for key, title in (("full-battery-notification", "Tell me when the phone is fully charged"),
                           ("low-battery-notification", "Tell me when the phone battery is low")):
            row = Adw.SwitchRow(title=title)
            row.connect("notify::active", self._on_battery_alert_toggled, key)
            battery_group.add(row)
            self.battery_rows[key] = row

        # Secondary storage/share strip
        files_group = Adw.PreferencesGroup(title="Phone storage")
        root.append(files_group)

        self.automount_row = Adw.SwitchRow(
            title="Connect storage automatically",
            subtitle="Make shared folders available when the phone connects",
        )
        self.automount_row.connect("notify::active", self._on_automount_toggled)
        files_group.add(self.automount_row)

        storage_actions = Adw.ActionRow(
            title="Shared folders",
            subtitle="Open phone storage or send a file via Zorin Connect",
        )
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        self.open_root_btn = Gtk.Button(label="Files")
        self.open_root_btn.set_tooltip_text("Mount and open root phone storage")
        set_accessible(self.open_root_btn, "Open root phone storage in Files")
        self.open_root_btn.connect("clicked", lambda *_: self._browse_gallery(root_only=True))
        self.unmount_btn = Gtk.Button(icon_name="media-eject-symbolic", tooltip_text="Unmount SFTP storage")
        set_accessible(self.unmount_btn, "Unmount phone SFTP storage")
        self.unmount_btn.connect("clicked", self._on_unmount_clicked)
        self.share_btn = Gtk.Button(label="Send File")
        self.share_btn.set_tooltip_text("Send file or link via Zorin Connect")
        set_accessible(self.share_btn, "Send file via Zorin Connect")
        self.share_btn.connect("clicked", lambda *_: self.client.activate_device_action("share", None, self._toast_result))
        btn_box.append(self.open_root_btn)
        btn_box.append(self.unmount_btn)
        btn_box.append(self.share_btn)
        storage_actions.add_suffix(btn_box)
        files_group.add(storage_actions)

        self.diag_group = Adw.PreferencesGroup(
            title="Set up your S26 Ultra",
            description="Expand a feature for phone instructions. Status reflects what the laptop can see.",
        )
        root.append(self.diag_group)
        self._diag_rows: list[Gtk.Widget] = []

        self.stack.add_titled_with_icon(scrolled, "setup", "Setup", "preferences-system-symbolic")

    def select_page(self, page_name: str) -> None:
        self.stack.set_visible_child_name(normalize_page_name(page_name))

    def show_toast(self, text: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(esc(text)))

    def _toast_result(self, ok: bool, msg: str) -> None:
        if msg:
            self.show_toast(msg)
        elif not ok:
            self.show_toast("Action failed.")

    def _on_backend_update(self) -> None:
        self.gallery.abort_if_stale()
        self._refresh_ui()

    def _on_mount_changed(self) -> None:
        self._refresh_ui()

    def _on_refresh_clicked(self, *_args: Any) -> None:
        self.client.refresh_objects()
        if self.client.service_active:
            self.client.activate_app_action(
                "refresh",
                None,
                lambda ok, msg: self.show_toast(msg) if not ok and msg else None,
            )
        self.show_toast("Checking the phone connection…")

    def _on_banner_action(self, *_args: Any) -> None:
        sel = self.client.selection
        if sel.status == "service_offline":
            self.client.start_service(self._toast_result)
        elif sel.status in ("not_paired", "not_found", "invalid_override"):
            self.client.activate_app_action("preferences", None, self._toast_result)
        else:
            self._on_refresh_clicked()

    def _on_close_request(self, *_args: Any) -> bool:
        self.gallery.close()
        self.client.stop()
        return False

    def _refresh_ui(self) -> None:
        sel: DeviceSelection = self.client.selection
        dev = sel.device
        settings = self.client.get_settings(dev.device_id) if dev else None
        has_settings = bool(settings and settings.available())
        scheme = settings.connection_scheme() if has_settings else ""

        # Banner
        if sel.status == "ready":
            self.banner.set_revealed(False)
        else:
            self.banner.set_title(esc(sel.message))
            if sel.status == "service_offline":
                self.banner.set_button_label("Start Zorin Connect")
            elif sel.status in ("not_paired", "not_found", "invalid_override"):
                self.banner.set_button_label("Zorin Connect")
            else:
                self.banner.set_button_label("Refresh")
            self.banner.set_revealed(True)

        # Hero
        self.hero_pill.remove_css_class("status-ready")
        self.hero_pill.remove_css_class("status-warning")
        self.hero_pill.remove_css_class("status-offline")

        if dev is None:
            self.hero_name.set_label("Galaxy S26 Ultra")
            self.hero_subtitle.set_label("Zorin Connect")
            self.hero_pill.set_label("Service Offline" if sel.status == "service_offline" else "Not Paired")
            self.hero_pill.add_css_class("status-offline")
            self.battery_icon.set_from_icon_name("battery-missing-symbolic")
            self.battery_label.set_label("Battery —")
            self.signal_icon.set_from_icon_name("network-cellular-offline-symbolic")
            self.signal_label.set_label("Signal —")
        else:
            self.hero_name.set_label(dev.name or "Galaxy S26 Ultra")
            if dev.connected:
                transport = "Wi-Fi" if scheme == "lan" else "Bluetooth" if scheme == "bluetooth" else ""
                self.hero_subtitle.set_label(
                    f"Paired via Zorin Connect · {transport}" if transport else "Paired via Zorin Connect"
                )
                self.hero_pill.set_label("Connected")
                self.hero_pill.add_css_class("status-ready")

                bat = dev.battery
                if bat.level >= 0:
                    self.battery_icon.set_from_icon_name(bat.icon_name)
                    self.battery_label.set_label(f"{bat.level}%")
                else:
                    self.battery_icon.set_from_icon_name("battery-missing-symbolic")
                    self.battery_label.set_label("Battery —")

                conn = dev.connectivity
                if conn.signal_strength >= 0 or conn.network_type:
                    self.signal_icon.set_from_icon_name(conn.signal_icon)
                    self.signal_label.set_label(conn.summary)
                else:
                    self.signal_icon.set_from_icon_name("network-cellular-offline-symbolic")
                    self.signal_label.set_label("Signal —")
            else:
                self.hero_subtitle.set_label("Paired via Zorin Connect · Offline")
                self.hero_pill.set_label("Offline")
                self.hero_pill.add_css_class("status-offline")
                self.battery_icon.set_from_icon_name("battery-missing-symbolic")
                self.battery_label.set_label("Battery —")
                self.signal_icon.set_from_icon_name("network-cellular-offline-symbolic")
                self.signal_label.set_label("Signal —")

        self._show_battery(dev)
        if self.hero_picture:
            self.hero_picture.set_opacity(1 if dev and dev.connected else 0.45)

        connected = bool(dev and dev.connected)
        mounted = self.gallery.is_mounted() if connected else False
        gallery_busy = self.gallery.busy
        packet_ok = (
            self._packet_installed_override
            if self._packet_installed_override is not None
            else is_packet_installed()
        )

        # Quick tiles sensitivity & subtitles
        can_gallery = connected and (dev.action_enabled("mount") or mounted)
        self.gallery_tile.set_sensitive(can_gallery and not gallery_busy)
        if gallery_busy:
            self.gallery_tile_sub.set_label("Connecting…")
        elif mounted:
            self.gallery_tile_sub.set_label("Mounted · Open photos")
        elif connected and scheme == "bluetooth" and not dev.action_enabled("mount"):
            self.gallery_tile_sub.set_label("Connect over Wi-Fi")
        else:
            self.gallery_tile_sub.set_label("Open camera folder")

        self.keyboard_tile.set_sensitive(connected and dev.action_enabled("keyboard"))
        self.quickshare_tile.set_sensitive(True)  # Packet works independently over BT/Wi-Fi
        self.quickshare_tile_sub.set_label("Send or receive files" if packet_ok else "Packet required")
        self.messages_tile.set_sensitive(connected and dev.action_enabled("sms"))

        self.open_root_btn.set_sensitive(can_gallery and not gallery_busy)
        self.unmount_btn.set_sensitive(connected and mounted and dev.action_enabled("unmount") and not gallery_busy)
        self.share_btn.set_sensitive(connected and dev.action_enabled("share"))

        self.clip_push_btn.set_sensitive(connected and dev.action_enabled("clipboardPush"))
        # Sync GSettings controls cleanly without writing back
        self._syncing = True
        try:
            for row in (
                self.automount_row,
                self.clip_send_row,
                self.clip_recv_row,
                self.ring_pause_row,
                self.ring_vol_row,
                self.talk_pause_row,
                self.talk_vol_row,
                self.talk_mic_row,
                self.notif_send_row,
                self.notif_active_row,
                self.app_filters_expander,
            ):
                row.set_sensitive(has_settings)
            for key, row in self.battery_rows.items():
                value = settings.get_switch("battery", key) if settings and has_settings else None
                row.set_sensitive(value is not None)
                self._set_switch_if_diff(row, bool(value))

            if settings and has_settings:
                self._set_switch_if_diff(self.automount_row, settings.get_sftp_automount())
                self._set_switch_if_diff(self.clip_send_row, settings.get_clipboard_send())
                self._set_switch_if_diff(self.clip_recv_row, settings.get_clipboard_receive())

                tel = settings.get_telephony_state()
                self._set_switch_if_diff(self.ring_pause_row, tel["ringing_pause"])
                ring_idx = VOLUME_MODES.index(tel["ringing_volume"]) if tel["ringing_volume"] in VOLUME_MODES else 0
                if self.ring_vol_row.get_selected() != ring_idx:
                    self.ring_vol_row.set_selected(ring_idx)
                self._set_switch_if_diff(self.talk_pause_row, tel["talking_pause"])
                talk_idx = VOLUME_MODES.index(tel["talking_volume"]) if tel["talking_volume"] in VOLUME_MODES else 1
                if self.talk_vol_row.get_selected() != talk_idx:
                    self.talk_vol_row.set_selected(talk_idx)
                self._set_switch_if_diff(self.talk_mic_row, tel["talking_microphone"])

                self._set_switch_if_diff(self.notif_send_row, settings.get_notification_send())
                self._set_switch_if_diff(self.notif_active_row, settings.get_notification_send_active())
                self._rebuild_app_filters(settings)
            else:
                self._rebuild_app_filters(None)
        finally:
            self._syncing = False

        self._rebuild_diagnostics(sel, settings, packet_ok)

    @staticmethod
    def _set_switch_if_diff(row: Adw.SwitchRow, value: bool) -> None:
        if row.get_active() != bool(value):
            row.set_active(bool(value))

    def _clear_app_filters(self) -> None:
        for row in self._app_filter_rows:
            self.app_filters_expander.remove(row)
        self._app_filter_rows.clear()
        self._app_filter_map.clear()
        self._app_filter_empty = None

    def _rebuild_app_filters(self, settings: DeviceSettings | None) -> None:
        apps = settings.get_notification_applications() if settings else {}
        if not apps:
            if self._app_filter_empty is not None and len(self._app_filter_rows) == 1:
                return
            self._clear_app_filters()
            empty = Adw.ActionRow(
                title="No per-app rules recorded yet",
                subtitle="Apps appear here after Zorin Connect observes desktop notifications",
            )
            empty.set_sensitive(False)
            self.app_filters_expander.add_row(empty)
            self._app_filter_rows.append(empty)
            self._app_filter_empty = empty
            return

        names = sorted(apps.keys(), key=str.lower)[:20]
        if list(self._app_filter_map.keys()) == names:
            for app_name in names:
                info = apps[app_name] if isinstance(apps[app_name], dict) else {}
                self._set_switch_if_diff(self._app_filter_map[app_name], bool(info.get("enabled", True)))
            return

        self._clear_app_filters()
        for app_name in names:
            info = apps[app_name] if isinstance(apps[app_name], dict) else {}
            row = Adw.SwitchRow(title=esc(app_name), active=bool(info.get("enabled", True)))
            row.connect(
                "notify::active",
                lambda r, _pspec, name=app_name: self._on_app_filter_toggled(name, r.get_active()),
            )
            self.app_filters_expander.add_row(row)
            self._app_filter_rows.append(row)
            self._app_filter_map[app_name] = row

    @staticmethod
    def _apply_pill_style(pill: Gtk.Label, status: str) -> None:
        label = {"ready": "Available", "warning": "Check", "missing": "Not found"}.get(status, "Offline")
        pill.set_label(label)
        pill.remove_css_class("status-ready")
        pill.remove_css_class("status-warning")
        pill.remove_css_class("status-offline")
        pill.add_css_class(
            "status-ready" if status == "ready"
            else "status-warning" if status == "warning"
            else "status-offline"
        )

    def _rebuild_diagnostics(
        self,
        sel: DeviceSelection,
        settings: DeviceSettings | None,
        packet_ok: bool,
    ) -> None:
        checks = diagnose_permissions(sel, settings, packet_ok)
        new_order = [c.key for c in checks]
        if new_order == self._diag_order:
            for check in checks:
                exp, pill, detail = self._diag_items[check.key]
                exp.set_title(esc(check.title))
                exp.set_subtitle(esc(check.summary))
                self._apply_pill_style(pill, check.status)
                detail.set_subtitle(esc(check.fix_steps))
            return

        for row in self._diag_rows:
            self.diag_group.remove(row)
        self._diag_rows.clear()
        self._diag_items.clear()
        self._diag_order = new_order

        for check in checks:
            exp = Adw.ExpanderRow(title=esc(check.title), subtitle=esc(check.summary))
            pill = Gtk.Label(valign=Gtk.Align.CENTER)
            pill.add_css_class("status-pill")
            self._apply_pill_style(pill, check.status)
            exp.add_suffix(pill)

            detail = Adw.ActionRow(title="How to use it", subtitle=esc(check.fix_steps))
            exp.add_row(detail)
            if check.key in self._expanded_diag_keys:
                exp.set_expanded(True)
            exp.connect(
                "notify::expanded",
                lambda r, _pspec, k=check.key: (
                    self._expanded_diag_keys.add(k)
                    if r.get_expanded()
                    else self._expanded_diag_keys.discard(k)
                ),
            )
            self.diag_group.add(exp)
            self._diag_rows.append(exp)
            self._diag_items[check.key] = (exp, pill, detail)

    # User-driven GSettings handlers
    def _current_settings(self) -> DeviceSettings | None:
        dev = self.client.selection.device
        return self.client.get_settings(dev.device_id) if dev else None

    def _revert_switch(self, row: Adw.SwitchRow, value: bool, err_msg: str) -> None:
        self._syncing = True
        try:
            row.set_active(bool(value))
        finally:
            self._syncing = False
        self.show_toast(err_msg)

    def _revert_combo(self, row: Adw.ComboRow, index: int, err_msg: str) -> None:
        self._syncing = True
        try:
            row.set_selected(index)
        finally:
            self._syncing = False
        self.show_toast(err_msg)

    def _on_automount_toggled(self, row: Adw.SwitchRow, _pspec: Any) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        desired = row.get_active()
        if s and s.available() and s.set_sftp_automount(desired):
            self.show_toast("Storage preference saved.")
        else:
            fallback = s.get_sftp_automount() if (s and s.available()) else False
            self._revert_switch(row, fallback, "Couldn’t save storage preference.")

    def _on_battery_alert_toggled(self, row: Adw.SwitchRow, _pspec: Any, key: str) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        if s and s.available() and s.set_switch("battery", key, row.get_active()):
            self.show_toast("Battery alert saved.")
        else:
            self._revert_switch(row, bool(s and s.get_switch("battery", key)), "Couldn’t save battery alert.")

    def _on_clip_send_toggled(self, row: Adw.SwitchRow, _pspec: Any) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        desired = row.get_active()
        ok = False
        if s and s.available():
            ok = (s.enable_plugin("clipboard") if desired else True) and s.set_clipboard_send(desired)
        if ok:
            self.show_toast(
                "Copied text will sync to the phone."
                if desired
                else "Automatic sending is off."
            )
        else:
            fallback = s.get_clipboard_send() if (s and s.available()) else False
            self._revert_switch(row, fallback, "Couldn’t save clipboard setting.")

    def _on_clip_recv_toggled(self, row: Adw.SwitchRow, _pspec: Any) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        desired = row.get_active()
        if s and s.available() and s.set_clipboard_receive(desired):
            self.show_toast("Clipboard preference saved.")
        else:
            fallback = s.get_clipboard_receive() if (s and s.available()) else True
            self._revert_switch(row, fallback, "Couldn’t save clipboard setting.")

    def _on_clip_push(self, *_args: Any) -> None:
        self.client.activate_device_action(
            "clipboardPush",
            None,
            lambda ok, msg: self.show_toast(
                "Asked Zorin Connect to share the current text."
                if ok
                else (msg or "Clipboard push failed.")
            ),
        )

    def _on_telephony_bool(self, key: str, value: bool) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        row_map = {
            "ringing-pause": (self.ring_pause_row, "ringing_pause"),
            "talking-pause": (self.talk_pause_row, "talking_pause"),
            "talking-microphone": (self.talk_mic_row, "talking_microphone"),
        }
        if s and s.available() and s.set_telephony_key(key, value):
            self.show_toast("Updated call audio setting.")
        else:
            row, state_key = row_map[key]
            fallback = s.get_telephony_state()[state_key] if (s and s.available()) else False
            self._revert_switch(row, fallback, "Couldn’t save call audio setting.")

    def _on_telephony_combo(self, key: str, idx: int) -> None:
        if self._syncing or idx < 0 or idx >= len(VOLUME_MODES):
            return
        s = self._current_settings()
        row_map = {
            "ringing-volume": (self.ring_vol_row, "ringing_volume", 0),
            "talking-volume": (self.talk_vol_row, "talking_volume", 1),
        }
        if s and s.available() and s.set_telephony_key(key, VOLUME_MODES[idx]):
            self.show_toast(f"Call volume set to {VOLUME_LABELS[idx].lower()}.")
        else:
            row, state_key, default_idx = row_map[key]
            mode = s.get_telephony_state()[state_key] if (s and s.available()) else VOLUME_MODES[default_idx]
            fallback = VOLUME_MODES.index(mode) if mode in VOLUME_MODES else default_idx
            self._revert_combo(row, fallback, "Couldn’t save call volume setting.")

    def _on_notif_send_toggled(self, row: Adw.SwitchRow, _pspec: Any) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        desired = row.get_active()
        if s and s.available() and s.set_notification_send(desired):
            self.show_toast("Updated notification forwarding setting.")
        else:
            fallback = s.get_notification_send() if (s and s.available()) else True
            self._revert_switch(row, fallback, "Couldn’t save notification setting.")

    def _on_notif_active_toggled(self, row: Adw.SwitchRow, _pspec: Any) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        desired = row.get_active()
        if s and s.available() and s.set_notification_send_active(desired):
            self.show_toast("Updated active-screen notification setting.")
        else:
            fallback = s.get_notification_send_active() if (s and s.available()) else True
            self._revert_switch(row, fallback, "Couldn’t save notification setting.")

    def _on_app_filter_toggled(self, app_name: str, enabled: bool) -> None:
        if self._syncing:
            return
        s = self._current_settings()
        if s and s.available() and s.set_notification_app_enabled(app_name, enabled):
            self.show_toast(f"Updated notification rule for {app_name}.")
        else:
            row = self._app_filter_map.get(app_name)
            if row is not None:
                apps = s.get_notification_applications() if (s and s.available()) else {}
                info = apps.get(app_name) if isinstance(apps.get(app_name), dict) else {}
                self._revert_switch(row, bool(info.get("enabled", True)), "Couldn’t save app filter setting.")
            else:
                self.show_toast("Couldn’t save app filter setting.")

    def _on_browse_gallery(self, *_args: Any) -> None:
        self._browse_gallery(root_only=False)

    def _browse_gallery(self, root_only: bool = False) -> None:
        self.gallery.browse_gallery(self._on_gallery_done, root_only=root_only)
        self._refresh_ui()

    def _on_gallery_done(self, ok: bool, msg: str) -> None:
        self.show_toast(msg)
        self._refresh_ui()

    def _on_unmount_clicked(self, *_args: Any) -> None:
        self.gallery.unmount(lambda ok, msg: (self.show_toast(msg), self._refresh_ui()))

    def _on_quick_share(self, *_args: Any) -> None:
        ok, msg = launch_quick_share(spawner=self._packet_spawner)
        self.show_toast(msg if ok or msg else "Failed to launch Packet.")


class PhoneApplication(Adw.Application):
    """Single-instance GTK4/libadwaita launcher for the S26 Ultra companion."""

    def __init__(
        self,
        non_unique: bool = False,
        target_override: str | None = None,
        initial_page: str = "overview",
        window_kwargs: dict[str, Any] | None = None,
    ) -> None:
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        if non_unique:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        self._target_override = target_override
        self._initial_page = normalize_page_name(initial_page)
        self._window_kwargs = dict(window_kwargs or {})
        self.window: PhoneWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = PhoneWindow(
                self,
                target_override=self._target_override,
                **self._window_kwargs,
            )
        self.window.select_page(self._initial_page)
        self.window.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = command_line.get_arguments()[1:]
        parser = build_arg_parser()
        try:
            opts = parser.parse_args(argv)
        except SystemExit as exc:
            return int(exc.code or 0)
        if opts.version:
            command_line.print_literal(f"Galaxy S26 Ultra Companion {APP_VERSION}\n")
            return 0
        if opts.page:
            self._initial_page = normalize_page_name(opts.page)
        if opts.device:
            self._target_override = opts.device
        self.activate()
        return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phone.py",
        description="Galaxy S26 Ultra companion powered by Zorin Connect 74.",
    )
    parser.add_argument(
        "-p",
        "--page",
        choices=sorted(PAGE_ALIASES.keys()),
        default="overview",
        help="Initial view to open (overview or setup).",
    )
    parser.add_argument(
        "-d",
        "--device",
        default=None,
        help="Optional paired device ID or exact name override (defaults strictly to paired S26 Ultra).",
    )
    parser.add_argument(
        "--non-unique",
        action="store_true",
        help="Run a separate non-unique instance (useful for isolated tests).",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="store_true",
        help="Print version and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    parser = build_arg_parser()
    # Pre-check --non-unique / --version before Gio registration
    pre, _unknown = parser.parse_known_args(args)
    if pre.version:
        print(f"Galaxy S26 Ultra Companion {APP_VERSION}")
        return 0
    app = PhoneApplication(
        non_unique=pre.non_unique,
        target_override=pre.device,
        initial_page=pre.page,
    )
    return app.run([sys.argv[0], *args])


if __name__ == "__main__":
    raise SystemExit(main())
