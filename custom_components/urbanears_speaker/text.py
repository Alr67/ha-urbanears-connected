"""Text entities for Urbanears Connected speakers."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import NODE_FRIENDLY_NAME
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the speaker friendly name text entity."""
    async_add_entities([SpeakerNameText(entry.runtime_data)])


class SpeakerNameText(UrbanearsEntity, TextEntity):
    """Editable speaker friendly name stored on the device."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min = 1
    _attr_native_max = 32

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="speaker_name")

    @property
    def native_value(self) -> str | None:
        """Return the speaker's current friendly name."""
        return self.coordinator.text_value(NODE_FRIENDLY_NAME)

    async def async_set_value(self, value: str) -> None:
        """Update the speaker's friendly name."""
        cleaned = value.strip()
        if not self._attr_native_min <= len(cleaned) <= self._attr_native_max:
            raise HomeAssistantError(
                f"Speaker name must be between {self._attr_native_min} and "
                f"{self._attr_native_max} characters"
            )
        await self.coordinator.async_set(NODE_FRIENDLY_NAME, cleaned)
