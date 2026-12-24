# SPDX-License-Identifier: GPL-3.0-or-later
"""Zorin Connect 74 D-Bus, GSettings, SFTP gallery, live messaging, and Packet helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
import threading
from typing import Any, Callable
from urllib.parse import urlparse

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

ZORIN_BUS = "org.gnome.Shell.Extensions.ZorinConnect"
ZORIN_PATH = "/org/gnome/Shell/Extensions/ZorinConnect"
DEVICE_PATH_PREFIX = f"{ZORIN_PATH}/Device/"
DEVICE_IFACE = f"{ZORIN_BUS}.Device"
OBJECT_MANAGER_IFACE = "org.freedesktop.DBus.ObjectManager"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
ACTIONS_IFACE = "org.gtk.Actions"
APP_IFACE = "org.freedesktop.Application"

GSCHEMA_DIR = "/usr/share/glib-2.0/schemas"
DEVICE_SCHEMA_ID = "org.gnome.Shell.Extensions.ZorinConnect.Device"
PLUGIN_SCHEMA_IDS = {
    "clipboard": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Clipboard",
    "telephony": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Telephony",
    "sftp": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.SFTP",
    "notification": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Notification",
    "mousepad": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Mousepad",
    "sms": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.SMS",
    "share": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Share",
    "battery": "org.gnome.Shell.Extensions.ZorinConnect.Plugin.Battery",
}

FLATPAK_BIN = "/usr/bin/flatpak"
PACKET_APP_ID = "io.github.nozwock.Packet"
PACKET_CMD = [FLATPAK_BIN, "run", PACKET_APP_ID]

S26_ULTRA_RE = re.compile(r"\bs26\s*ultra\b", re.IGNORECASE)
PHONE_TYPES = {"phone", "smartphone", ""}
SFTP_PORT_MIN = 1739
SFTP_PORT_MAX = 1764


@dataclass(frozen=True)
class ActionState:
    """State of a single org.gtk.Actions entry on a Zorin Connect device."""

    enabled: bool = False
    parameter_type: str = ""
    state: Any = None


@dataclass(frozen=True)
class BatteryStatus:
    """Decoded state of the Zorin Connect `battery` GAction `(bsii)`."""

    charging: bool = False
    icon_name: str = "battery-missing-symbolic"
    level: int = -1
    time_seconds: int = 0

    @property
    def summary(self) -> str:
        if self.level < 0:
            return "Battery unknown"
        if self.level == 100 and self.charging:
            return "100% · Charged"
        if self.time_seconds > 0:
            hours, rem = divmod(self.time_seconds // 60, 60)
            verb = "until full" if self.charging else "left"
            return f"{self.level}% · {hours}:{rem:02d} {verb}"
        return f"{self.level}% · {'Charging' if self.charging else 'On battery'}"

    @property
    def time_text(self) -> str:
        """How long it lasts, or takes to fill, in the words of the top bar menu."""
        if self.level < 0:
            return ""
        if self.charging and self.level == 100:
            return "Fully charged"
        if self.time_seconds <= 0:
            return "Charging" if self.charging else "Low battery" if self.level <= 15 else "On battery"
        minutes = max(5, round(self.time_seconds / 300) * 5)
        hours, rest = divmod(minutes, 60)
        rest = rest // 10 * 10
        text = (f"{minutes} min" if not hours else f"{round(hours / 24)} days" if hours >= 48
                else f"{hours} h {rest} min" if hours < 10 and rest else f"{hours} h")
        return f"Full in about {text}" if self.charging else f"About {text} left"


@dataclass(frozen=True)
class ConnectivityStatus:
    """Decoded state of `connectivityReport` GAction `(ssis)`."""

    network_type: str = ""
    network_icon: str = "network-cellular-symbolic"
    signal_strength: int = -1
    signal_icon: str = "network-cellular-offline-symbolic"

    @property
    def summary(self) -> str:
        if self.signal_strength < 0:
            return self.network_type or "No cellular data"
        bars = f"{self.signal_strength}/4"
        return f"{self.network_type} ({bars})" if self.network_type else f"Signal {bars}"


@dataclass
class ZorinDeviceState:
    """Snapshot of a Zorin Connect device exported on D-Bus."""

    object_path: str
    device_id: str
    name: str
    paired: bool = False
    connected: bool = False
    device_type: str = "smartphone"
    icon_name: str = "smartphone-symbolic"
    actions: dict[str, ActionState] = field(default_factory=dict)
    actions_loaded: bool = True

    @property
    def battery(self) -> BatteryStatus:
        action = self.actions.get("battery")
        if action and isinstance(action.state, (list, tuple)) and len(action.state) >= 4:
            charging, icon_name, level, secs = action.state[:4]
            try:
                return BatteryStatus(bool(charging), str(icon_name), int(level), int(secs))
            except (TypeError, ValueError):
                return BatteryStatus()
        return BatteryStatus()

    @property
    def connectivity(self) -> ConnectivityStatus:
        action = self.actions.get("connectivityReport")
        if action and isinstance(action.state, (list, tuple)) and len(action.state) >= 4:
            net_type, net_icon, strength, sig_icon = action.state[:4]
            try:
                return ConnectivityStatus(str(net_type), str(net_icon), int(strength), str(sig_icon))
            except (TypeError, ValueError):
                return ConnectivityStatus()
        return ConnectivityStatus()

    def action_enabled(self, name: str) -> bool:
        action = self.actions.get(name)
        return bool(action and action.enabled)


@dataclass(frozen=True)
class DeviceSelection:
    """Result of strictly selecting the paired S26 Ultra device."""

    device: ZorinDeviceState | None
    status: str  # ready, offline, service_offline, not_paired, not_found, invalid_override
    message: str


@dataclass(frozen=True)
class PermissionCheck:
    """Readiness item for a Zorin Connect or Quick Share capability."""

    key: str
    title: str
    status: str  # ready, warning, missing, offline
    summary: str
    fix_steps: str


def sanitize_device_id(device_id: str) -> str:
    """Match Zorin Connect's D-Bus object path sanitization (`id.replace(/\\W+/g, '_')`)."""
    return re.sub(r"\W+", "_", device_id)


def safe_device_symlink_name(name: str) -> str:
    """Match Zorin Connect SFTPPlugin._addSymlink() filename sanitization."""
    safe = name.replace("/", "\u2215")
    if safe == ".":
        return "\u00b7"
    if safe == "..":
        return "\u00b7\u00b7"
    return safe


def is_s26_ultra_device(dev: ZorinDeviceState) -> bool:
    """Return True if the device represents a Samsung Galaxy S26 Ultra phone."""
    dtype = (dev.device_type or "").strip().lower()
    if dtype not in PHONE_TYPES:
        return False
    return bool(S26_ULTRA_RE.search(dev.name or ""))


