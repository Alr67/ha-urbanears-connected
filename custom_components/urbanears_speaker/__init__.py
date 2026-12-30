"""The Urbanears Connected speaker integration."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CONF_PIN, DEFAULT_PIN, DOMAIN
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .fsapi import FsApiError, UrbanearsApi
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.TEXT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Urbanears Connected integration."""
    await async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: UrbanearsConfigEntry
) -> bool:
    """Set up an Urbanears Connected speaker from a config entry."""
    host = entry.data[CONF_HOST]
    pin = entry.data.get(CONF_PIN, DEFAULT_PIN)

    try:
        api = UrbanearsApi(async_get_clientsession(hass), host, pin)
    except FsApiError as err:
        raise ConfigEntryNotReady(f"Invalid speaker host: {err}") from err

    coordinator = UrbanearsCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: UrbanearsConfigEntry
) -> None:
    """Reload the config entry when its options or configuration change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: UrbanearsConfigEntry
) -> bool:
    """Unload a config entry."""
    coordinator = getattr(entry, "runtime_data", None)
    if isinstance(coordinator, UrbanearsCoordinator) and coordinator._health_task is not None:
        if not coordinator._health_task.done():
            coordinator._health_task.cancel()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: UrbanearsConfigEntry
) -> None:
    """Clean up Repairs issues when a config entry is removed."""
    ir.async_delete_issue(hass, DOMAIN, f"wifi_instability_{entry.entry_id}")
