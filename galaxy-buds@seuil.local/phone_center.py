# SPDX-License-Identifier: GPL-3.0-or-later
"""Backend Galaxy Control Center state and action adapter for bridge.Controller."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from gi.repository import Gio, GLib

from phone_media import COMMANDS as MEDIA_ACTIONS, PhoneMedia
from phone_service import (
    ActionState,
    DeviceSettings,
    GalleryController,
    ZorinConnectClient,
    ZorinDeviceState,
    is_packet_installed,
    launch_quick_share,
)

RING_VOLUME_MODES = ("lower", "mute", "nothing", "restore")
VALID_STATUSES = ("ready", "offline", "unpaired", "unavailable", "ambiguous")
MAX_LINK = 2048
MAX_BATTERY_TIME = 14 * 24 * 3600
RECONNECT_SECONDS = 6
# Switches of Zorin Connect plugins: action -> plugin, setting, name in the state.
ALERTS = {
    "phoneBatteryFull": ("battery", "full-battery-notification", "batteryFull"),
    "phoneBatteryLow": ("battery", "low-battery-notification", "batteryLow"),
    "phoneLaptopAlerts": ("notification", "send-notifications", "laptopAlerts"),
}
SAMSUNG_FIND_URL = "https://smartthingsfind.samsung.com/"
CANONICAL_MOBILE_NETWORKS = {
    "5g": "5G",
    "lte": "LTE",
    "cdma": "CDMA",
    "edge": "EDGE",
    "gprs": "GPRS",
    "gsm": "GSM",
    "hspa": "HSPA",
    "umts": "UMTS",
    "cdma2000": "CDMA2000",
    "iden": "iDEN",
}

GALAXY_ACTIONS = frozenset(
    {
        "quickShare",
        "phoneMessages",
        "phoneGallery",
        "phoneKeyboard",
        "phoneClipboard",
        "phoneClipboardSend",
        "phoneClipboardReceive",
        "phoneClipboardPush",
        "phoneShare",
        "phoneUnmount",
        "phoneCallPause",
        "phoneRingVolume",
        "phoneTalkPause",
        "phoneTalkVolume",
        "phoneTalkMic",
        "findWeb",
        "phoneRing",
        "phoneLink",
        "phoneFiles",
        "phoneReconnect",
    }
) | set(ALERTS) | set(MEDIA_ACTIONS)

_STATUS_MAP = {
    "ready": "ready",
    "offline": "offline",
    "not_paired": "unpaired",
    "not_found": "unpaired",
    "invalid_override": "ambiguous",
    "service_offline": "unavailable",
}

_SAFE_MESSAGES = frozenset(
    {
        "The phone disconnected.",
        "Check Wi-Fi and enable Filesystem access on the phone.",
        "Couldn’t read the folder. Check Setup → Gallery.",
        "Couldn’t open the phone. See Setup → Gallery for storage permissions.",
        "Couldn’t open the shared folder in Files.",
        "Install Packet from Flathub to use Quick Share.",
    }
)


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _decode_battery(
    dev: ZorinDeviceState,
    disabled: set[str],
    supported: set[str],
) -> tuple[int | None, bool]:
    """Decode validated battery level (0..100) and charging flag, or (None, False)."""
    if "battery" in disabled or (supported and "battery" not in supported):
        return None, False
    action: ActionState | None = dev.actions.get("battery")
    if action is None or not action.enabled:
        return None, False
    if action.parameter_type not in ("", "(bsii)"):
        return None, False
    if not isinstance(action.state, (list, tuple)) or len(action.state) < 4:
        return None, False
    raw_charging, _icon, raw_level, _secs = action.state[:4]
    if type(raw_charging) is not bool or not _is_strict_int(raw_level):
        return None, False
    if not (0 <= raw_level <= 100):
        return None, False
    return raw_level, raw_charging


def _decode_battery_time(dev: ZorinDeviceState) -> int | None:
    """Zorin's estimate until empty or full, in 5 minute steps; None when there is none."""
    seconds = dev.actions["battery"].state[3]
    if not _is_strict_int(seconds) or not 0 < seconds <= MAX_BATTERY_TIME:
        return None
    return max(300, round(seconds / 300) * 300)


