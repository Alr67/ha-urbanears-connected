"""Diagnostics support for Urbanears Connected speakers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_PIN
from .coordinator import UrbanearsConfigEntry
from .crash_reports import redact_private

TO_REDACT: set[str] = {"radio_id", "serial", CONF_HOST, CONF_PIN}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: UrbanearsConfigEntry
) -> dict[str, Any]:
    """Return privacy-redacted diagnostics for a config entry."""
    coordinator = entry.runtime_data

    redacted_info = redact_private(
        async_redact_data(asdict(coordinator.info), TO_REDACT)
    )
    redacted_state = redact_private(dict(coordinator.data or {}))
    preset_slots = {
        str(slot + 1): redact_private(preset)
        for slot, preset in sorted(coordinator.presets.items())
    }

    return {
        "info": redacted_info,
        "state": redacted_state,
        "preset_slots": preset_slots,
        "uptime_seconds": coordinator.uptime_seconds,
        "incidents_count": coordinator.incidents_count,
        "diagnostics_summary": redact_private(coordinator.diagnostics_summary),
    }
