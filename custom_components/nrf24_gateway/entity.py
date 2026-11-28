"""Base entity for nRF24 Gateway."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN

if TYPE_CHECKING:
    from . import NRF24ConfigEntry


class NRF24Entity(Entity):
    """Entity attached to the gateway device; available while the serial link is up."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: NRF24ConfigEntry) -> None:
        self._entry = entry
        self._gateway = entry.runtime_data.gateway
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="nRF24 Gateway",
            manufacturer="DIY",
            model="Wemos D1 mini + nRF24L01+",
            sw_version=self._gateway.fw_version,
        )

    @property
    def available(self) -> bool:
        return self._gateway.connected

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._gateway.signal_connection, self.async_write_ha_state
            )
        )
