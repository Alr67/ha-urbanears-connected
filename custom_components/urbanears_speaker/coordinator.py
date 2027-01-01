"""DataUpdateCoordinator for Urbanears Connected speakers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_REPAIR_ALERTS,
    CONF_SCAN_CRASH_REPORTS,
    CUSTOM_EQ_LABEL,
    DEFAULT_REPAIR_ALERTS,
    DEFAULT_SCAN_CRASH_REPORTS,
    DOMAIN,
    GROUP_LEADER,
    GROUP_ROLE_NAMES,
    GROUP_SOLO,
    HEALTH_REFRESH_SECONDS,
    MODE_AUDSYNC,
    MODE_BLUETOOTH,
    MODE_RADIO,
    MODE_STANDBY,
    NODE_BT_DISCOVERABLE,
    NODE_COLOR_PRODUCT,
    NODE_EQ_BANDS,
    NODE_EQ_CUSTOM_PREFIX,
    NODE_EQ_PRESET,
    NODE_EQ_PRESETS,
    NODE_FRIENDLY_NAME,
    NODE_GROUP_DEVICES,
    NODE_GROUP_ID,
    NODE_GROUP_MASTER_VOLUME,
    NODE_GROUP_SINGLE,
    NODE_GROUP_STATE,
    NODE_LED_INTENSITY,
    NODE_LED_INTENSITY_STEPS,
    NODE_MODE,
    NODE_MODEL_NAME,
    NODE_MUTE,
    NODE_NAV_CURRENT_PRESET,
    NODE_PLAY_ALBUM,
    NODE_PLAY_ARTIST,
    NODE_PLAY_CAPS,
    NODE_PLAY_DURATION,
    NODE_PLAY_GRAPHIC,
    NODE_PLAY_NAME,
    NODE_PLAY_POSITION,
    NODE_PLAY_REPEAT,
    NODE_PLAY_SHUFFLE,
    NODE_PLAY_STATUS,
    NODE_PLAY_TEXT,
    NODE_POWER,
    NODE_RADIO_ID,
    NODE_RSSI,
    NODE_SERIAL,
    NODE_TRANSPORT_OPTIMISATION,
    NODE_VALID_MODES,
    NODE_VERSION,
    NODE_VOLUME,
    NODE_VOLUME_STEPS,
    PRESET_REFRESH_SECONDS,
    SCAN_INTERVAL,
    SOURCE_LABELS,
    WEAK_SIGNAL_DBM,
)
from .crash_reports import (
    ReportParseError,
    analyse_incident_archive,
    format_iso_utc,
    summarize_diagnostics,
)
from .fsapi import (
    FsApiAuthError,
    FsApiConnectionError,
    FsApiError,
    FsValue,
    UrbanearsApi,
    estimate_rssi_dbm,
)

_LOGGER = logging.getLogger(__name__)

POLLED_NODES: tuple[str, ...] = (
    NODE_POWER,
    NODE_MODE,
    NODE_VOLUME,
    NODE_MUTE,
    NODE_EQ_PRESET,
    f"{NODE_EQ_CUSTOM_PREFIX}0",
    f"{NODE_EQ_CUSTOM_PREFIX}1",
    NODE_PLAY_STATUS,
    NODE_PLAY_CAPS,
    NODE_PLAY_POSITION,
    NODE_PLAY_SHUFFLE,
    NODE_PLAY_REPEAT,
    NODE_PLAY_NAME,
    NODE_PLAY_TEXT,
    NODE_PLAY_ARTIST,
    NODE_PLAY_ALBUM,
    NODE_PLAY_GRAPHIC,
    NODE_PLAY_DURATION,
    NODE_NAV_CURRENT_PRESET,
    NODE_BT_DISCOVERABLE,
    NODE_TRANSPORT_OPTIMISATION,
    NODE_GROUP_STATE,
    NODE_GROUP_ID,
    NODE_GROUP_MASTER_VOLUME,
    NODE_FRIENDLY_NAME,
    NODE_RSSI,
)

type UrbanearsConfigEntry = ConfigEntry[UrbanearsCoordinator]


@dataclass(frozen=True, slots=True)
class ModeInfo:
    """An audio input mode reported by the speaker."""

    key: int
    id: str
    label: str
    selectable: bool


@dataclass(frozen=True, slots=True)
class EqPresetInfo:
    """An equalizer preset reported by the speaker."""

    key: int
    label: str


@dataclass(frozen=True, slots=True)
class EqBandInfo:
    """A customizable equalizer band (e.g., Bass, Treble)."""

    index: int
    label: str
    minimum: int
    maximum: int

    @property
    def node(self) -> str:
        """Return the FSAPI node path for this band."""
        return f"{NODE_EQ_CUSTOM_PREFIX}{self.index}"


@dataclass(frozen=True, slots=True)
class SpeakerInfo:
    """Static capabilities and hardware identity discovered at setup."""

    friendly_name: str
    model: str
    firmware: str
    radio_id: str
    serial: str | None
    color_product: str | None
    volume_steps: int
    led_supported: bool
    led_steps: int
    modes: tuple[ModeInfo, ...]
    eq_presets: tuple[EqPresetInfo, ...]
    eq_bands: tuple[EqBandInfo, ...]


class UrbanearsCoordinator(DataUpdateCoordinator[dict[str, FsValue]]):
    """Manage polling, actions, and health diagnostics for one Urbanears speaker."""

    config_entry: UrbanearsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: UrbanearsConfigEntry,
        api: UrbanearsApi,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=SCAN_INTERVAL,
        )
        self.api = api
        self.info: SpeakerInfo = SpeakerInfo(
            friendly_name=entry.title,
            model="Urbanears Connected",
            firmware="unknown",
            radio_id=entry.unique_id or entry.entry_id,
            serial=None,
            color_product=None,
            volume_steps=33,
            led_supported=False,
            led_steps=101,
            modes=(),
            eq_presets=(),
            eq_bands=(),
        )
        self.presets: dict[int, dict[str, Any]] = {}
        self.selected_preset_slot: int = 0
        self.peers: list[dict[str, Any]] = []
        self.uptime_seconds: int | None = None
        self.last_restart: datetime | None = None
        self.incidents_count: int = 0
        self.diagnostics_summary: dict[str, Any] = {
            "status": "unknown",
            "codes": [],
            "summary": ["Diagnostics not run yet."],
            "advice": [],
            "reports_analyzed": 0,
            "reports": [],
        }
        self.last_diagnostics_run: datetime | None = None
        self._last_preset_refresh: float | None = None
        self._last_health_refresh: float | None = None
        self._was_on: bool = False
        # Last remotely selectable source (Radio, Spotify, AUX...) this speaker played.
        self.last_source_mode_id: str | None = None
        self._prev_uptime_seconds: int | None = None
        self._last_friendly_name: str = entry.title
        self._group_lock = asyncio.Lock()
        self._health_lock = asyncio.Lock()
        self._health_task: asyncio.Task[Any] | None = None
        self._poll_nodes: tuple[str, ...] = POLLED_NODES

    async def async_shutdown(self) -> None:
        """Cancel periodic updates and any running background health task."""
        parent_shutdown = getattr(super(), "async_shutdown", None)
        if callable(parent_shutdown):
            await parent_shutdown()
        task = self._health_task
        self._health_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _async_setup(self) -> None:
        """Fetch device identity, capabilities, and static options once."""
        try:
            static = await self.api.get_multiple(
                (
                    NODE_FRIENDLY_NAME,
                    NODE_MODEL_NAME,
                    NODE_VERSION,
                    NODE_RADIO_ID,
                    NODE_SERIAL,
                    NODE_COLOR_PRODUCT,
                    NODE_VOLUME_STEPS,
                    NODE_LED_INTENSITY,
                    NODE_LED_INTENSITY_STEPS,
                )
            )
            raw_modes = await self.api.get_list(NODE_VALID_MODES, max_items=20)
            try:
                raw_eq_presets = await self.api.get_list(NODE_EQ_PRESETS, max_items=20)
            except (FsApiAuthError, FsApiConnectionError):
                raise
            except FsApiError:
                _LOGGER.debug(
                    "Speaker does not expose %s; continuing without EQ presets",
                    NODE_EQ_PRESETS,
                )
                raw_eq_presets = []
            try:
                raw_eq_bands = await self.api.get_list(NODE_EQ_BANDS, max_items=10)
            except (FsApiAuthError, FsApiConnectionError):
                raise
            except FsApiError:
                _LOGGER.debug(
                    "Speaker does not expose %s; continuing without EQ bands",
                    NODE_EQ_BANDS,
                )
                raw_eq_bands = []
        except FsApiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FsApiError as err:
            raise UpdateFailed(str(err)) from err

        modes: list[ModeInfo] = []
        for key, fields in raw_modes:
            mode_id = str(fields.get("id") or fields.get("label") or "").strip()
            if not mode_id:
                continue
            label = SOURCE_LABELS.get(mode_id, str(fields.get("label") or mode_id))
            selectable = bool(fields.get("selectable"))
            modes.append(ModeInfo(key=key, id=mode_id, label=label, selectable=selectable))

        eq_presets: list[EqPresetInfo] = []
        for key, fields in raw_eq_presets:
            label = str(fields.get("label") or "").strip()
            if label:
                eq_presets.append(EqPresetInfo(key=key, label=label))

        eq_bands: list[EqBandInfo] = []
        for key, fields in raw_eq_bands:
            label = str(fields.get("label") or f"Band {key}").strip()
            minimum = fields.get("min")
            maximum = fields.get("max")
            eq_bands.append(
                EqBandInfo(
                    index=key,
                    label=label,
                    minimum=minimum if isinstance(minimum, int) else -6,
                    maximum=maximum if isinstance(maximum, int) else 6,
                )
            )

        led_val = static.get(NODE_LED_INTENSITY)
        raw_led_steps = static.get(NODE_LED_INTENSITY_STEPS)
        led_supported = isinstance(led_val, int) or (
            isinstance(raw_led_steps, int) and raw_led_steps > 1
        )
        led_steps = (
            raw_led_steps
            if isinstance(raw_led_steps, int) and raw_led_steps > 1
            else 101
        )

        raw_vol_steps = static.get(NODE_VOLUME_STEPS)
        volume_steps = (
            raw_vol_steps
            if isinstance(raw_vol_steps, int) and raw_vol_steps > 1
            else 33
        )

        radio_id = str(
            self.config_entry.unique_id
            or static.get(NODE_RADIO_ID)
            or self.config_entry.entry_id
        )

        self.info = SpeakerInfo(
            friendly_name=str(static.get(NODE_FRIENDLY_NAME) or self.config_entry.title),
            model=str(static.get(NODE_MODEL_NAME) or "Urbanears Connected"),
            firmware=str(static.get(NODE_VERSION) or "unknown"),
            radio_id=radio_id,
            serial=str(static[NODE_SERIAL]) if static.get(NODE_SERIAL) else None,
            color_product=(
                str(static[NODE_COLOR_PRODUCT]) if static.get(NODE_COLOR_PRODUCT) else None
            ),
            volume_steps=volume_steps,
            led_supported=led_supported,
            led_steps=led_steps,
            modes=tuple(modes),
            eq_presets=tuple(eq_presets),
            eq_bands=tuple(eq_bands),
        )
        self._last_friendly_name = self.info.friendly_name

        extra_nodes: list[str] = list(POLLED_NODES)
        for band in eq_bands:
            if band.node not in extra_nodes:
                extra_nodes.append(band.node)
        if led_supported:
            extra_nodes.append(NODE_LED_INTENSITY)
        self._poll_nodes = tuple(extra_nodes)

    async def _async_update_data(self) -> dict[str, FsValue]:
        """Poll current speaker state and trigger periodic slower refreshes."""
        try:
            data = await self.api.get_multiple(self._poll_nodes)
        except FsApiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FsApiError as err:
            raise UpdateFailed(str(err)) from err

        raw_name = data.get(NODE_FRIENDLY_NAME)
        if isinstance(raw_name, str) and raw_name.strip():
            new_name = raw_name.strip()
            if new_name != self._last_friendly_name:
                self._last_friendly_name = new_name
                dev_reg = dr.async_get(self.hass)
                get_device = getattr(dev_reg, "async_get_device", None)
                update_device = getattr(dev_reg, "async_update_device", None)
                if callable(get_device) and callable(update_device):
                    device = get_device(identifiers={(DOMAIN, self.info.radio_id)})
                    if device is not None and getattr(device, "name", None) != new_name:
                        update_device(device.id, name=new_name)

        mode_key = data.get(NODE_MODE)
        for mode in self.info.modes:
            if mode.key == mode_key and mode.selectable:
                self.last_source_mode_id = mode.id
                break

        now = time.monotonic()
        is_on = data.get(NODE_POWER) == 1
        woke_up = is_on and not self._was_on
        self._was_on = is_on

        if (
            self._last_preset_refresh is None
            or now - self._last_preset_refresh >= PRESET_REFRESH_SECONDS
            or (woke_up and not self.presets)
        ):
            self._last_preset_refresh = now
            await self._async_refresh_presets_and_peers(is_on=is_on)

        if (
            self._last_health_refresh is None
            or now - self._last_health_refresh >= HEALTH_REFRESH_SECONDS
        ):
            self._last_health_refresh = now
            # Run crash-report downloads in the background so startup and 5s polls never block.
            if self._health_task is None or self._health_task.done():
                create_bg_task = getattr(
                    self.config_entry, "async_create_background_task", None
                )
                if callable(create_bg_task):
                    self._health_task = create_bg_task(
                        self.hass,
                        self._async_background_health_refresh(dict(data)),
                        name=f"{DOMAIN}_health_{self.config_entry.entry_id}",
                    )
                else:
                    self._health_task = self.hass.async_create_task(
                        self._async_background_health_refresh(dict(data))
                    )

        return data

    async def _async_background_health_refresh(
        self, latest_data: dict[str, FsValue]
    ) -> None:
        """Refresh uptime and crash diagnostics without blocking regular state polls."""
        try:
            await self._async_refresh_health(latest_data)
        except Exception:  # pragma: no cover - defensive background guard
            _LOGGER.debug(
                "Background health refresh failed for %s",
                self.info.friendly_name,
                exc_info=True,
            )
        else:
            self.async_update_listeners()

    async def _async_refresh_presets_and_peers(
        self, *, is_on: bool = True
    ) -> None:
        """Refresh stored presets and visible multiroom peer speakers."""
        if is_on or not self.presets:
            try:
                self.presets = await self.api.get_presets()
            except FsApiError:
                _LOGGER.debug("Skipping preset refresh for %s", self.info.friendly_name)

        try:
            raw_peers = await self.api.get_list(NODE_GROUP_DEVICES, max_items=20)
            self.peers = [
                {
                    "name": str(fields.get("friendlyname") or "Unknown"),
                    "role": GROUP_ROLE_NAMES.get(
                        fields.get("grouprole")
                        if isinstance(fields.get("grouprole"), int)
                        else -1,
                        "unknown",
                    ),
                }
                for _, fields in raw_peers
            ]
        except FsApiError:
            _LOGGER.debug("Skipping peer device refresh for %s", self.info.friendly_name)

    async def _async_refresh_health(
        self,
        latest_data: dict[str, FsValue] | None = None,
        *,
        force_reports: bool = False,
    ) -> dict[str, Any]:
        """Refresh Cast uptime and optionally analyze stored crash reports."""
        async with self._health_lock:
            uptime = await self.api.get_uptime()
            self.uptime_seconds = uptime
            if uptime is not None:
                candidate = datetime.now(UTC) - timedelta(seconds=uptime)
                rebooted = (
                    self._prev_uptime_seconds is not None
                    and uptime < self._prev_uptime_seconds
                )
                # Avoid recorder noise from polling jitter when the speaker hasn't rebooted.
                if (
                    self.last_restart is None
                    or rebooted
                    or abs((candidate - self.last_restart).total_seconds()) > 60
                ):
                    self.last_restart = candidate
                self._prev_uptime_seconds = uptime

            scan_reports = force_reports or self.config_entry.options.get(
                CONF_SCAN_CRASH_REPORTS, DEFAULT_SCAN_CRASH_REPORTS
            )

            data_source = latest_data if latest_data is not None else (self.data or {})
            raw_rssi = data_source.get(NODE_RSSI)
            current_dbm = estimate_rssi_dbm(raw_rssi) if isinstance(raw_rssi, int) else None

            if not scan_reports:
                summary = summarize_diagnostics(
                    [],
                    current_rssi_dbm=current_dbm,
                    weak_threshold_dbm=WEAK_SIGNAL_DBM,
                )
                self.diagnostics_summary = summary
                self._sync_repair_issues(summary, current_dbm)
                return summary

            incidents = await self.api.get_incidents()
            self.incidents_count = len(incidents)
            parsed_reports: list[dict[str, Any]] = []

            for incident in incidents[:5]:
                entry: dict[str, Any] = {
                    "time": format_iso_utc(
                        incident.get("time")
                        if isinstance(incident.get("time"), (int, float))
                        else None
                    )
                }
                try:
                    blob = await self.api.download_incident(incident)
                    entry |= await self.hass.async_add_executor_job(
                        analyse_incident_archive, blob
                    )
                except (FsApiError, ReportParseError) as err:
                    msg = str(err)
                    if not msg or (self.api.host and self.api.host in msg):
                        entry["error"] = "Failed to download or parse crash report"
                    else:
                        entry["error"] = msg
                parsed_reports.append(entry)

            summary = summarize_diagnostics(
                parsed_reports,
                current_rssi_dbm=current_dbm,
                weak_threshold_dbm=WEAK_SIGNAL_DBM,
            )
            self.diagnostics_summary = summary
            self.last_diagnostics_run = datetime.now(UTC)
            self._sync_repair_issues(summary, current_dbm)
            return summary

    def _sync_repair_issues(
        self, summary: dict[str, Any], current_dbm: int | None
    ) -> None:
        """Create or clear Home Assistant Repairs issues for Wi-Fi instability."""
        issue_id = f"wifi_instability_{self.config_entry.entry_id}"
        alerts_enabled = self.config_entry.options.get(
            CONF_REPAIR_ALERTS, DEFAULT_REPAIR_ALERTS
        )
        codes = set(summary.get("codes", []))
        needs_alert = alerts_enabled and (
            "network_reboot" in codes
            or "wifi_flapping" in codes
            or (current_dbm is not None and current_dbm <= WEAK_SIGNAL_DBM)
        )

        if needs_alert:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="wifi_instability",
                translation_placeholders={
                    "name": self.text_value(NODE_FRIENDLY_NAME)
                    or self.info.friendly_name,
                    "rssi_dbm": str(current_dbm) if current_dbm is not None else "—",
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # State access helpers

    def int_value(self, node: str) -> int | None:
        """Return an integer value from the latest poll data."""
        val = (self.data or {}).get(node)
        return val if isinstance(val, int) else None

    def text_value(self, node: str) -> str | None:
        """Return a non-empty text value from the latest poll data."""
        val = (self.data or {}).get(node)
        if isinstance(val, str) and val.strip():
            return val.strip()
        return None

    @property
    def is_on(self) -> bool:
        """Return True if the speaker is powered on (not in standby)."""
        return self.int_value(NODE_POWER) == 1

    @property
    def current_mode(self) -> ModeInfo | None:
        """Return the currently active ModeInfo, if known."""
        key = self.int_value(NODE_MODE)
        if key is None:
            return None
        for mode in self.info.modes:
            if mode.key == key:
                return mode
        return None

    @property
    def current_eq_preset(self) -> EqPresetInfo | None:
        """Return the currently active EqPresetInfo, if known."""
        key = self.int_value(NODE_EQ_PRESET)
        if key is None:
            return None
        for preset in self.info.eq_presets:
            if preset.key == key:
                return preset
        return None

    @property
    def rssi_percent(self) -> int | None:
        """Return the current Wi-Fi signal percentage (0..100)."""
        return self.int_value(NODE_RSSI)

    @property
    def rssi_dbm(self) -> int | None:
        """Return estimated Wi-Fi signal strength in dBm."""
        pct = self.rssi_percent
        return estimate_rssi_dbm(pct) if pct is not None else None

    @property
    def group_role(self) -> int:
        """Return the numeric multiroom group role (0 solo, 1 member, 2 leader)."""
        role = self.int_value(NODE_GROUP_STATE)
        return role if role is not None else GROUP_SOLO

    @property
    def group_role_name(self) -> str:
        """Return the multiroom role as a string (solo/member/leader)."""
        return GROUP_ROLE_NAMES.get(self.group_role, "unknown")

    @property
    def group_id(self) -> str | None:
        """Return the active multiroom group id, if grouped."""
        return self.text_value(NODE_GROUP_ID)

    @property
    def group_master_volume(self) -> int | None:
        """Return the multiroom master volume step, if available."""
        return self.int_value(NODE_GROUP_MASTER_VOLUME)

    def find_mode_by_id(self, mode_id: str) -> ModeInfo | None:
        """Look up a ModeInfo by its technical ID (case-insensitive)."""
        wanted = mode_id.casefold()
        for mode in self.info.modes:
            if mode.id.casefold() == wanted:
                return mode
        return None

    def find_mode_by_label(self, label: str) -> ModeInfo | None:
        """Look up a ModeInfo by display label or technical ID (case-insensitive)."""
        wanted = label.strip().casefold()
        for mode in self.info.modes:
            if mode.label.casefold() == wanted or mode.id.casefold() == wanted:
                return mode
        return None

    def find_eq_preset_by_label(self, label: str) -> EqPresetInfo | None:
        """Look up an EqPresetInfo by display label (case-insensitive)."""
        wanted = label.strip().casefold()
        for preset in self.info.eq_presets:
            if preset.label.casefold() == wanted:
                return preset
        return None

    # Action helpers

    async def async_run(
        self,
        action: Callable[[], Awaitable[Any]],
        *,
        refresh: bool = True,
    ) -> Any:
        """Execute an FSAPI command, convert errors to HomeAssistantError, and refresh."""
        try:
            result = await action()
        except FsApiConnectionError as err:
            raise HomeAssistantError(f"Speaker unavailable: {err}") from err
        except FsApiError as err:
            raise HomeAssistantError(str(err)) from err
        if refresh:
            await self.async_request_refresh()
        return result

    async def async_set(self, node: str, value: int | str) -> None:
        """Set a single FSAPI node and refresh state."""
        await self.async_run(lambda: self.api.set(node, value))

    async def async_wake(self) -> None:
        """Power on the speaker if it is currently in standby."""
        power = await self.api.get_optional(NODE_POWER)
        if power != 1:
            await self.api.set(NODE_POWER, 1)

    async def async_activate_mode(self, mode_id: str) -> None:
        """Wake the speaker and switch to the given mode ID."""
        mode = self.find_mode_by_id(mode_id)
        if mode is None or not mode.selectable:
            raise HomeAssistantError(f"Mode '{mode_id}' cannot be selected remotely")
        await self.async_wake()
        current_mode = await self.api.get_optional(NODE_MODE)
        if current_mode != mode.key:
            await self.api.set(NODE_MODE, mode.key)

    async def async_set_eq_preset(self, label: str) -> None:
        """Select an equalizer preset by label."""
        preset = self.find_eq_preset_by_label(label)
        if preset is None:
            raise HomeAssistantError(f"Unknown equalizer preset '{label}'")
        await self.async_set(NODE_EQ_PRESET, preset.key)

    async def async_set_eq_band(self, band: EqBandInfo, value: int) -> None:
        """Set a bass/treble band level, automatically switching to 'My EQ' first."""
        if not band.minimum <= value <= band.maximum:
            raise HomeAssistantError(
                f"{band.label} must be between {band.minimum} and {band.maximum}"
            )

        async def _apply() -> None:
            custom = self.find_eq_preset_by_label(CUSTOM_EQ_LABEL)
            if custom is not None and self.int_value(NODE_EQ_PRESET) != custom.key:
                await self.api.set(NODE_EQ_PRESET, custom.key)
            await self.api.set(band.node, value)

        await self.async_run(_apply)

    async def async_set_led_brightness(self, level: int) -> None:
        """Set front-panel LED intensity."""
        max_level = self.info.led_steps - 1
        if not 0 <= level <= max_level:
            raise HomeAssistantError(
                f"LED brightness must be between 0 and {max_level}"
            )
        await self.async_set(NODE_LED_INTENSITY, level)

    async def async_start_bluetooth_pairing(self) -> None:
        """Switch to Bluetooth and enable discoverable pairing mode (no reboot needed)."""

        async def _pair() -> None:
            await self.async_activate_mode(MODE_BLUETOOTH)
            await self.api.set(NODE_BT_DISCOVERABLE, 1)

        await self.async_run(_pair)

    async def async_play_preset(self, slot_zero_based: int) -> None:
        """Wake the speaker and play a stored preset (0..6)."""

        async def _play() -> None:
            await self.async_wake()
            await self.api.play_preset(slot_zero_based)

        await self.async_run(_play)

    async def async_save_preset(self, slot_zero_based: int) -> None:
        """Save the currently playing source/station into a preset slot (0..6)."""

        async def _save() -> None:
            await self.api.save_preset(slot_zero_based)
            await self._async_refresh_presets_and_peers()

        await self.async_run(_save)

    async def async_delete_preset(self, slot_zero_based: int) -> None:
        """Delete a stored preset slot (0..6)."""

        async def _delete() -> None:
            await self.api.delete_preset(slot_zero_based)
            await self._async_refresh_presets_and_peers()

        await self.async_run(_delete)

    async def async_read_group_role(self) -> int | None:
        """Read the speaker's live multiroom group role directly from FSAPI."""
        val = await self.api.get_optional(NODE_GROUP_STATE)
        return val if isinstance(val, int) else None

    async def _async_wait_group_role(
        self, predicate: Callable[[int | None], bool], *, timeout: float = 6.0
    ) -> int | None:
        deadline = time.monotonic() + timeout
        role = await self.async_read_group_role()
        while not predicate(role) and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            role = await self.async_read_group_role()
        return role

    async def _async_set_multi_unlocked(self, multi: bool) -> None:
        current = await self.async_read_group_role()
        _LOGGER.debug(
            "%s: set multiroom %s (role=%s)", self.info.friendly_name, multi, current
        )
        if current is not None:
            is_grouped = current != GROUP_SOLO
            if is_grouped == multi:
                return
        await self.api.set(NODE_GROUP_SINGLE, 1 if multi else 0)
        predicate = lambda r: r is not None and (r != GROUP_SOLO) == multi
        role = await self._async_wait_group_role(predicate, timeout=6.0)
        if not predicate(role):
            raise HomeAssistantError(
                "Speaker did not finish changing multiroom group state"
            )

    async def async_set_multi(self, multi: bool) -> None:
        """Toggle the speaker's Multiroom (SOLO/MULTI) state."""
        async with self._group_lock:
            await self._async_set_multi_unlocked(multi)

    async def _async_live_source_mode(self) -> ModeInfo | None:
        """Return the live mode if it is a real, selectable source (not Multiroom/Standby)."""
        key = await self.api.get_optional(NODE_MODE)
        for mode in self.info.modes:
            if mode.key == key:
                return mode if mode.selectable else None
        return None

    def _fallback_source_mode_id(self) -> str | None:
        if self.last_source_mode_id and self.find_mode_by_id(self.last_source_mode_id):
            return self.last_source_mode_id
        selectable = [mode for mode in self.info.modes if mode.selectable]
        for mode in selectable:
            if mode.id == MODE_RADIO:
                return mode.id
        return selectable[0].id if selectable else None

    async def async_lead_group(self, source_mode_id: str | None = None) -> None:
        """Ensure this speaker becomes the Multiroom group leader.

        Firmware 1.3.26 only keeps a leader that plays a real source: a speaker still
        in Multiroom (Audsync) mode loses leadership to the next speaker that joins.
        So the leader first gets a source: `source_mode_id` (what the group played),
        else the last source it played itself.
        """
        async with self._group_lock:
            for attempt in range(2):
                if await self._async_try_lead_group(source_mode_id):
                    return
                _LOGGER.debug(
                    "%s: leadership did not hold (attempt %s)",
                    self.info.friendly_name,
                    attempt + 1,
                )
            raise HomeAssistantError(
                "Speaker did not finish changing multiroom group state"
            )

    async def _async_wait_mode_settled(self, *, timeout: float = 4.0) -> int | None:
        """Wait until the mode reads the same twice in a row and is not Multiroom.

        Leaving a group finishes asynchronously: a former member drops to Standby
        about a second later. Changing the source before that gets undone.
        """
        audsync = self.find_mode_by_id(MODE_AUDSYNC)
        deadline = time.monotonic() + timeout
        previous = await self.api.get_optional(NODE_MODE)
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            current = await self.api.get_optional(NODE_MODE)
            if current == previous and (audsync is None or current != audsync.key):
                return current
            previous = current
        return previous

    async def _async_try_lead_group(self, source_mode_id: str | None) -> bool:
        role = await self.async_read_group_role()
        source = await self._async_live_source_mode()
        _LOGGER.debug(
            "%s: lead group (role=%s, source=%s, carry=%s)",
            self.info.friendly_name,
            role,
            source.id if source else None,
            source_mode_id,
        )
        # The leader plays what the group should keep playing (source_mode_id).
        wanted_source = (
            source_mode_id if self.find_mode_by_id(source_mode_id or "") else None
        )
        if role == GROUP_LEADER and source is not None:
            if wanted_source is None or source.id == wanted_source:
                return True
        if role != GROUP_SOLO:
            await self._async_set_multi_unlocked(False)
            await self._async_wait_mode_settled()
            source = await self._async_live_source_mode()
        if source is None or (wanted_source and source.id != wanted_source):
            wanted = wanted_source or self._fallback_source_mode_id()
            if wanted is None:
                raise HomeAssistantError(
                    "Speaker has no source that can lead a multiroom group"
                )
            await self.async_activate_mode(wanted)
            await self._async_wait_mode_settled()
        await self.api.set(NODE_GROUP_SINGLE, 1)
        role = await self._async_wait_group_role(
            lambda r: r == GROUP_LEADER, timeout=6.0
        )
        if role != GROUP_LEADER:
            return False
        # Confirm the role holds before members are added.
        await asyncio.sleep(1.0)
        return (
            await self.async_read_group_role() == GROUP_LEADER
            and await self._async_live_source_mode() is not None
        )

    async def async_run_diagnostics(self, *, force: bool = True) -> dict[str, Any]:
        """Run crash report & Wi-Fi diagnostics now and notify all entities."""
        summary = await self._async_refresh_health(force_reports=force)
        self._last_health_refresh = time.monotonic()
        self.async_update_listeners()
        return summary
