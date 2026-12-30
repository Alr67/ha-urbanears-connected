"""Diagnostic sensor entities for Urbanears Connected speakers."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import NODE_GROUP_STATE
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1

MULTIROOM_ROLE_OPTIONS: list[str] = ["solo", "member", "leader"]

DIAGNOSTIC_STATUS_OPTIONS: list[str] = [
    "healthy",
    "weak_wifi",
    "network_reboot",
    "wifi_flapping",
    "no_ip_address",
    "watchdog",
    "too_many_open_files",
    "bluetooth_gave_up",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up diagnostic sensor entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            WifiSignalSensor(coordinator),
            WifiSignalPercentSensor(coordinator),
            LastRestartSensor(coordinator),
            MultiroomRoleSensor(coordinator),
            CrashReportsCountSensor(coordinator),
            DiagnosticStatusSensor(coordinator),
        ]
    )


class WifiSignalSensor(UrbanearsEntity, SensorEntity):
    """Estimated Wi-Fi signal strength in dBm."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="wifi_signal")

    @property
    def native_value(self) -> int | None:
        """Return estimated Wi-Fi signal strength in dBm."""
        return self.coordinator.rssi_dbm


class WifiSignalPercentSensor(UrbanearsEntity, SensorEntity):
    """Wi-Fi signal strength reported as a percentage."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="wifi_signal_percent")

    @property
    def native_value(self) -> int | None:
        """Return Wi-Fi signal percentage (0..100)."""
        return self.coordinator.rssi_percent


class LastRestartSensor(UrbanearsEntity, SensorEntity):
    """Estimated timestamp of the speaker's most recent restart."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="last_restart")

    @property
    def native_value(self) -> datetime | None:
        """Return the UTC timestamp of the last restart."""
        return self.coordinator.last_restart


class MultiroomRoleSensor(UrbanearsEntity, SensorEntity):
    """Current multiroom group role (solo, member, or leader)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = MULTIROOM_ROLE_OPTIONS

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="multiroom_role")

    @property
    def native_value(self) -> str | None:
        """Return the current multiroom role."""
        if self.coordinator.int_value(NODE_GROUP_STATE) is None:
            return None
        role = self.coordinator.group_role_name
        return role if role in MULTIROOM_ROLE_OPTIONS else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return group metadata and discovered peer speakers."""
        return {
            "group_id": self.coordinator.group_id,
            "group_master_volume": self.coordinator.group_master_volume,
            "peer_speakers": list(self.coordinator.peers),
        }


class CrashReportsCountSensor(UrbanearsEntity, SensorEntity):
    """Number of incident/crash reports currently stored on the speaker."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="crash_reports")

    @property
    def native_value(self) -> int | None:
        """Return the count of stored crash reports."""
        if self.coordinator.last_diagnostics_run is None:
            return None
        return self.coordinator.incidents_count


class DiagnosticStatusSensor(UrbanearsEntity, SensorEntity):
    """Aggregated Wi-Fi and crash-report health status."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = DIAGNOSTIC_STATUS_OPTIONS

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="diagnostic_status")

    @property
    def native_value(self) -> str | None:
        """Return the highest-severity diagnostic status."""
        status = self.coordinator.diagnostics_summary.get("status")
        if isinstance(status, str) and status in DIAGNOSTIC_STATUS_OPTIONS:
            return status
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return redacted diagnostic summary and remediation advice (no raw logs/PII)."""
        summary = self.coordinator.diagnostics_summary
        return {
            "summary": list(summary.get("summary", [])),
            "advice": list(summary.get("advice", [])),
            "codes": list(summary.get("codes", [])),
            "reports_analyzed": summary.get("reports_analyzed", 0),
            "last_run": (
                self.coordinator.last_diagnostics_run.isoformat()
                if self.coordinator.last_diagnostics_run is not None
                else None
            ),
        }
