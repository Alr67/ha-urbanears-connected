"""Base entity class for Urbanears Connected speakers."""

from __future__ import annotations

import re

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, NODE_FRIENDLY_NAME
from .coordinator import UrbanearsCoordinator

_MAC_RE = re.compile(
    r"^(?:[0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5}|[0-9a-fA-F]{12})$"
)


class UrbanearsEntity(CoordinatorEntity[UrbanearsCoordinator]):
    """Common base class for all Urbanears Connected entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: UrbanearsCoordinator,
        key: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        radio_id = coordinator.info.radio_id
        self._attr_unique_id = f"{radio_id}_{key}" if key else radio_id
        if key is not None:
            self._attr_translation_key = key

        connections = set()
        if _MAC_RE.match(radio_id):
            connections.add((CONNECTION_NETWORK_MAC, format_mac(radio_id)))

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, radio_id)},
            connections=connections,
            manufacturer="Urbanears",
            model=coordinator.info.model,
            name=coordinator.text_value(NODE_FRIENDLY_NAME)
            or coordinator.info.friendly_name,
            sw_version=coordinator.info.firmware,
        )