def select_s26_ultra(
    devices: list[ZorinDeviceState],
    service_active: bool = True,
    target_override: str | None = None,
) -> DeviceSelection:
    """Strictly select the paired S26 Ultra device; never fall back to an arbitrary device."""
    if not service_active:
        return DeviceSelection(
            device=None,
            status="service_offline",
            message="Zorin Connect is offline.",
        )

    matches = [d for d in devices if is_s26_ultra_device(d)]
    if target_override:
        needle = target_override.strip()
        matches = [d for d in matches if d.device_id == needle or d.name.casefold() == needle.casefold()]
    paired = [d for d in matches if d.paired]
    if len(paired) > 1:
        return DeviceSelection(None, "invalid_override", "More than one S26 Ultra is paired. Choose a unique device name in Zorin Connect.")
    if not paired:
        if matches:
            return DeviceSelection(None, "not_paired", "Pair your Galaxy S26 Ultra in Zorin Connect.")
        return DeviceSelection(None, "not_found", "No paired Galaxy S26 Ultra found in Zorin Connect.")
    device = paired[0]
    if device.connected:
        return DeviceSelection(device, "ready", "Connected")
    return DeviceSelection(device, "offline", "Bring both devices onto the same Wi-Fi and open Zorin Connect on the phone.")


def _load_schema_source() -> Gio.SettingsSchemaSource | None:
    default_src = Gio.SettingsSchemaSource.get_default()
    if default_src and default_src.lookup(DEVICE_SCHEMA_ID, True):
        return default_src
    if os.path.isdir(GSCHEMA_DIR):
        try:
            return Gio.SettingsSchemaSource.new_from_directory(GSCHEMA_DIR, default_src, False)
        except GLib.Error:
            return default_src
    return default_src


class DeviceSettings:
    """Safe wrapper over Zorin Connect GSettings for a specific device ID.

    Only mutates settings when explicit setter methods are called by user actions.
    """

    def __init__(
        self,
        device_id: str,
        backend: Gio.SettingsBackend | None = None,
        schema_source: Gio.SettingsSchemaSource | None = None,
    ) -> None:
        if not device_id or not re.fullmatch(r"[A-Za-z0-9_-]+", device_id):
            raise ValueError("Invalid Zorin Connect device")
        self.device_id = device_id
        self.base_path = f"/org/gnome/shell/extensions/zorin-connect/device/{device_id}/"
        self._backend = backend
        self._schema_source = schema_source if schema_source is not None else _load_schema_source()
        self._cache: dict[str, Gio.Settings] = {}
        self._signal_ids: list[tuple[Gio.Settings, int]] = []
        self._on_changed: Callable[[], None] | None = None

    def _get_settings(self, schema_id: str, path: str) -> Gio.Settings | None:
        key = f"{schema_id}:{path}"
        if key in self._cache:
            return self._cache[key]
        if self._schema_source is None:
            return None
        schema = self._schema_source.lookup(schema_id, True)
        if schema is None:
            return None
        try:
            settings = Gio.Settings.new_full(schema, self._backend, path)
        except GLib.Error:
            return None
        self._cache[key] = settings
        if self._on_changed is not None:
            sid = settings.connect("changed", lambda *_args: self._emit_changed())
            self._signal_ids.append((settings, sid))
        return settings

    def _emit_changed(self) -> None:
        if self._on_changed is not None:
            self._on_changed()

    def connect_changed(self, callback: Callable[[], None]) -> None:
        """Watch Zorin Connect device and plugin GSettings for external changes."""
        self.disconnect_all()
        self._on_changed = callback
        # Prime watched schemas so external changes trigger immediate sync.
        watched = [self.device]
        for name in ("clipboard", "telephony", "sftp", "notification", "battery"):
            watched.append(self.plugin(name))
        for settings in watched:
            if settings is None:
                continue
            if any(s is settings for s, _sid in self._signal_ids):
                continue
            sid = settings.connect("changed", lambda *_args: self._emit_changed())
            self._signal_ids.append((settings, sid))

    def disconnect_all(self) -> None:
        self._on_changed = None
        for settings, sid in self._signal_ids:
            settings.disconnect(sid)
        self._signal_ids.clear()

    @property
    def device(self) -> Gio.Settings | None:
        return self._get_settings(DEVICE_SCHEMA_ID, self.base_path)

    def plugin(self, name: str) -> Gio.Settings | None:
        schema_id = PLUGIN_SCHEMA_IDS.get(name)
        if not schema_id:
            return None
        return self._get_settings(schema_id, f"{self.base_path}plugin/{name}/")

    def available(self) -> bool:
        return self.device is not None

    # Device metadata (read-only unless user explicitly enables a plugin)
    def supported_plugins(self) -> list[str]:
        s = self.device
        return list(s.get_strv("supported-plugins")) if s else []

    def disabled_plugins(self) -> list[str]:
        s = self.device
        return list(s.get_strv("disabled-plugins")) if s else []

    def is_plugin_enabled(self, name: str) -> bool:
        return name in self.supported_plugins() and name not in self.disabled_plugins()

    def enable_plugin(self, name: str) -> bool:
        s = self.device
        if not s:
            return False
        disabled = list(s.get_strv("disabled-plugins"))
        if name in disabled:
            disabled = [item for item in disabled if item != name]
            return bool(s.set_strv("disabled-plugins", disabled))
        return True

    def incoming_capabilities(self) -> set[str]:
        s = self.device
        return set(s.get_strv("incoming-capabilities")) if s else set()

    def outgoing_capabilities(self) -> set[str]:
        s = self.device
        return set(s.get_strv("outgoing-capabilities")) if s else set()

    def last_connection(self) -> str:
        s = self.device
        return s.get_string("last-connection") if s else ""

    def connection_host(self) -> str | None:
        uri = self.last_connection()
        if not uri or "://" not in uri:
            return None
        try:
            parsed = urlparse(uri)
            return parsed.hostname
        except ValueError:
            return None

    def connection_scheme(self) -> str:
        uri = self.last_connection()
        return uri.split("://", 1)[0].lower() if "://" in uri else ""

    # Clipboard settings
    def get_clipboard_send(self) -> bool:
        s = self.plugin("clipboard")
        return bool(s.get_boolean("send-content")) if s else False

    def set_clipboard_send(self, enabled: bool) -> bool:
        s = self.plugin("clipboard")
        if not s:
            return False
        return s.set_boolean("send-content", bool(enabled))

    def get_clipboard_receive(self) -> bool:
        s = self.plugin("clipboard")
        return bool(s.get_boolean("receive-content")) if s else True

    def set_clipboard_receive(self, enabled: bool) -> bool:
        s = self.plugin("clipboard")
        if not s:
            return False
        return s.set_boolean("receive-content", bool(enabled))

    # Telephony settings
    def get_telephony_state(self) -> dict[str, Any]:
        s = self.plugin("telephony")
        if not s:
            return {
                "ringing_pause": False,
                "ringing_volume": "lower",
                "talking_pause": True,
                "talking_volume": "mute",
                "talking_microphone": True,
            }
        return {
            "ringing_pause": bool(s.get_boolean("ringing-pause")),
            "ringing_volume": str(s.get_string("ringing-volume")),
            "talking_pause": bool(s.get_boolean("talking-pause")),
            "talking_volume": str(s.get_string("talking-volume")),
            "talking_microphone": bool(s.get_boolean("talking-microphone")),
        }

    def set_telephony_key(self, key: str, value: Any) -> bool:
        s = self.plugin("telephony")
        if not s:
            return False
        if key in ("ringing-pause", "talking-pause", "talking-microphone"):
            return s.set_boolean(key, bool(value))
        if key in ("ringing-volume", "talking-volume"):
            if value not in ("nothing", "restore", "lower", "mute"):
                raise ValueError(f"Unsupported telephony volume mode: {value}")
            return s.set_string(key, str(value))
        raise KeyError(f"Unknown telephony key: {key}")

    # Simple on/off settings of a plugin
    def get_switch(self, plugin: str, key: str) -> bool | None:
        s = self.plugin(plugin)
        return s.get_boolean(key) if s and s.props.settings_schema.has_key(key) else None

    def set_switch(self, plugin: str, key: str, on: bool) -> bool:
        s = self.plugin(plugin)
        return bool(s and s.props.settings_schema.has_key(key) and s.set_boolean(key, on))

    # SFTP settings
    def get_sftp_automount(self) -> bool:
        s = self.plugin("sftp")
        return bool(s.get_boolean("automount")) if s else True

    def set_sftp_automount(self, enabled: bool) -> bool:
        s = self.plugin("sftp")
        if not s:
            return False
        return s.set_boolean("automount", bool(enabled))

    # Notification settings
    def get_notification_send(self) -> bool:
        s = self.plugin("notification")
        return bool(s.get_boolean("send-notifications")) if s else True

    def set_notification_send(self, enabled: bool) -> bool:
        s = self.plugin("notification")
        if not s:
            return False
        return s.set_boolean("send-notifications", bool(enabled))

    def get_notification_send_active(self) -> bool:
        s = self.plugin("notification")
        return bool(s.get_boolean("send-active")) if s else True

    def set_notification_send_active(self, enabled: bool) -> bool:
        s = self.plugin("notification")
        if not s:
            return False
        return s.set_boolean("send-active", bool(enabled))

    def get_notification_applications(self) -> dict[str, dict[str, Any]]:
        s = self.plugin("notification")
        if not s:
            return {}
        try:
            data = json.loads(s.get_string("applications") or "{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def set_notification_app_enabled(self, app_name: str, enabled: bool) -> bool:
        s = self.plugin("notification")
        if not s:
            return False
        apps = self.get_notification_applications()
        entry = dict(apps.get(app_name) or {"iconName": "system-run-symbolic"})
        entry["enabled"] = bool(enabled)
        apps[app_name] = entry
        return bool(s.set_string("applications", json.dumps(apps)))


def is_packet_installed(data_dirs: list[Path] | None = None) -> bool:
    """Check whether Flatpak Packet (Android Quick Share) appears installed locally."""
    if not os.path.exists(FLATPAK_BIN):
        return False
    dirs = data_dirs
    if dirs is None:
        user_flatpak = os.environ.get("FLATPAK_USER_DIR")
        dirs = [
            Path("/var/lib/flatpak"),
            Path(user_flatpak) if user_flatpak else (Path(GLib.get_user_data_dir()) / "flatpak"),
        ]
    return any((base / "app" / PACKET_APP_ID).exists() for base in dirs)


def launch_quick_share(
    file_uris: list[str] | None = None,
    spawner: Callable[[list[str]], Any] | None = None,
) -> tuple[bool, str]:
    """Launch `/usr/bin/flatpak run io.github.nozwock.Packet` on explicit user click."""
    argv = list(PACKET_CMD)
    if file_uris:
        argv.extend(file_uris)

    if spawner is not None:
        try:
            spawner(argv)
            return True, "Opening Quick Share in Packet…"
        except OSError as exc:
            return False, f"Could not launch Packet: {exc}"

    if not os.path.exists(FLATPAK_BIN):
        return (
            False,
            f"Flatpak ({FLATPAK_BIN}) is not installed. Install Flatpak and Packet (`flatpak install flathub {PACKET_APP_ID}`).",
        )

    if not is_packet_installed():
        return False, "Install Packet from Flathub to use Quick Share."
    try:
        Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDERR_SILENCE | Gio.SubprocessFlags.STDOUT_SILENCE)
    except GLib.Error as exc:
        return False, f"Could not open Packet. {exc.message}"
    return True, "Opening Quick Share in Packet…"