def safe_link(value: Any) -> str | None:
    """`value` if it is one plain web address, else None."""
    if type(value) is not str or not 0 < len(value) <= MAX_LINK or any(c.isspace() or not c.isprintable() for c in value):
        return None
    try:
        uri = GLib.Uri.parse(value, GLib.UriFlags.NONE)
    except GLib.Error:
        return None
    return value if uri.get_scheme() in ("http", "https") and uri.get_host() else None


def _decode_connectivity(
    dev: ZorinDeviceState,
    disabled: set[str],
    supported: set[str],
) -> tuple[str, int | None]:
    """Decode validated mobile network token and signal bars (0..4), or ('', None)."""
    if "connectivity_report" in disabled or (supported and "connectivity_report" not in supported):
        return "", None
    action: ActionState | None = dev.actions.get("connectivityReport")
    if action is None or not action.enabled:
        return "", None
    if action.parameter_type not in ("", "(ssis)"):
        return "", None
    if not isinstance(action.state, (list, tuple)) or len(action.state) < 4:
        return "", None
    raw_net, _net_icon, raw_sig, _sig_icon = action.state[:4]
    if not _is_strict_int(raw_sig) or not (0 <= raw_sig <= 4):
        return "", None
    if not isinstance(raw_net, str):
        return "", None
    if raw_net == "" or raw_net.lower() == "unknown":
        return "", raw_sig
    canonical = CANONICAL_MOBILE_NETWORKS.get(raw_net.lower())
    if canonical is None:
        return "", None
    return canonical, raw_sig


def _safe_error(message: str, fallback: str) -> str:
    if message in _SAFE_MESSAGES:
        return message
    if message.startswith("Flatpak (") and "Packet" in message:
        return "Install Flatpak and Packet to use Quick Share."
    return fallback


