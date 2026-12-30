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


class RunDiagnosticsButton(UrbanearsEntity, ButtonEntity):
    """Button that triggers an immediate Wi-Fi and crash report diagnostic scan."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: UrbanearsCoordinator) -> None:
        super().__init__(coordinator, key="run_diagnostics")

    async def async_press(self) -> None:
        """Run speaker diagnostics now."""
        await self.coordinator.async_run_diagnostics(force=True)
