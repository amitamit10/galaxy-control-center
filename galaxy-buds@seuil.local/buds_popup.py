#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Connection card for the one-session AppIndicator. The Shell extension draws its own."""
import json
import os
from pathlib import Path
import signal
import sys

import gi
from gi.repository import Gio, GLib

ICON = Path(__file__).with_name("icons") / "buds-symbolic.svg"
PARTS = (("left", "Left", 16), ("right", "Right", 4), ("case", "Case", 1))
STYLE = b"""
window { background: transparent; }
#card { background: linear-gradient(#303748, #171b25); border-radius: 31px;
        border: 1px solid rgba(219,232,255,.17); padding: 20px; }
label { color: #f5f7ff; font-size: 19px; font-weight: bold; }
#detail { color: #c5cfdf; font-size: 12px; font-weight: normal; }
#level { background: rgba(207,222,255,.09); border-radius: 18px; padding: 8px 0; }
#level label { font-size: 16px; }
#level #detail { font-size: 11px; }
#level .charge { color: #67dfb0; }
#level .low { color: #fa8768; }
#check { background: #4787ff; border-radius: 16px; color: white; padding: 4px; }
"""
LIGHT_STYLE = b"""
window { background: transparent; }
#card { background: linear-gradient(#f8f9fc, #eceff5); border-radius: 31px;
        border: 1px solid rgba(27,31,36,.12); padding: 20px; }
label { color: #1b1f24; font-size: 19px; font-weight: bold; }
#detail { color: #525a66; font-size: 12px; font-weight: normal; }
#level { background: rgba(27,31,36,.06); border-radius: 18px; padding: 8px 0; }
#level label { font-size: 16px; }
#level #detail { font-size: 11px; }
#level .charge { color: #157353; }
#level .low { color: #ba381c; }
#check { background: #2563c9; border-radius: 16px; color: white; padding: 4px; }
"""


def _safe_setting(schema_id, key):
    try:
        source_fn = getattr(Gio, "SettingsSchemaSource", None)
        if source_fn is None:
            return ""
        source = source_fn.get_default()
        schema = source.lookup(schema_id, True) if source is not None else None
        if schema is None or not schema.has_key(key):
            return ""
        value = Gio.Settings.new(schema_id).get_string(key)
        return value.strip() if isinstance(value, str) else ""
    except (GLib.Error, TypeError, AttributeError, ValueError):
        return ""


def _popup_style():
    user_theme = _safe_setting("org.gnome.shell.extensions.user-theme", "name")
    if user_theme.lower().endswith("-light"):
        return LIGHT_STYLE
    if user_theme.lower().endswith("-dark"):
        return STYLE
    scheme = _safe_setting("org.gnome.desktop.interface", "color-scheme")
    return LIGHT_STYLE if scheme.lower() == "prefer-light" else STYLE


def _art_path():
    get_dir = getattr(GLib, "get_user_data_dir", None)
    if callable(get_dir):
        data_dir = get_dir()
        if isinstance(data_dir, (str, os.PathLike)):
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import device_art
            return device_art.picture("buds", data_dir)
    return None


def _load_art(GdkPixbuf, scale):
    """The user's picture, or None."""
    path = _art_path()
    try:
        return path and GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 184 * scale, 92 * scale, True)
    except (GLib.Error, OSError):
        return None


def _percent(value):
    return value if type(value) is int and 0 <= value <= 100 else None


def readings(state):
    if not isinstance(state, dict) or state.get("connected") is False:
        return
    left = _percent(state.get("left"))
    right = _percent(state.get("right"))
    case = _percent(state.get("case"))
    single = _percent(state.get("budsBattery"))
    charging_mask = state.get("charging")
    charging_mask = charging_mask if type(charging_mask) is int and charging_mask >= 0 else 0

    def entry(label, value, bit):
        if value is None:
            return label, "—", ""
        charging = bool(charging_mask & bit)
        text = ("ϟ " if charging else "") + f"{value}%"
        return label, text, "charge" if charging else "low" if value <= 15 else ""

    if left is not None or right is not None:
        yield entry("Left", left, 16)
        yield entry("Right", right, 4)
        if case is not None:
            yield entry("Case", case, 1)
    elif single is not None:
        yield "Buds", f"{single}%", "low" if single <= 15 else ""
        if case is not None:
            yield entry("Case", case, 1)
    elif case is not None:
        yield entry("Case", case, 1)