# Android 11+ exposes native paths. Older versions and named shares expose
# folders beneath the mount. Files shows the root if none of these are present.
PHOTO_FOLDERS = (
    "storage/emulated/0/DCIM/Camera", "DCIM/Camera", "Camera",
    "Internal storage/DCIM/Camera", "Internal shared storage/DCIM/Camera",
    "storage/emulated/0/DCIM", "DCIM", "Internal storage/DCIM",
    "Internal shared storage/DCIM", "storage/emulated/0/Pictures", "Pictures",
)


def resolve_gallery_gio(root_file: Gio.File, cancel: Gio.Cancellable | None = None) -> Gio.File | None:
    """Resolve DCIM/Camera or DCIM inside a Gio.File root (supports GVfs SFTP URIs)."""
    for rel in PHOTO_FOLDERS:
        if cancel and cancel.is_cancelled():
            return None
        child = root_file.resolve_relative_path(rel)
        try:
            info = child.query_info(
                Gio.FILE_ATTRIBUTE_STANDARD_TYPE,
                Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
                cancel,
            )
            if info.get_file_type() == Gio.FileType.DIRECTORY:
                return child
        except GLib.Error:
            if cancel and cancel.is_cancelled():
                return None
            continue
    if cancel and cancel.is_cancelled():
        return None
    try:
        root_info = root_file.query_info(
            Gio.FILE_ATTRIBUTE_STANDARD_TYPE,
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
            cancel,
        )
        if root_info.get_file_type() == Gio.FileType.DIRECTORY:
            return root_file
    except GLib.Error:
        return None
    return None


