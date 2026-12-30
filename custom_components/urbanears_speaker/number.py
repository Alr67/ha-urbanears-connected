"""Number entities for Urbanears Connected speakers (EQ bands and LED brightness)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CUSTOM_EQ_LABEL, NODE_LED_INTENSITY
from .coordinator import EqBandInfo, UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1

KNOWN_EQ_BAND_KEYS: frozenset[str] = frozenset({"bass", "treble"})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up equalizer band and optional LED brightness number entities."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = [
        EqBandNumber(coordinator, band)
        for band in coordinator.info.eq_bands
        if band.minimum < band.maximum
    ]
    if coordinator.info.led_supported:
        entities.append(LedBrightnessNumber(coordinator))
    async_add_entities(entities)


class EqBandNumber(UrbanearsEntity, NumberEntity):
    """Slider controlling a custom equalizer band (such as Bass or Treble)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER
    _attr_native_step = 1.0

    def __init__(self, coordinator: UrbanearsCoordinator, band: EqBandInfo) -> None:
        normalized = band.label.strip().lower().replace(" ", "_")
        if normalized in KNOWN_EQ_BAND_KEYS:
            super().__init__(coordinator, key=normalized)
        else:
            super().__init__(coordinator, key=f"eq_band_{band.index}")
            self._attr_name = band.label
            self._attr_translation_key = None
        self._band = band
        self._attr_native_min_value = float(band.minimum)
        self._attr_native_max_value = float(band.maximum)

    @property
    def available(self) -> bool:
        """Enable Bass/Treble sliders only when 'My EQ' is the active preset."""
        if not super().available:
            return False
        preset = self.coordinator.current_eq_preset
        if preset is None:
            return True
        return preset.label.casefold() == CUSTOM_EQ_LABEL.casefold()

    @property
    def native_value(self) -> float | None:
        """Return the current level of this EQ band."""
        val = self.coordinator.int_value(self._band.node)
        return float(val) if val is not None else None

    async def async_set_native_value(self, value: float) -> None:
        """Set this EQ band level (automatically selects 'My EQ')."""
        await self.coordinator.async_set_eq_band(self._band, round(value))


class LedBrightnessNumber(UrbanearsEntity, NumberEntity):
    """Slider controlling the speaker's front-panel LED brightness."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 0.0
    _attr_native_step = 1.0

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="led_brightness")
        self._attr_native_max_value = float(max(coordinator.info.led_steps - 1, 1))

    @property
    def native_value(self) -> float | None:
        """Return the current LED intensity step."""
        val = self.coordinator.int_value(NODE_LED_INTENSITY)
        return float(val) if val is not None else None

    async def async_set_native_value(self, value: float) -> None:
        """Set the front-panel LED intensity."""
        await self.coordinator.async_set_led_brightness(round(value))