def banner(state):
    """Portable fallback when there is no Xwayland display for a non-focusable card."""
    body = "  ·  ".join(f"{name} {value}" for name, value, _ in readings(state) if value != "—")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                  "org.freedesktop.Notifications", "Notify",
                  GLib.Variant("(susssasa{sv}i)", ("Galaxy Buds4 Pro", 0, ICON.as_uri(),
                      "Galaxy Buds4 Pro connected", body, [],
                      {"transient": GLib.Variant("b", True),
                       "suppress-sound": GLib.Variant("b", True)}, 4000)),
                  None, Gio.DBusCallFlags.NONE, 1500, None)


def show(state):
    # Hard stop: whatever the display or notification service does, never linger.
    signal.alarm(12)
    if not Gio.Settings.new("org.gnome.desktop.notifications").get_boolean("show-banners"):
        return
    if not os.getenv("DISPLAY"):
        return banner(state)
    # A GTK 3 popup under native Wayland needs a parent. During this first
    # session use a noninteractive Xwayland surface, never a focusable window.
    os.environ["GDK_BACKEND"] = "x11"
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    import cairo
    from gi.repository import Gdk, GdkPixbuf, Gtk
    display = Gdk.Display.get_default()
    if display is None:
        return banner(state)
    win = Gtk.Window(type=Gtk.WindowType.POPUP, title="Galaxy Buds4 Pro")
    screen = win.get_screen()
    if screen.get_rgba_visual():
        win.set_visual(screen.get_rgba_visual())
    win.set_accept_focus(False)
    win.set_focus_on_map(False)
    win.set_skip_taskbar_hint(True)
    win.set_resizable(False)
    css = Gtk.CssProvider()
    css.load_from_data(_popup_style())
    Gtk.StyleContext.add_provider_for_screen(screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    vertical = Gtk.Orientation.VERTICAL
    card = Gtk.Box(name="card", orientation=vertical, spacing=6)
    card.set_size_request(348, -1)
    win.add(card)
    head = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER)
    check = Gtk.Image.new_from_icon_name("object-select-symbolic", Gtk.IconSize.MENU)
    check.set_name("check")
    head.add(check)
    head.add(Gtk.Label(label="Galaxy Buds4 Pro"))
    card.add(head)
    card.add(Gtk.Label(name="detail", label="Connected to this laptop"))
    scale = win.get_scale_factor()
    art = _load_art(GdkPixbuf, scale)
    if art:
        card.add(Gtk.Image.new_from_surface(Gdk.cairo_surface_create_from_pixbuf(art, scale, None)))
    items = list(readings(state))
    if items:
        row = Gtk.Box(spacing=8, homogeneous=True)
        if len(items) < 3:
            row.set_halign(Gtk.Align.CENTER)
        for name, text, style in items:
            cell = Gtk.Box(name="level", orientation=vertical, spacing=1)
            if len(items) < 3:
                cell.set_size_request(118 if len(items) == 1 else 98, -1)
            level = Gtk.Label(label=text)
            if style:
                level.get_style_context().add_class(style)
            cell.add(level)
            cell.add(Gtk.Label(name="detail", label=name))
            cell.get_accessible().set_name(f"{name} {text}")
            row.pack_start(cell, True, True, 0)
        card.add(row)
    summary = ", ".join(f"{name} {text}" for name, text, _ in items)
    card.get_accessible().set_name(
        f"Galaxy Buds4 Pro, Connected to this laptop{', ' + summary if summary else ''}")
    card.show_all()
    win.realize()
    win.input_shape_combine_region(cairo.Region())
    monitor = display.get_primary_monitor() or (
        display.get_monitor(0) if display.get_n_monitors() > 0 else None
    )
    if monitor is None:
        win.destroy()
        return
    area = monitor.get_workarea()
    size = card.get_preferred_size().natural_size
    win.move(area.x + (area.width - size.width) // 2, area.y + area.height - size.height - 32)
    win.show()
    GLib.timeout_add(4000, Gtk.main_quit)
    Gtk.main()
    win.destroy()


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        return 2
    try:
        state = json.loads(args[0])
    except ValueError:
        return 2
    if not isinstance(state, dict):
        return 2
    show(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