def find_existing_sftp_mount(
    device_name: str,
    host: str | None = None,
    runtime_dir: Path | None = None,
    volume_monitor: Gio.VolumeMonitor | None = None,
) -> tuple[Gio.File | None, Path | None]:
    """Locate an already-mounted SFTP root for the device via GVfs or Zorin Connect symlink."""
    rt = runtime_dir if runtime_dir is not None else Path(GLib.get_user_runtime_dir())
    norm_host = host.strip("[]") if host else None
    # Use the paired device's current host. Do not stat remote folders on startup,
    # and never match another phone's mount or a stale by-name symlink.
    if norm_host and volume_monitor is not None:
        for mount in volume_monitor.get_mounts():
            if hasattr(mount, "is_shadowed") and mount.is_shadowed():
                continue
            root = mount.get_root()
            if root is None:
                continue
            try:
                uri = urlparse(root.get_uri())
                uri_host = (uri.hostname or "").strip("[]")
                if (uri.scheme == "sftp" and uri_host == norm_host
                        and SFTP_PORT_MIN <= (uri.port or 0) <= SFTP_PORT_MAX):
                    return root, None
            except ValueError:
                continue
    by_name = rt / "zorin-connect" / "by-name" / safe_device_symlink_name(device_name)
    try:
        raw_target = by_name.readlink()
    except OSError:
        return None, None
    resolved_target = raw_target if raw_target.is_absolute() else (by_name.parent / raw_target)
    target = Path(os.path.normpath(resolved_target))
    gvfs_dir = Path(os.path.normpath(rt)) / "gvfs"
    if target.parent != gvfs_dir or not target.name.startswith("sftp:"):
        return None, None
    try:
        # Read only the local gvfs root directory entries to reject dangling/stale links
        # without issuing remote SFTP stats.
        if target.name not in os.listdir(gvfs_dir):
            return None, None
    except OSError:
        return None, None
    attrs = dict(x.split("=", 1) for x in target.name[5:].split(",") if "=" in x)
    attr_host = attrs.get("host", "").strip("[]")
    if not attr_host:
        return None, None
    if norm_host and attr_host != norm_host:
        return None, None
    if not attrs.get("port", "").isdigit() or not SFTP_PORT_MIN <= int(attrs["port"]) <= SFTP_PORT_MAX:
        return None, None
    return Gio.File.new_for_path(str(target)), target


def diagnose_permissions(
    selection: DeviceSelection,
    settings: DeviceSettings | None,
    packet_installed: bool,
) -> list[PermissionCheck]:
    """Report local capabilities. The laptop cannot verify Android permissions."""
    dev = selection.device
    packet = PermissionCheck(
        "quick_share",
        "Quick Share",
        "ready" if packet_installed else "warning",
        "Packet is installed" if packet_installed else "Install Packet from Flathub",
        "Open Quick Share here and on the phone. Keep Bluetooth on and both devices on the same Wi-Fi. "
        "Select the receiving device and compare the 4-digit code before accepting.",
    )
    if not dev or not dev.connected:
        return [
            PermissionCheck(
                "connection",
                "Zorin Connect",
                "offline",
                selection.message,
                "Open Zorin Connect on both devices over the same Wi-Fi, then tap Refresh.",
            ),
            packet,
        ]

    has_settings = bool(settings and settings.available())
    inc = settings.incoming_capabilities() if has_settings else set()
    out = settings.outgoing_capabilities() if has_settings else set()
    disabled = set(settings.disabled_plugins()) if has_settings else set()
    scheme = settings.connection_scheme() if has_settings else ""
    telephony = settings.get_telephony_state() if has_settings else {}
    actions_ready = dev.actions_loaded

    clip_disabled = "clipboard" in disabled
    clip_capable = not clip_disabled and (
        "kdeconnect.clipboard" in inc or dev.action_enabled("clipboardPush")
    )
    if clip_disabled:
        clip_status, clip_summary = "warning", "Clipboard plugin is disabled in Zorin Connect"
    elif not clip_capable:
        clip_status, clip_summary = (
            ("warning", "Checking Zorin Connect actions…")
            if not actions_ready and not has_settings
            else ("warning", "Enable Clipboard on your phone in Zorin Connect")
        )
    elif has_settings and settings.get_clipboard_send():
        clip_status, clip_summary = "ready", "Automatic sending is on"
    else:
        clip_status, clip_summary = "ready", "Manual sending"

    tel_disabled = "telephony" in disabled
    tel_capable = not tel_disabled and (
        "kdeconnect.telephony" in out or dev.action_enabled("muteCall")
    )
    call_audio_on = any((
        telephony.get("ringing_pause"),
        telephony.get("talking_pause"),
        telephony.get("talking_microphone"),
        telephony.get("ringing_volume") in ("lower", "mute"),
        telephony.get("talking_volume") in ("lower", "mute"),
    ))
    if tel_disabled:
        tel_status, tel_summary = "warning", "Telephony plugin is disabled in Zorin Connect"
    elif not tel_capable:
        tel_status, tel_summary = "warning", "Allow Phone and Call logs on the phone"
    elif not has_settings:
        tel_status, tel_summary = "warning", "Check call settings on the Phone tab"
    elif call_audio_on:
        tel_status = "ready"
        tel_summary = (
            ("Pauses media and mutes laptop audio when the phone rings"
             if telephony.get("ringing_volume") == "mute"
             else "Pauses media and lowers laptop audio when the phone rings")
            if telephony.get("ringing_pause") and telephony.get("ringing_volume") in ("lower", "mute")
            else "Adjusts laptop audio during calls"
        )
    else:
        tel_status, tel_summary = "warning", "Call audio actions are off on the Phone tab"

    sms_disabled = "sms" in disabled
    if sms_disabled:
        sms_status, sms_summary = "warning", "SMS plugin is disabled in Zorin Connect"
    elif not actions_ready:
        sms_status, sms_summary = "warning", "Checking Zorin Connect actions…"
    elif dev.action_enabled("sms"):
        sms_status, sms_summary = "ready", "Opens Zorin Connect Messaging"
    else:
        sms_status, sms_summary = "warning", "Allow SMS and Phone permissions on the phone"

    sftp_disabled = "sftp" in disabled
    if sftp_disabled:
        sftp_status, sftp_summary = "warning", "Filesystem plugin is disabled in Zorin Connect"
    elif scheme == "bluetooth":
        sftp_status, sftp_summary = "warning", "Connect over Wi-Fi to browse Files"
    elif not actions_ready:
        sftp_status, sftp_summary = "warning", "Checking Zorin Connect actions…"
    elif dev.action_enabled("mount"):
        sftp_status, sftp_summary = "ready", "Browse photos in Files"
    else:
        sftp_status, sftp_summary = "warning", "Check Wi-Fi and Filesystem access on the phone"

    notif_disabled = "notification" in disabled
    if notif_disabled:
        notif_status, notif_summary = "warning", "Notifications plugin is disabled in Zorin Connect"
    elif not has_settings:
        notif_status, notif_summary = "warning", "Zorin Connect settings unavailable"
    elif "kdeconnect.notification" in out:
        notif_status, notif_summary = "ready", "View alerts in the top bar"
    else:
        notif_status, notif_summary = "warning", "Allow Notification access on the phone"

    kb_disabled = "mousepad" in disabled
    if kb_disabled:
        kb_status, kb_summary = "warning", "Remote input plugin is disabled in Zorin Connect"
    elif not actions_ready:
        kb_status, kb_summary = "warning", "Checking Zorin Connect actions…"
    elif dev.action_enabled("keyboard"):
        kb_status, kb_summary = "ready", "Type from this laptop"
    else:
        kb_status, kb_summary = "warning", "Enable Keyboard receiver (via Android keyboard) on the phone"

    return [
        PermissionCheck(
            "clipboard",
            "Universal clipboard",
            clip_status,
            clip_summary,
            "Copy text on the laptop, then paste on your phone. To send the other way, tap Send Clipboard "
            "in the Zorin Connect notification on your phone.",
        ),
        PermissionCheck(
            "telephony",
            "Phone calls",
            tel_status,
            tel_summary,
            "Allow Phone and Call logs for Zorin Connect on the phone. Compatible players pause for calls. "
            "Zorin restores your previous volume afterward.",
        ),
        PermissionCheck(
            "sms",
            "Messages",
            sms_status,
            sms_summary,
            "Allow SMS and Phone for Zorin Connect on the phone (Messages needs both). "
            "Contacts is optional for names. "
            "Open Messages here to read and reply. RCS chats usually appear as notifications instead.",
        ),
        PermissionCheck(
            "sftp",
            "Gallery",
            sftp_status,
            sftp_summary,
            "Enable Filesystem access in Zorin Connect on the phone (older versions: Filesystem expose). "
            "Android 11+ asks for All files access "
            "to share /storage/emulated/0. Leave it off and use Quick Share for selected photos if you prefer.",
        ),
        PermissionCheck(
            "notification",
            "Phone notifications",
            notif_status,
            notif_summary,
            "Allow Notification access for Zorin Connect on the phone. Choose the apps to share. "
            "Expand a phone alert in the top bar to use Reply when supported.",
        ),
        PermissionCheck(
            "keyboard",
            "Remote keyboard",
            kb_status,
            kb_summary,
            "Enable Keyboard receiver (via Android keyboard) in Zorin Connect on the phone. "
            "On Samsung: Settings → General management → "
            "Keyboard list and default → Zorin Connect Remote Keyboard, then select it in a text field.",
        ),
        packet,
    ]


class ZorinConnectClient:
    """Live D-Bus client for Zorin Connect 74 targeting only the paired S26 Ultra."""

    def __init__(
        self,
        on_update: Callable[[], None],
        target_override: str | None = None,
        bus: Gio.DBusConnection | None = None,
        settings_backend: Gio.SettingsBackend | None = None,
        schema_source: Gio.SettingsSchemaSource | None = None,
    ) -> None:
        self._on_update = on_update
        self._target_override = target_override
        self._bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._settings_backend = settings_backend
        self._schema_source = schema_source
        self._name_owner: str | None = None
        self._devices: dict[str, ZorinDeviceState] = {}
        self._subscriptions: list[int] = []
        self._watch_id: int = 0
        self._device_settings: dict[str, DeviceSettings] = {}
        self._closed = False
        self._cancellable = Gio.Cancellable()
        self._last_snapshot: Any = None
        self._service_epoch = 0
        self._objects_seq = 0
        self._objects_error = False
        self._action_seq: dict[str, int] = {}

    def start(self) -> None:
        self._closed = False
        self._cancellable = Gio.Cancellable()
        self._subscriptions.append(
            self._bus.signal_subscribe(
                ZORIN_BUS,
                OBJECT_MANAGER_IFACE,
                "InterfacesAdded",
                ZORIN_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_interfaces_added,
            )
        )
        self._subscriptions.append(
            self._bus.signal_subscribe(
                ZORIN_BUS,
                OBJECT_MANAGER_IFACE,
                "InterfacesRemoved",
                ZORIN_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_interfaces_removed,
            )
        )
        self._subscriptions.append(
            self._bus.signal_subscribe(
                ZORIN_BUS,
                PROPS_IFACE,
                "PropertiesChanged",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_properties_changed,
            )
        )
        self._subscriptions.append(
            self._bus.signal_subscribe(
                ZORIN_BUS,
                ACTIONS_IFACE,
                "Changed",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_actions_changed,
            )
        )
        self._watch_id = Gio.bus_watch_name_on_connection(
            self._bus,
            ZORIN_BUS,
            Gio.BusNameWatcherFlags.NONE,
            self._on_service_appeared,
            self._on_service_vanished,
        )

    def stop(self) -> None:
        self._closed = True
        self._service_epoch += 1
        self._objects_seq += 1
        self._objects_error = False
        self._action_seq.clear()
        self._name_owner = None
        self._cancellable.cancel()
        if self._watch_id:
            Gio.bus_unwatch_name(self._watch_id)
            self._watch_id = 0
        for sub_id in self._subscriptions:
            self._bus.signal_unsubscribe(sub_id)
        self._subscriptions.clear()
        for settings in self._device_settings.values():
            settings.disconnect_all()
        self._device_settings.clear()
        self._devices.clear()

    @property
    def service_active(self) -> bool:
        return self._name_owner is not None

    @property
    def objects_error(self) -> bool:
        return self._objects_error

    @property
    def selection(self) -> DeviceSelection:
        return select_s26_ultra(
            list(self._devices.values()),
            service_active=self.service_active,
            target_override=self._target_override,
        )

    def _is_relevant_device(self, dev: ZorinDeviceState) -> bool:
        if not is_s26_ultra_device(dev):
            return False
        if self._target_override:
            needle = self._target_override.strip()
            return dev.device_id == needle or dev.name.casefold() == needle.casefold()
        return True

    def _state_snapshot(self) -> Any:
        sel = self.selection
        dev = sel.device
        if dev is None:
            return (self.service_active, self._objects_error, sel.status, sel.message, None)
        actions_snap = tuple(
            sorted(
                (name, act.enabled, act.parameter_type, repr(act.state))
                for name, act in dev.actions.items()
            )
        )
        return (
            self.service_active,
            self._objects_error,
            sel.status,
            sel.message,
            (
                dev.object_path,
                dev.device_id,
                dev.name,
                dev.paired,
                dev.connected,
                dev.device_type,
                dev.icon_name,
                dev.actions_loaded,
                actions_snap,
            ),
        )

    def get_settings(self, device_id: str | None = None) -> DeviceSettings | None:
        dev = self.selection.device
        target_id = device_id or (dev.device_id if dev else None)
        if not target_id:
            return None
        if target_id not in self._device_settings:
            try:
                ds = DeviceSettings(
                    target_id,
                    backend=self._settings_backend,
                    schema_source=self._schema_source,
                )
                ds.connect_changed(lambda did=target_id: self._on_settings_changed(did))
            except (ValueError, GLib.Error):
                return None
            self._device_settings[target_id] = ds
        return self._device_settings[target_id]

    def _on_settings_changed(self, device_id: str) -> None:
        if self._closed:
            return
        dev = self.selection.device
        if dev is not None and dev.device_id == device_id:
            self._emit_update(force=True)

    def _emit_update(self, force: bool = False) -> None:
        if self._closed:
            return
        snap = self._state_snapshot()
        if not force and snap == self._last_snapshot:
            return
        self._last_snapshot = snap
        self._on_update()

    def _on_service_appeared(self, _conn: Gio.DBusConnection, _name: str, owner: str) -> None:
        self._service_epoch += 1
        self._objects_seq += 1
        self._objects_error = False
        self._action_seq.clear()
        self._devices.clear()
        self._name_owner = owner
        self.refresh_objects()

    def _on_service_vanished(self, _conn: Gio.DBusConnection, _name: str) -> None:
        self._service_epoch += 1
        self._objects_seq += 1
        self._objects_error = False
        self._action_seq.clear()
        self._name_owner = None
        self._devices.clear()
        self._emit_update()

    def refresh_objects(self) -> None:
        if self._closed:
            return
        if not self._name_owner:
            self._emit_update()
            return
        self._objects_seq += 1
        req_seq = self._objects_seq
        expected_epoch = self._service_epoch
        expected_owner = self._name_owner
        self._bus.call(
            ZORIN_BUS,
            ZORIN_PATH,
            OBJECT_MANAGER_IFACE,
            "GetManagedObjects",
            None,
            GLib.VariantType("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NO_AUTO_START,
            4000,
            self._cancellable,
            lambda _conn, res, e=expected_epoch, o=expected_owner, s=req_seq: self._on_managed_objects(
                res, e, o, s
            ),
        )

    def _on_managed_objects(
        self,
        res: Gio.AsyncResult,
        expected_epoch: int,
        expected_owner: str,
        req_seq: int,
    ) -> None:
        if (
            self._closed
            or self._service_epoch != expected_epoch
            or self._name_owner != expected_owner
            or self._objects_seq != req_seq
            or not self._name_owner
        ):
            return
        try:
            result = self._bus.call_finish(res)
        except GLib.Error:
            self._objects_error = True
            self._devices.clear()
            self._action_seq.clear()
            self._emit_update()
            return

        self._objects_error = False
        objects = result.unpack()[0]
        new_devices: dict[str, ZorinDeviceState] = {}
        for path, ifaces in objects.items():
            props = ifaces.get(DEVICE_IFACE)
            if props is None:
                continue
            new_devices[path] = self._device_from_props(path, props, preserve_actions=True)
        self._devices = new_devices
        for path in list(self._action_seq):
            if path not in self._devices:
                self._action_seq.pop(path, None)
        for path, dev in list(self._devices.items()):
            if self._is_relevant_device(dev) and dev.paired and dev.connected:
                self._fetch_actions(path)
        self._emit_update()

    def _device_from_props(
        self,
        path: str,
        props: dict[str, Any],
        *,
        preserve_actions: bool = False,
    ) -> ZorinDeviceState:
        device_id = str(props.get("Id") or path.rsplit("/", 1)[-1])
        name = str(props.get("Name") or "Unknown")
        paired = bool(props.get("Paired", False))
        connected = bool(props.get("Connected", False))
        device_type = str(props.get("Type") or "smartphone")
        icon_name = str(props.get("IconName") or "smartphone-symbolic")

        existing = self._devices.get(path) if preserve_actions else None
        same_connected_identity = (
            existing is not None
            and paired
            and connected
            and existing.paired
            and existing.connected
            and existing.device_id == device_id
            and existing.name == name
            and existing.device_type == device_type
        )
        actions = dict(existing.actions) if same_connected_identity else {}
        actions_loaded = existing.actions_loaded if same_connected_identity else False
        return ZorinDeviceState(
            object_path=path,
            device_id=device_id,
            name=name,
            paired=paired,
            connected=connected,
            device_type=device_type,
            icon_name=icon_name,
            actions=actions,
            actions_loaded=actions_loaded,
        )

    def _fetch_actions(self, object_path: str) -> None:
        if self._closed or not self._name_owner:
            return
        dev = self._devices.get(object_path)
        if dev is None:
            return
        req_seq = self._action_seq.get(object_path, 0) + 1
        self._action_seq[object_path] = req_seq
        expected_epoch = self._service_epoch
        expected_owner = self._name_owner
        self._bus.call(
            ZORIN_BUS,
            object_path,
            ACTIONS_IFACE,
            "DescribeAll",
            None,
            GLib.VariantType("(a{s(bgav)})"),
            Gio.DBusCallFlags.NO_AUTO_START,
            4000,
            self._cancellable,
            lambda _conn, res, p=object_path, d=dev, e=expected_epoch, o=expected_owner, s=req_seq: self._on_describe_all(
                p, d, e, o, s, res
            ),
        )

    def _on_describe_all(
        self,
        object_path: str,
        expected_dev: ZorinDeviceState,
        expected_epoch: int,
        expected_owner: str,
        req_seq: int,
        res: Gio.AsyncResult,
    ) -> None:
        if (
            self._closed
            or self._service_epoch != expected_epoch
            or self._name_owner != expected_owner
            or not self._name_owner
            or self._action_seq.get(object_path) != req_seq
        ):
            return
        dev = self._devices.get(object_path)
        if dev is not expected_dev:
            return
        try:
            variant = self._bus.call_finish(res)
        except GLib.Error:
            dev.actions = {}
            dev.actions_loaded = True
            self._emit_update()
            return
        raw_map = variant.unpack()[0]
        actions: dict[str, ActionState] = {}
        for name, desc in raw_map.items():
            enabled, param_type, state_list = desc
            state_val = state_list[0] if state_list else None
            actions[str(name)] = ActionState(
                enabled=bool(enabled),
                parameter_type=str(param_type),
                state=state_val,
            )
        dev.actions = actions
        dev.actions_loaded = True
        self._emit_update()

    def _on_interfaces_added(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        if self._closed or not self._name_owner:
            return
        obj_path, ifaces = params.unpack()
        props = ifaces.get(DEVICE_IFACE)
        if props is None:
            return
        dev = self._device_from_props(obj_path, props, preserve_actions=False)
        self._devices[obj_path] = dev
        self._action_seq[obj_path] = self._action_seq.get(obj_path, 0) + 1
        if self._is_relevant_device(dev) and dev.paired and dev.connected:
            self._fetch_actions(obj_path)
        self._emit_update()

    def _on_interfaces_removed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        if self._closed or not self._name_owner:
            return
        obj_path, ifaces = params.unpack()
        if DEVICE_IFACE in ifaces or obj_path in self._devices:
            self._devices.pop(obj_path, None)
            self._action_seq.pop(obj_path, None)
            self._emit_update()

    def _on_properties_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        obj_path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        if self._closed or not self._name_owner:
            return
        iface_name, changed, _invalid = params.unpack()
        if iface_name != DEVICE_IFACE or obj_path not in self._devices:
            return
        dev = self._devices[obj_path]
        was_relevant = self._is_relevant_device(dev)
        identity_or_link_changed = False
        if "Id" in changed and changed["Id"] and str(changed["Id"]) != dev.device_id:
            dev.device_id = str(changed["Id"])
            identity_or_link_changed = True
        if "Name" in changed and str(changed["Name"]) != dev.name:
            dev.name = str(changed["Name"])
            identity_or_link_changed = True
        if "Paired" in changed and bool(changed["Paired"]) != dev.paired:
            dev.paired = bool(changed["Paired"])
            identity_or_link_changed = True
        if "Connected" in changed and bool(changed["Connected"]) != dev.connected:
            dev.connected = bool(changed["Connected"])
            identity_or_link_changed = True
        if "Type" in changed and str(changed["Type"]) != dev.device_type:
            dev.device_type = str(changed["Type"])
            identity_or_link_changed = True
        if "IconName" in changed:
            dev.icon_name = str(changed["IconName"])
        now_relevant = self._is_relevant_device(dev)
        if identity_or_link_changed or (was_relevant != now_relevant):
            dev.actions = {}
            dev.actions_loaded = False
            self._action_seq[obj_path] = self._action_seq.get(obj_path, 0) + 1
            if now_relevant and dev.paired and dev.connected:
                self._fetch_actions(obj_path)
        self._emit_update()

    def _on_actions_changed(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        obj_path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        if self._closed or not self._name_owner:
            return
        dev = self._devices.get(obj_path)
        if dev is None or not self._is_relevant_device(dev) or not dev.paired or not dev.connected:
            return
        removed, enabled_changed, state_changed, added = params.unpack()
        for name in removed:
            dev.actions.pop(name, None)
        for name, enabled in enabled_changed.items():
            prev = dev.actions.get(name, ActionState())
            dev.actions[name] = ActionState(bool(enabled), prev.parameter_type, prev.state)
        for name, state_val in state_changed.items():
            prev = dev.actions.get(name, ActionState())
            dev.actions[name] = ActionState(prev.enabled, prev.parameter_type, state_val)
        for name, desc in added.items():
            enabled, param_type, state_list = desc
            dev.actions[name] = ActionState(
                enabled=bool(enabled),
                parameter_type=str(param_type),
                state=state_list[0] if state_list else None,
            )
        dev.actions_loaded = True
        self._emit_update()

    def activate_device_action(
        self,
        action_name: str,
        parameter: GLib.Variant | None = None,
        callback: Callable[[bool, str], None] | None = None,
    ) -> None:
        sel = self.selection
        dev = sel.device
        if dev is None or not dev.paired:
            if callback:
                callback(False, sel.message)
            return
        if not dev.connected:
            if callback:
                callback(False, f"{dev.name} is offline.")
            return
        if not dev.action_enabled(action_name):
            if callback:
                callback(False, "This phone feature is currently unavailable.")
            return

        param_list = [parameter] if parameter is not None else []
        payload = GLib.Variant("(sava{sv})", (action_name, param_list, {}))

        def _done(_conn: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
            try:
                self._bus.call_finish(res)
                if callback:
                    callback(True, "")
            except GLib.Error as exc:
                if callback:
                    callback(False, exc.message)

        self._bus.call(
            ZORIN_BUS,
            dev.object_path,
            ACTIONS_IFACE,
            "Activate",
            payload,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            5000,
            self._cancellable,
            _done,
        )

    def activate_app_action(
        self,
        action_name: str,
        parameter: GLib.Variant | None = None,
        callback: Callable[[bool, str], None] | None = None,
    ) -> None:
        param_list = [parameter] if parameter is not None else []
        flags = (
            Gio.DBusCallFlags.NONE
            if action_name == "preferences"
            else Gio.DBusCallFlags.NO_AUTO_START
        )

        def _done(_conn: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
            try:
                self._bus.call_finish(res)
                if callback:
                    callback(True, "")
            except GLib.Error as exc:
                if callback:
                    callback(False, exc.message)

        self._bus.call(
            ZORIN_BUS,
            ZORIN_PATH,
            APP_IFACE,
            "ActivateAction",
            GLib.Variant("(sava{sv})", (action_name, param_list, {})),
            None,
            flags,
            5000,
            self._cancellable,
            _done,
        )

    def start_service(self, callback: Callable[[bool, str], None] | None = None) -> None:
        def _done(_conn: Gio.DBusConnection, res: Gio.AsyncResult) -> None:
            try:
                self._bus.call_finish(res)
                if callback:
                    callback(True, "Starting Zorin Connect…")
            except GLib.Error as exc:
                if callback:
                    callback(False, f"Could not start Zorin Connect: {exc.message}")

        self._bus.call(
            ZORIN_BUS,
            ZORIN_PATH,
            APP_IFACE,
            "Activate",
            GLib.Variant("(a{sv})", ({},)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            self._cancellable,
            _done,
        )


class GalleryController:
    """On-demand SFTP gallery/DCIM mounter and opener. Never runs on startup."""

    def __init__(
        self,
        client: ZorinConnectClient,
        runtime_dir: Path | None = None,
        volume_monitor: Gio.VolumeMonitor | None = None,
        uri_opener: Callable[[str], None] | None = None,
    ) -> None:
        self.client = client
        self.runtime_dir = runtime_dir
        self._volume_monitor = volume_monitor
        self._uri_opener = uri_opener
        self._poll_id = 0
        self._mounting = False
        self._resolving = False
        self._op_id = 0
        self._requested_device_id: str | None = None
        self._active_on_done: Callable[[bool, str], None] | None = None
        self._cancel = Gio.Cancellable()
        self._mount_signal_ids: list[int] = []

    @property
    def busy(self) -> bool:
        return self._mounting or self._resolving

    @property
    def volume_monitor(self) -> Gio.VolumeMonitor:
        if self._volume_monitor is None:
            self._volume_monitor = Gio.VolumeMonitor.get()
        return self._volume_monitor

    def connect_mount_signals(self, on_change: Callable[[], None]) -> None:
        self.disconnect_mount_signals()
        vm = self.volume_monitor
        self._mount_signal_ids.append(vm.connect("mount-added", lambda *_args: on_change()))
        self._mount_signal_ids.append(vm.connect("mount-removed", lambda *_args: on_change()))

    def disconnect_mount_signals(self) -> None:
        if self._volume_monitor is None:
            self._mount_signal_ids.clear()
            return
        for sid in self._mount_signal_ids:
            self._volume_monitor.disconnect(sid)
        self._mount_signal_ids.clear()

    def close(self) -> None:
        self.cancel_pending()
        self.disconnect_mount_signals()

    def _current_mount(self) -> tuple[Gio.File | None, Path | None]:
        dev = self.client.selection.device
        if dev is None or not dev.connected:
            return None, None
        try:
            settings = self.client.get_settings(dev.device_id)
            if settings and settings.connection_scheme() == "bluetooth":
                return None, None
            host = settings.connection_host() if settings else None
            return find_existing_sftp_mount(
                dev.name,
                host=host,
                runtime_dir=self.runtime_dir,
                volume_monitor=self.volume_monitor,
            )
        except (ValueError, GLib.Error, OSError):
            return None, None

    def is_mounted(self) -> bool:
        root_file, _ = self._current_mount()
        return root_file is not None

    def cancel_pending(self) -> None:
        self._op_id += 1
        self._cancel.cancel()
        self._cancel = Gio.Cancellable()
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        self._mounting = False
        self._resolving = False
        self._requested_device_id = None
        self._active_on_done = None

    def abort_if_stale(self) -> bool:
        """Cancel any active mount/lookup if the target phone disconnected or changed."""
        if not self.busy:
            return False
        dev = self.client.selection.device
        if dev and dev.connected and dev.device_id == self._requested_device_id:
            return False
        cb = self._active_on_done
        self.cancel_pending()
        if cb is not None:
            cb(False, "The phone disconnected.")
        return True

    def _finish_op(self, op_id: int, ok: bool, msg: str, on_done: Callable[[bool, str], None]) -> None:
        if op_id != self._op_id:
            return
        self._mounting = False
        self._resolving = False
        self._requested_device_id = None
        self._active_on_done = None
        on_done(ok, msg)

    def _open_uri(
        self,
        uri: str,
        on_done: Callable[[bool, str], None],
        label: str,
        op_id: int,
        requested_id: str,
        cancel: Gio.Cancellable,
    ) -> None:
        dev = self.client.selection.device
        if not dev or not dev.connected or dev.device_id != requested_id:
            self._finish_op(op_id, False, "The phone disconnected.", on_done)
            return

        if self._uri_opener is not None:
            try:
                self._uri_opener(uri)
                self._finish_op(op_id, True, f"Opening {label} in Files…", on_done)
            except OSError as exc:
                self._finish_op(op_id, False, f"Could not open {label}: {exc}", on_done)
            return

        if dev.action_enabled("openPath"):
            self.client.activate_device_action(
                "openPath",
                GLib.Variant("s", uri),
                lambda ok, msg: self._finish_op(
                    op_id,
                    ok,
                    f"Opening {label} in Files…" if ok else f"Could not open {label}: {msg}",
                    on_done,
                ),
            )
            return

        def opened(_source, result):
            if op_id != self._op_id or cancel.is_cancelled():
                return
            try:
                Gio.AppInfo.launch_default_for_uri_finish(result)
                self._finish_op(op_id, True, f"Opening {label} in Files…", on_done)
            except GLib.Error:
                self._finish_op(op_id, False, "Couldn’t open the shared folder in Files.", on_done)

        Gio.AppInfo.launch_default_for_uri_async(uri, None, cancel, opened)

    def _resolve_and_open(
        self,
        root_file: Gio.File,
        _root_path: Path | None,
        root_only: bool,
        on_done: Callable[[bool, str], None],
        op_id: int,
        requested: str,
        cancel: Gio.Cancellable,
    ) -> None:
        # Even a directory lookup can block for seconds on a sleeping phone.
        # Keep the GTK thread responsive and drop stale results on disconnect/cancel.
        current = self.client.selection.device
        if not current or not current.connected or current.device_id != requested:
            self._finish_op(op_id, False, "The phone disconnected.", on_done)
            return

        if root_only:
            self._open_uri(root_file.get_uri(), on_done, "phone storage", op_id, requested, cancel)
            return

        self._resolving = True

        def resolved(target):
            if op_id != self._op_id or cancel.is_cancelled():
                return False
            self._resolving = False
            dev = self.client.selection.device
            if not dev or dev.device_id != requested or not dev.connected:
                self._finish_op(op_id, False, "The phone disconnected.", on_done)
            elif target is None:
                self._finish_op(op_id, False, "Couldn’t read the folder. Check Setup → Gallery.", on_done)
            else:
                label = "phone storage" if target.equal(root_file) else "photo folder"
                self._open_uri(target.get_uri(), on_done, label, op_id, requested, cancel)
            return False

        def work():
            try:
                target = resolve_gallery_gio(root_file, cancel)
            except (GLib.Error, OSError):
                target = None
            if not cancel.is_cancelled():
                GLib.idle_add(resolved, target)

        threading.Thread(target=work, daemon=True).start()

    def browse_gallery(
        self,
        on_done: Callable[[bool, str], None],
        root_only: bool = False,
        timeout_ms: int = 10000,
    ) -> None:
        sel = self.client.selection
        dev = sel.device
        if dev is None or not dev.connected:
            on_done(False, sel.message)
            return
        self.cancel_pending()
        op_id = self._op_id
        cancel = self._cancel
        requested_id = dev.device_id
        self._requested_device_id = requested_id
        self._active_on_done = on_done

        root_file, root_path = self._current_mount()
        if root_file is not None:
            self._resolve_and_open(root_file, root_path, root_only, on_done, op_id, requested_id, cancel)
            return

        if not dev.action_enabled("mount"):
            self._finish_op(
                op_id,
                False,
                "Check Wi-Fi and enable Filesystem access on the phone.",
                on_done,
            )
            return

        self._mounting = True
        deadline = time.monotonic() + (timeout_ms / 1000.0)

        def _poll() -> bool:
            if op_id != self._op_id or cancel.is_cancelled():
                self._poll_id = 0
                return GLib.SOURCE_REMOVE
            current = self.client.selection.device
            if not current or not current.connected or current.device_id != requested_id:
                self._poll_id = 0
                self._finish_op(op_id, False, "The phone disconnected.", on_done)
                return GLib.SOURCE_REMOVE
            rf, rp = self._current_mount()
            if rf is not None:
                self._mounting = False
                self._poll_id = 0
                self._resolve_and_open(rf, rp, root_only, on_done, op_id, requested_id, cancel)
                return GLib.SOURCE_REMOVE
            if time.monotonic() >= deadline:
                self._poll_id = 0
                self._finish_op(
                    op_id,
                    False,
                    "Couldn’t open the phone. See Setup → Gallery for storage permissions.",
                    on_done,
                )
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        def _on_mount_sent(ok: bool, err: str) -> None:
            if op_id != self._op_id or cancel.is_cancelled():
                return
            current = self.client.selection.device
            if not current or not current.connected or current.device_id != requested_id:
                self._finish_op(op_id, False, "The phone disconnected.", on_done)
                return
            if not ok:
                self._finish_op(op_id, False, err or "Failed to request SFTP mount.", on_done)
                return
            self._poll_id = GLib.timeout_add(200, _poll)

        self.client.activate_device_action("mount", None, _on_mount_sent)

    def unmount(self, on_done: Callable[[bool, str], None]) -> None:
        self.cancel_pending()
        self.client.activate_device_action(
            "unmount",
            None,
            lambda ok, msg: on_done(ok, "Requested storage unmount." if ok else (msg or "Unmount failed.")),
        )
