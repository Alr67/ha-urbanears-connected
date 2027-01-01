"""Domain services for Urbanears Connected speakers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service as service_helper,
)

try:
    from homeassistant.const import ENTITY_MATCH_ALL
except ImportError:  # pragma: no cover - lightweight test stub fallback
    ENTITY_MATCH_ALL = "all"

try:  # Home Assistant 2025.9+ moved target resolution to helpers.target.
    from homeassistant.helpers.target import (
        TargetSelection,
        async_extract_referenced_entity_ids as _extract_from_target,
    )

    def _extract_referenced_entity_ids(hass: HomeAssistant, call: ServiceCall) -> Any:
        return _extract_from_target(hass, TargetSelection(call.data))

except ImportError:  # pragma: no cover - older Home Assistant releases

    def _extract_referenced_entity_ids(hass: HomeAssistant, call: ServiceCall) -> Any:
        return service_helper.async_extract_referenced_entity_ids(hass, call)


from .const import DOMAIN, NODE_FRIENDLY_NAME, PRESET_SLOTS
from .coordinator import UrbanearsCoordinator
from .crash_reports import redact_private

SERVICE_PLAY_PRESET = "play_preset"
SERVICE_SAVE_PRESET = "save_preset"
SERVICE_DELETE_PRESET = "delete_preset"
SERVICE_RUN_DIAGNOSTICS = "run_diagnostics"

ATTR_SLOT = "slot"

_SLOT_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_SLOT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=PRESET_SLOTS)
        )
    }
)
_DIAGNOSTICS_SCHEMA = cv.make_entity_service_schema({})


def _resolve_all_loaded_targets(
    hass: HomeAssistant,
) -> list[tuple[str, UrbanearsCoordinator]]:
    """Return all loaded Urbanears speakers for ENTITY_MATCH_ALL targeting."""
    ent_reg = er.async_get(hass)
    get_ent_id = getattr(ent_reg, "async_get_entity_id", None)
    targets: list[tuple[str, UrbanearsCoordinator]] = []

    for config_entry in hass.config_entries.async_entries(DOMAIN):
        if config_entry.state is not ConfigEntryState.LOADED:
            continue
        coord = getattr(config_entry, "runtime_data", None)
        if not isinstance(coord, UrbanearsCoordinator):
            continue
        ent_id = (
            get_ent_id("media_player", DOMAIN, coord.info.radio_id)
            if callable(get_ent_id)
            else None
        )
        targets.append((ent_id or f"media_player.{config_entry.entry_id}", coord))

    if not targets:
        raise ServiceValidationError(
            "No loaded Urbanears speaker matched the specified target"
        )
    return targets


def _resolve_targets(
    hass: HomeAssistant, call: ServiceCall
) -> list[tuple[str, UrbanearsCoordinator]]:
    """Resolve targeted media_player entities to loaded speaker coordinators."""
    raw_entity_id = call.data.get("entity_id")
    if raw_entity_id == ENTITY_MATCH_ALL or (
        isinstance(raw_entity_id, (list, tuple, set))
        and ENTITY_MATCH_ALL in raw_entity_id
    ):
        return _resolve_all_loaded_targets(hass)

    selected = _extract_referenced_entity_ids(hass, call)
    entity_ids = list(
        dict.fromkeys([*selected.referenced, *selected.indirectly_referenced])
    )
    if ENTITY_MATCH_ALL in entity_ids:
        return _resolve_all_loaded_targets(hass)
    if not entity_ids:
        raise ServiceValidationError("No Urbanears speaker entity was targeted")

    ent_reg = er.async_get(hass)
    seen_entries: set[str] = set()
    targets: list[tuple[str, UrbanearsCoordinator]] = []

    for entity_id in entity_ids:
        reg_entry = ent_reg.async_get(entity_id)
        if (
            reg_entry is None
            or reg_entry.platform != DOMAIN
            or reg_entry.config_entry_id is None
        ):
            continue
        if reg_entry.domain != "media_player":
            continue
        if reg_entry.config_entry_id in seen_entries:
            continue

        config_entry = hass.config_entries.async_get_entry(reg_entry.config_entry_id)
        if (
            config_entry is None
            or config_entry.state is not ConfigEntryState.LOADED
            or not isinstance(
                getattr(config_entry, "runtime_data", None), UrbanearsCoordinator
            )
        ):
            continue

        seen_entries.add(reg_entry.config_entry_id)
        targets.append((entity_id, config_entry.runtime_data))

    if not targets:
        raise ServiceValidationError(
            "No loaded Urbanears speaker matched the specified target"
        )
    return targets


async def _async_run_on_targets(
    targets: list[tuple[str, UrbanearsCoordinator]],
    action: Callable[[UrbanearsCoordinator], Awaitable[Any]],
) -> None:
    """Execute an action concurrently across targets, raising combined errors if any fail."""
    outcomes = await asyncio.gather(
        *(action(coordinator) for _, coordinator in targets),
        return_exceptions=True,
    )
    errors: list[str] = []
    for (entity_id, _), outcome in zip(targets, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            errors.append(f"{entity_id}: {outcome}")
    if errors:
        raise HomeAssistantError("; ".join(errors))


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register domain services for Urbanears Connected speakers."""

    async def _handle_play_preset(call: ServiceCall) -> None:
        slot_zero_based = int(call.data[ATTR_SLOT]) - 1
        targets = _resolve_targets(hass, call)
        await _async_run_on_targets(
            targets, lambda coord: coord.async_play_preset(slot_zero_based)
        )

    async def _handle_save_preset(call: ServiceCall) -> None:
        slot_zero_based = int(call.data[ATTR_SLOT]) - 1
        targets = _resolve_targets(hass, call)
        await _async_run_on_targets(
            targets, lambda coord: coord.async_save_preset(slot_zero_based)
        )

    async def _handle_delete_preset(call: ServiceCall) -> None:
        slot_zero_based = int(call.data[ATTR_SLOT]) - 1
        targets = _resolve_targets(hass, call)
        await _async_run_on_targets(
            targets, lambda coord: coord.async_delete_preset(slot_zero_based)
        )

    async def _run_one_diagnostics(
        entity_id: str, coordinator: UrbanearsCoordinator
    ) -> tuple[str, dict[str, Any]]:
        summary = await coordinator.async_run_diagnostics(force=True)
        return (
            entity_id,
            redact_private(
                {
                    "speaker": coordinator.text_value(NODE_FRIENDLY_NAME)
                    or coordinator.info.friendly_name,
                    "model": coordinator.info.model,
                    "firmware": coordinator.info.firmware,
                    "rssi_percent": coordinator.rssi_percent,
                    "rssi_dbm": coordinator.rssi_dbm,
                    "uptime_seconds": coordinator.uptime_seconds,
                    "incidents_count": coordinator.incidents_count,
                    "diagnostics": summary,
                }
            ),
        )

    async def _handle_run_diagnostics(call: ServiceCall) -> ServiceResponse:
        targets = _resolve_targets(hass, call)
        outcomes = await asyncio.gather(
            *(
                _run_one_diagnostics(entity_id, coordinator)
                for entity_id, coordinator in targets
            ),
            return_exceptions=True,
        )
        results: dict[str, Any] = {}
        errors: list[str] = []
        for (entity_id, coordinator), outcome in zip(targets, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                errors.append(f"{entity_id}: {outcome}")
                results[entity_id] = redact_private(
                    {
                        "speaker": coordinator.text_value(NODE_FRIENDLY_NAME)
                        or coordinator.info.friendly_name,
                        "error": str(outcome),
                    }
                )
            else:
                _, payload = outcome
                results[entity_id] = payload
        if call.return_response:
            return results
        if errors:
            raise HomeAssistantError("; ".join(errors))
        return None

    if not hass.services.has_service(DOMAIN, SERVICE_PLAY_PRESET):
        hass.services.async_register(
            DOMAIN,
            SERVICE_PLAY_PRESET,
            _handle_play_preset,
            schema=_SLOT_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_SAVE_PRESET):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SAVE_PRESET,
            _handle_save_preset,
            schema=_SLOT_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_DELETE_PRESET):
        hass.services.async_register(
            DOMAIN,
            SERVICE_DELETE_PRESET,
            _handle_delete_preset,
            schema=_SLOT_SCHEMA,
        )

    if not hass.services.has_service(DOMAIN, SERVICE_RUN_DIAGNOSTICS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_RUN_DIAGNOSTICS,
            _handle_run_diagnostics,
            schema=_DIAGNOSTICS_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )
