"""Button entities for Urbanears Connected speakers."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import UrbanearsConfigEntry, UrbanearsCoordinator
from .entity import UrbanearsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UrbanearsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Bluetooth pairing and diagnostics button entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            BluetoothPairingButton(coordinator),
            SavePresetButton(coordinator),
            DeletePresetButton(coordinator),
            RunDiagnosticsButton(coordinator),
        ]
    )


class BluetoothPairingButton(UrbanearsEntity, ButtonEntity):
    """Button that switches to Bluetooth and starts discoverable pairing mode."""

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="bluetooth_pairing")

    async def async_press(self) -> None:
        """Start Bluetooth pairing mode on the speaker."""
        await self.coordinator.async_start_bluetooth_pairing()


class SavePresetButton(UrbanearsEntity, ButtonEntity):
    """Button that saves the currently playing station/playlist into the chosen preset slot."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="save_preset")

    async def async_press(self) -> None:
        """Save current playback to the selected preset slot."""
        await self.coordinator.async_save_preset(self.coordinator.selected_preset_slot)


class DeletePresetButton(UrbanearsEntity, ButtonEntity):
    """Button that clears the chosen preset slot."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="delete_preset")

    async def async_press(self) -> None:
        """Delete the selected preset slot."""
        await self.coordinator.async_delete_preset(
            self.coordinator.selected_preset_slot
        )


class RunDiagnosticsButton(UrbanearsEntity, ButtonEntity):
    """Button that triggers an immediate Wi-Fi and crash report diagnostic scan."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="run_diagnostics")

    async def async_press(self) -> None:
        """Run speaker diagnostics now."""
        await self.coordinator.async_run_diagnostics(force=True)
