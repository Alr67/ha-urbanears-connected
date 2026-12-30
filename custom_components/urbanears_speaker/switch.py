"""Switch entities for Urbanears Connected speakers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import NODE_TRANSPORT_OPTIMISATION
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the transport optimisation switch entity."""
    async_add_entities([TransportOptimisationSwitch(entry.runtime_data)])


class TransportOptimisationSwitch(UrbanearsEntity, SwitchEntity):
    """Switch toggling Frontier Silicon multiroom transport optimisation."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="transport_optimisation")

    @property
    def is_on(self) -> bool | None:
        """Return True when transport optimisation is enabled."""
        val = self.coordinator.int_value(NODE_TRANSPORT_OPTIMISATION)
        return None if val is None else bool(val)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable multiroom transport optimisation."""
        if self.is_on is True:
            return
        await self.coordinator.async_set(NODE_TRANSPORT_OPTIMISATION, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable multiroom transport optimisation."""
        if self.is_on is False:
            return
        await self.coordinator.async_set(NODE_TRANSPORT_OPTIMISATION, 0)