class PhoneCenter:
    """Manages Zorin Connect phone telemetry, settings, and actions for bridge.Controller."""

    def __init__(
        self,
        on_update: Callable[[], None],
        on_error: Callable[[str], None],
        *,
        client: ZorinConnectClient | None = None,
        gallery: GalleryController | None = None,
        target_override: str | None = None,
        bus: Gio.DBusConnection | None = None,
        settings_backend: Gio.SettingsBackend | None = None,
        schema_source: Gio.SettingsSchemaSource | None = None,
        runtime_dir: Path | None = None,
        volume_monitor: Gio.VolumeMonitor | None = None,
        uri_opener: Callable[[str], None] | None = None,
        packet_spawner: Callable[[list[str]], Any] | None = None,
        packet_installed: bool | None = None,
        packet_dirs: list[Path] | None = None,
        find_web_opener: Callable[[str, Callable[[bool], None]], None] | None = None,
        media: PhoneMedia | None = None,
    ) -> None:
        self._on_update = on_update
        self._on_error = on_error
        self._packet_spawner = packet_spawner
        self._packet_installed_override = packet_installed
        self._packet_dirs = packet_dirs
        self._packet_installed = self._read_packet_available()
        self._find_web_opener = find_web_opener
        self._cancellable = Gio.Cancellable()
        self._closed = False
        self._started = False
        self._mount_signals_connected = False
        self._has_injected_vm = volume_monitor is not None
        self._sent = ""
        self._sent_count = 0
        self._reconnect_timer = 0
        # A stand-in client brings its own media, so tests never look at the real session.
        self._media = media if media is not None or client is not None else PhoneMedia(self._refresh_and_emit, bus)

        if client is not None:
            self._client: ZorinConnectClient | None = client
            self._client._on_update = self._on_client_update
        else:
            try:
                self._client = ZorinConnectClient(
                    self._on_client_update,
                    target_override=target_override,
                    bus=bus,
                    settings_backend=settings_backend,
                    schema_source=schema_source,
                )
            except (GLib.Error, OSError):
                self._client = None

        if gallery is not None:
            self._gallery: GalleryController | None = gallery
        elif self._client is not None:
            self._gallery = GalleryController(
                self._client,
                runtime_dir=runtime_dir,
                volume_monitor=volume_monitor,
                uri_opener=uri_opener,
            )
        else:
            self._gallery = None

        self._state: dict[str, Any] = self._build_state()

    @property
    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def start(self) -> None:
        """Passively watch Zorin Connect D-Bus and GSettings without mutating state."""
        if self._closed or self._started:
            return
        self._started = True
        if self._client is not None:
            try:
                self._client.start()
            except (GLib.Error, OSError):
                self._client = None
        if self._media is not None:
            try:
                self._media.start()
            except GLib.Error:
                self._media = None
        if self._has_injected_vm:
            self._ensure_mount_signals()
        self._refresh_and_emit()

    def stop(self) -> None:
        """Disconnect all D-Bus, GSettings, and mount listeners and cancel pending work."""
        self._closed = True
        self._cancellable.cancel()
        if self._reconnect_timer:
            GLib.source_remove(self._reconnect_timer)
            self._reconnect_timer = 0
        if self._media is not None:
            self._media.stop()
        if self._gallery is not None:
            self._gallery.close()
        self._mount_signals_connected = False
        if self._client is not None:
            self._client.stop()

    def refresh(self) -> None:
        """Re-read passive D-Bus objects and emit any state changes."""
        if self._closed:
            return
        self._packet_installed = self._read_packet_available()
        if self._client is not None:
            self._client.refresh_objects()
        self._refresh_and_emit()

    def _ensure_mount_signals(self) -> None:
        if self._closed or self._mount_signals_connected or self._gallery is None:
            return
        try:
            self._gallery.connect_mount_signals(self._on_mount_changed)
            self._mount_signals_connected = True
        except (GLib.Error, OSError):
            self._mount_signals_connected = False

    def _read_packet_available(self) -> bool:
        if self._packet_installed_override is not None:
            return bool(self._packet_installed_override)
        try:
            return bool(is_packet_installed(self._packet_dirs))
        except OSError:
            return False

    def _packet_available(self) -> bool:
        if self._packet_installed_override is not None:
            return bool(self._packet_installed_override)
        return self._packet_installed

    def _safe_get_settings(self, device_id: str) -> DeviceSettings | None:
        if self._client is None:
            return None
        try:
            return self._client.get_settings(device_id)
        except (ValueError, GLib.Error):
            return None

    def _default_state(self) -> dict[str, Any]:
        return {
            "status": "unavailable",
            "reconnecting": bool(self._reconnect_timer),
            "battery": None,
            "batteryTime": None,
            "charging": False,
            "network": "",
            "signal": None,
            "clipboardSend": None,
            "clipboardReceive": None,
            "clipboardPush": False,
            "share": False,
            "packet": self._packet_available(),
            "messages": False,
            "gallery": False,
            "galleryMounted": False,
            "canUnmount": False,
            "keyboard": False,
            "galleryBusy": False,
            "callPause": None,
            "ringVolume": None,
            "talkPause": None,
            "talkVolume": None,
            "talkMic": None,
            "batteryFull": None,
            "batteryLow": None,
            "laptopAlerts": None,
            "link": False,
            "sent": self._sent,
            "media": None,
            "ring": False,
        }

    def _build_state(self) -> dict[str, Any]:
        state = self._default_state()
        client = self._client
        if client is None or not client.service_active or getattr(client, "objects_error", False):
            return state

        sel = client.selection
        status = _STATUS_MAP.get(sel.status, "unavailable")
        state["status"] = status
        dev = sel.device
        if dev is None or status in ("unpaired", "unavailable", "ambiguous"):
            return state

        settings = self._safe_get_settings(dev.device_id)
        has_settings = bool(settings and settings.available())
        disabled = set(settings.disabled_plugins()) if has_settings else set()
        supported = set(settings.supported_plugins()) if has_settings else set()

        if self._plugin_configurable(settings, has_settings, disabled, supported, "clipboard"):
            state["clipboardSend"] = bool(settings.get_clipboard_send())
            state["clipboardReceive"] = bool(settings.get_clipboard_receive())

        if self._plugin_configurable(settings, has_settings, disabled, supported, "telephony"):
            tel = settings.get_telephony_state()
            state["callPause"] = bool(tel.get("ringing_pause", False))
            rv = tel.get("ringing_volume")
            state["ringVolume"] = rv if rv in RING_VOLUME_MODES else None
            state["talkPause"] = bool(tel.get("talking_pause", False))
            tv = tel.get("talking_volume")
            state["talkVolume"] = tv if tv in RING_VOLUME_MODES else None
            state["talkMic"] = bool(tel.get("talking_microphone", False))

        for plugin, key, name in ALERTS.values():
            if self._plugin_configurable(settings, has_settings, disabled, supported, plugin):
                state[name] = settings.get_switch(plugin, key)

        if status != "ready":
            return state
        state["reconnecting"] = False

        battery, charging = _decode_battery(dev, disabled, supported)
        network, signal = _decode_connectivity(dev, disabled, supported)
        state["battery"] = battery
        state["charging"] = charging
        if battery is not None and not (charging and battery == 100):
            state["batteryTime"] = _decode_battery_time(dev)
        state["network"] = network
        state["signal"] = signal

        state["clipboardPush"] = (
            "clipboard" not in disabled
            and (not supported or "clipboard" in supported)
            and dev.action_enabled("clipboardPush")
        )
        state["share"] = (
            "share" not in disabled
            and (not supported or "share" in supported)
            and dev.action_enabled("share")
        )
        state["link"] = (
            "share" not in disabled
            and (not supported or "share" in supported)
            and dev.action_enabled("shareUri")
        )
        if self._media is not None and "mpris" not in disabled:
            state["media"] = self._media.state(dev.name)
        state["messages"] = (
            "sms" not in disabled
            and (not supported or "sms" in supported)
            and dev.action_enabled("sms")
        )
        state["keyboard"] = (
            "mousepad" not in disabled
            and (not supported or "mousepad" in supported)
            and dev.action_enabled("keyboard")
        )
        sftp_allowed = "sftp" not in disabled and (not supported or "sftp" in supported)
        if sftp_allowed:
            mount_enabled = dev.action_enabled("mount")
            can_unmount = dev.action_enabled("unmount")
            state["canUnmount"] = can_unmount
            mounted = False
            if self._gallery is not None and (not mount_enabled or can_unmount):
                if self._started:
                    self._ensure_mount_signals()
                try:
                    mounted = bool(self._gallery.is_mounted())
                except (GLib.Error, OSError, ValueError):
                    mounted = False
            state["galleryMounted"] = mounted
            state["gallery"] = True if mount_enabled else mounted
        try:
            state["galleryBusy"] = bool(self._gallery.busy) if self._gallery is not None else False
        except (GLib.Error, OSError, ValueError):
            state["galleryBusy"] = False
        state["ring"] = self._ring_eligible(dev, disabled)
        return state

    @staticmethod
    def _ring_eligible(dev: ZorinDeviceState, disabled: set[str]) -> bool:
        if (
            not dev.paired
            or not dev.connected
            or not dev.actions_loaded
            or "findmyphone" in disabled
        ):
            return False
        action: ActionState | None = dev.actions.get("ring")
        return (
            action is not None
            and action.enabled is True
            and action.parameter_type == ""
        )

    def _launch_find_web(self) -> None:
        if self._find_web_opener is not None:
            self._find_web_opener(
                SAMSUNG_FIND_URL,
                lambda ok: None if ok else self._emit_error("Couldn’t open Samsung Find."),
            )
            return

        def _on_done(_obj: Any, res: Gio.AsyncResult) -> None:
            try:
                Gio.AppInfo.launch_default_for_uri_finish(res)
            except GLib.Error as exc:
                if exc.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED):
                    return
                self._emit_error("Couldn’t open Samsung Find.")

        try:
            Gio.AppInfo.launch_default_for_uri_async(
                SAMSUNG_FIND_URL, None, self._cancellable, _on_done
            )
        except GLib.Error:
            self._emit_error("Couldn’t open Samsung Find.")

    @staticmethod
    def _plugin_configurable(
        settings: DeviceSettings | None,
        has_settings: bool,
        disabled: set[str],
        supported: set[str],
        plugin_name: str,
    ) -> bool:
        if not has_settings or settings is None or settings.plugin(plugin_name) is None:
            return False
        if plugin_name in disabled:
            return False
        if supported and plugin_name not in supported:
            return False
        return True

    def _refresh_and_emit(self) -> None:
        if self._closed:
            return
        new_state = self._build_state()
        if new_state != self._state:
            self._state = new_state
            self._on_update()

    def _on_client_update(self) -> None:
        if self._closed:
            return
        if self._gallery is not None:
            self._gallery.abort_if_stale()
        self._refresh_and_emit()

    @property
    def can_send_files(self) -> bool:
        """The selected phone takes a file straight away, without a window on this laptop."""
        device = self._client.selection.device if self._client is not None else None
        return bool(self.state["share"] and device and device.action_enabled("shareFile"))

    def send_files(self, paths: list[str], done: Callable[[bool], None]) -> None:
        """Hands each file to Zorin Connect, which shows its own progress and result."""
        if self._client is None or not self.can_send_files or not paths:
            done(False)
            return
        answers: list[bool] = []

        def answered(ok: bool, _msg: str) -> None:
            answers.append(ok)
            if len(answers) == len(paths):
                done(all(answers))

        for path in paths:
            self._client.activate_device_action("shareFile", GLib.Variant("(sb)", (path, False)), answered)

    def _sent_to_phone(self, what: str) -> None:
        """Tell the panel that `what` went out; the number makes every send a change."""
        if what and not self._closed:
            self._sent_count += 1
            self._sent = f"{what}:{self._sent_count}"
            self._refresh_and_emit()

    def _reconnect(self) -> None:
        """Look for the paired phone again, or start Zorin Connect if it is not running."""
        if self._reconnect_timer or self.state["status"] not in ("offline", "unavailable"):
            return
        if self._client is None:
            self._emit_error("Zorin Connect isn’t available on this laptop.")
            return

        def over() -> bool:
            self._reconnect_timer = 0
            self._refresh_and_emit()
            return GLib.SOURCE_REMOVE

        def done(ok: bool, _msg: str) -> None:
            if not ok:
                self._emit_error("Couldn’t reach Zorin Connect.")

        self._reconnect_timer = GLib.timeout_add_seconds(RECONNECT_SECONDS, over)
        if self._client.service_active:
            self._client.activate_app_action("refresh", None, done)
        else:
            self._client.start_service(done)
        self._refresh_and_emit()

    def _on_mount_changed(self) -> None:
        if not self._closed:
            self._refresh_and_emit()

    def _emit_error(self, message: str) -> None:
        if not self._closed:
            self._on_error(message)

    def _selected_settings(self, plugin_name: str) -> tuple[DeviceSettings | None, str | None]:
        """Return (DeviceSettings, None) for the single paired phone if plugin is configurable."""
        client = self._client
        if client is None or not client.service_active or getattr(client, "objects_error", False):
            return None, "Zorin Connect is unavailable."
        sel = client.selection
        status = _STATUS_MAP.get(sel.status, "unavailable")
        dev = sel.device
        if dev is None or status not in ("ready", "offline"):
            return None, "Paired Galaxy phone is unavailable."
        settings = self._safe_get_settings(dev.device_id)
        has_settings = bool(settings and settings.available())
        disabled = set(settings.disabled_plugins()) if has_settings else set()
        supported = set(settings.supported_plugins()) if has_settings else set()
        if not self._plugin_configurable(settings, has_settings, disabled, supported, plugin_name):
            label = {"clipboard": "Clipboard", "telephony": "Call"}.get(plugin_name, "Phone alert")
            return None, f"{label} settings are unavailable."
        return settings, None

    def handle_action(self, name: str, value: Any = None) -> bool:
        """Handle a Galaxy Control Center action. Returns True if name is a Galaxy action."""
        if name not in GALAXY_ACTIONS or self._closed:
            return False

        if name == "quickShare":
            if value is not None:
                self._emit_error("Invalid Quick Share request.")
                return True
            if self._packet_installed_override is False and self._packet_spawner is None:
                self._emit_error("Install Packet from Flathub to use Quick Share.")
                return True
            ok, msg = launch_quick_share(spawner=self._packet_spawner)
            if not ok:
                self._emit_error(_safe_error(msg, "Couldn’t open Quick Share."))
            return True

        if name in ("phoneMessages", "phoneKeyboard", "phoneClipboardPush", "phoneShare"):
            if value is not None:
                self._emit_error("Invalid phone action.")
                return True
            state = self.state
            key, dbus_action, fail_msg, unavail_msg = {
                "phoneMessages": (
                    "messages",
                    "sms",
                    "Couldn’t open Messages on the phone.",
                    "Messages is unavailable on the phone.",
                ),
                "phoneKeyboard": (
                    "keyboard",
                    "keyboard",
                    "Couldn’t open Remote Keyboard.",
                    "Remote keyboard is unavailable on the phone.",
                ),
                "phoneClipboardPush": (
                    "clipboardPush",
                    "clipboardPush",
                    "Couldn’t send clipboard to the phone.",
                    "Sending clipboard is unavailable on the phone.",
                ),
                "phoneShare": (
                    "share",
                    "share",
                    "Couldn’t open file sharing on the phone.",
                    "File sharing is unavailable on the phone.",
                ),
            }[name]
            if state["status"] != "ready" or not state[key] or self._client is None:
                self._emit_error(unavail_msg)
                return True
            done = "clipboard" if name == "phoneClipboardPush" else ""
            self._client.activate_device_action(
                dbus_action,
                None,
                lambda ok, _msg: self._sent_to_phone(done) if ok else self._emit_error(fail_msg),
            )
            return True

        if name == "phoneLink":
            link = safe_link(value)
            if link is None:
                self._emit_error("Only web links can be opened on the phone.")
            elif not self.state["link"] or self._client is None:
                self._emit_error("The phone can’t open links right now.")
            else:
                self._client.activate_device_action(
                    "shareUri",
                    GLib.Variant("s", link),
                    lambda ok, _msg: self._sent_to_phone("link") if ok
                    else self._emit_error("Couldn’t open the link on the phone."),
                )
            return True

        if name == "phoneReconnect":
            if value is not None:
                self._emit_error("Invalid phone action.")
            else:
                self._reconnect()
            return True

        if name in MEDIA_ACTIONS:
            state = self.state
            if value is not None or state["media"] is None or self._media is None:
                self._emit_error("Nothing is playing on the phone.")
            else:
                self._media.control(self._client.selection.device.name, name,
                                    lambda: self._emit_error("Couldn’t control the phone’s player."))
            return True

        if name in ALERTS:
            if type(value) is not bool:
                self._emit_error("Invalid phone alert setting.")
                return True
            plugin, key, _name = ALERTS[name]
            settings, err = self._selected_settings(plugin)
            if err or settings is None:
                self._emit_error(err or "Phone alert settings are unavailable.")
                return True
            ok = settings.get_switch(plugin, key) == value or settings.set_switch(plugin, key, value)
            self._refresh_and_emit()
            if not ok:
                self._emit_error("Couldn’t save the phone alert setting.")
            return True

        if name == "phoneUnmount":
            if value is not None:
                self._emit_error("Invalid unmount request.")
                return True
            state = self.state
            if (
                state["status"] != "ready"
                or not state["galleryMounted"]
                or not state["canUnmount"]
                or self._gallery is None
            ):
                self._emit_error("Phone storage unmount is unavailable.")
                return True
            if self._gallery.busy:
                return True

            def _on_unmount_done(ok: bool, _msg: str) -> None:
                if self._closed:
                    return
                self._refresh_and_emit()
                if not ok:
                    self._emit_error("Couldn’t unmount phone storage.")

            self._gallery.unmount(_on_unmount_done)
            self._refresh_and_emit()
            return True

        if name in ("phoneGallery", "phoneFiles"):
            if value is not None:
                self._emit_error("Invalid gallery request.")
                return True
            state = self.state
            if state["status"] != "ready" or not state["gallery"] or self._gallery is None:
                self._emit_error("Phone gallery is unavailable.")
                return True
            if self._gallery.busy:
                return True

            def _on_gallery_done(ok: bool, msg: str) -> None:
                if self._closed:
                    return
                self._refresh_and_emit()
                if not ok:
                    self._emit_error(_safe_error(msg, "Couldn’t open the phone’s files."))

            self._gallery.browse_gallery(_on_gallery_done, root_only=name == "phoneFiles")
            self._refresh_and_emit()
            return True

        if name in ("phoneClipboard", "phoneClipboardSend", "phoneClipboardReceive"):
            return self._handle_clipboard_action(name, value)

        if name in ("phoneCallPause", "phoneTalkPause", "phoneTalkMic"):
            if type(value) is not bool:
                self._emit_error("Invalid call setting.")
                return True
            settings, err = self._selected_settings("telephony")
            if err or settings is None:
                self._emit_error(err or "Call settings are unavailable.")
                return True
            tel_key, state_key = {
                "phoneCallPause": ("ringing-pause", "ringing_pause"),
                "phoneTalkPause": ("talking-pause", "talking_pause"),
                "phoneTalkMic": ("talking-microphone", "talking_microphone"),
            }[name]
            cur = bool(settings.get_telephony_state().get(state_key, False))
            if cur == value:
                self._refresh_and_emit()
                return True
            ok = settings.set_telephony_key(tel_key, value)
            self._refresh_and_emit()
            if not ok:
                self._emit_error("Couldn’t save call setting.")
            return True

        if name in ("phoneRingVolume", "phoneTalkVolume"):
            if type(value) is not str or value not in RING_VOLUME_MODES:
                self._emit_error("Invalid call volume mode.")
                return True
            settings, err = self._selected_settings("telephony")
            if err or settings is None:
                self._emit_error(err or "Call settings are unavailable.")
                return True
            tel_key, state_key = (
                ("ringing-volume", "ringing_volume")
                if name == "phoneRingVolume"
                else ("talking-volume", "talking_volume")
            )
            cur = settings.get_telephony_state().get(state_key)
            if cur == value:
                self._refresh_and_emit()
                return True
            ok = settings.set_telephony_key(tel_key, value)
            self._refresh_and_emit()
            if not ok:
                self._emit_error("Couldn’t save call setting.")
            return True

        if name == "findWeb":
            if value is not None:
                self._emit_error("Invalid Samsung Find request.")
                return True
            self._launch_find_web()
            return True

        if name == "phoneRing":
            if value is not None:
                self._emit_error("Invalid ring request.")
                return True
            client = self._client
            if client is None or not client.service_active or getattr(client, "objects_error", False):
                self._refresh_and_emit()
                self._emit_error("Ring is unavailable on the phone.")
                return True
            sel = client.selection
            status = _STATUS_MAP.get(sel.status, "unavailable")
            dev = sel.device
            if status != "ready" or dev is None:
                self._refresh_and_emit()
                self._emit_error("Ring is unavailable on the phone.")
                return True
            settings = self._safe_get_settings(dev.device_id)
            has_settings = bool(settings and settings.available())
            disabled = set(settings.disabled_plugins()) if has_settings else set()
            if not self._ring_eligible(dev, disabled):
                self._refresh_and_emit()
                self._emit_error("Ring is unavailable on the phone.")
                return True
            client.activate_device_action(
                "ring",
                None,
                lambda ok, _msg: None if ok else self._emit_error("Couldn’t ring the phone."),
            )
            return True

        return False

    def _handle_clipboard_action(self, name: str, value: Any) -> bool:
        if type(value) is not bool:
            self._emit_error("Invalid clipboard setting.")
            return True
        settings, err = self._selected_settings("clipboard")
        if err or settings is None:
            self._emit_error(err or "Clipboard settings are unavailable.")
            return True

        if name == "phoneClipboardSend":
            cur = bool(settings.get_clipboard_send())
            if cur == value:
                self._refresh_and_emit()
                return True
            ok = settings.set_clipboard_send(value)
            self._refresh_and_emit()
            if not ok:
                self._emit_error("Couldn’t save clipboard setting.")
            return True

        if name == "phoneClipboardReceive":
            cur = bool(settings.get_clipboard_receive())
            if cur == value:
                self._refresh_and_emit()
                return True
            ok = settings.set_clipboard_receive(value)
            self._refresh_and_emit()
            if not ok:
                self._emit_error("Couldn’t save clipboard setting.")
            return True

        # phoneClipboard: strict bool applies to both send+receive on the selected phone.
        cur_send = bool(settings.get_clipboard_send())
        cur_recv = bool(settings.get_clipboard_receive())
        need_send = cur_send != value
        need_recv = cur_recv != value
        if not need_send and not need_recv:
            self._refresh_and_emit()
            return True

        if value is False:
            # Disable outgoing send-content first; never roll back a successful OFF write.
            ok_send = settings.set_clipboard_send(False) if need_send else True
            ok_recv = settings.set_clipboard_receive(False) if need_recv else True
            self._refresh_and_emit()
            if not (ok_send and ok_recv):
                if (need_send and ok_send) or (need_recv and ok_recv):
                    self._emit_error("Couldn’t turn off all clipboard settings.")
                else:
                    self._emit_error("Couldn’t save clipboard setting.")
            return True

        # value is True: explicit opt-in to both; roll back half-applied opt-in if one fails.
        ok_recv = settings.set_clipboard_receive(True) if need_recv else True
        ok_send = settings.set_clipboard_send(True) if need_send else True
        if not (ok_recv and ok_send):
            if need_recv and ok_recv and not ok_send:
                settings.set_clipboard_receive(cur_recv)
            elif need_send and ok_send and not ok_recv:
                settings.set_clipboard_send(cur_send)
            self._refresh_and_emit()
            self._emit_error(
                "Couldn’t enable all clipboard settings."
                if (ok_recv or ok_send)
                else "Couldn’t save clipboard setting."
            )
            return True

        self._refresh_and_emit()
        return True
