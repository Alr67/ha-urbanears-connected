"""Select entities for Urbanears Connected speakers (Equalizer and Presets)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import NODE_NAV_CURRENT_PRESET, PRESET_SLOTS
from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up equalizer and preset select entities."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = []
    if coordinator.info.eq_presets:
        entities.append(EqualizerSelect(coordinator))
    entities.extend([PresetSelect(coordinator), PresetSlotSelect(coordinator)])
    async_add_entities(entities)


class EqualizerSelect(UrbanearsEntity, SelectEntity):
    """Dropdown selector for the speaker's equalizer presets."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="equalizer")

    @property
    def options(self) -> list[str]:
        """Return all available equalizer preset labels."""
        return [preset.label for preset in self.coordinator.info.eq_presets]

    @property
    def current_option(self) -> str | None:
        """Return the active equalizer preset label."""
        preset = self.coordinator.current_eq_preset
        return preset.label if preset is not None else None

    async def async_select_option(self, option: str) -> None:
        """Select an equalizer preset."""
        await self.coordinator.async_set_eq_preset(option)


class PresetSelect(UrbanearsEntity, SelectEntity):
    """Dropdown selector for playing stored speaker presets 1–7."""

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="preset")

    @staticmethod
    def _format_option(slot_zero_based: int, name: str) -> str:
        return f"{slot_zero_based + 1}: {name}"

    @property
    def options(self) -> list[str]:
        """Return formatted labels for all stored presets."""
        return [
            self._format_option(
                slot,
                str(self.coordinator.presets[slot].get("name") or f"Preset {slot + 1}"),
            )
            for slot in sorted(self.coordinator.presets)
        ]

    @property
    def current_option(self) -> str | None:
        """Return the currently active preset, if any."""
        if not self.coordinator.is_on:
            return None
        slot = self.coordinator.int_value(NODE_NAV_CURRENT_PRESET)
        if slot is None or slot not in self.coordinator.presets:
            return None
        name = str(self.coordinator.presets[slot].get("name") or f"Preset {slot + 1}")
        return self._format_option(slot, name)

    async def async_select_option(self, option: str) -> None:
        """Play the selected preset slot."""
        prefix, _, _ = option.partition(":")
        try:
            slot_display = int(prefix.strip())
        except ValueError as err:
            raise HomeAssistantError(f"Invalid preset selection '{option}'") from err

        slot_zero_based = slot_display - 1
        if slot_zero_based not in self.coordinator.presets:
            raise HomeAssistantError(
                f"Preset slot {slot_display} is not stored on this speaker"
            )
        await self.coordinator.async_play_preset(slot_zero_based)


class PresetSlotSelect(UrbanearsEntity, SelectEntity):
    """Configuration selector choosing which hardware preset slot (1-7) to save or delete."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="preset_slot")

    def _format_slot(self, slot_zero_based: int) -> str:
        preset = self.coordinator.presets.get(slot_zero_based)
        name = str(preset.get("name") or "").strip() if preset else ""
        label = name or "Empty"
        return f"{slot_zero_based + 1}: {label}"

    @property
    def options(self) -> list[str]:
        """Return all 7 hardware preset slots with their current contents."""
        return [self._format_slot(slot) for slot in range(PRESET_SLOTS)]

    @property
    def current_option(self) -> str:
        """Return the currently targeted preset slot."""
        slot = min(max(self.coordinator.selected_preset_slot, 0), PRESET_SLOTS - 1)
        return self._format_slot(slot)

    async def async_select_option(self, option: str) -> None:
        """Choose the target preset slot for Save/Delete buttons."""
        prefix, _, _ = option.partition(":")
        try:
            slot_display = int(prefix.strip())
        except ValueError as err:
            raise HomeAssistantError(f"Invalid preset slot '{option}'") from err
        if not 1 <= slot_display <= PRESET_SLOTS:
            raise HomeAssistantError(
                f"Preset slot must be between 1 and {PRESET_SLOTS}"
            )
        self.coordinator.selected_preset_slot = slot_display - 1
        self.async_write_ha_state()
