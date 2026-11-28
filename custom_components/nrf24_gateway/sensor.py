"""Last learned code sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NRF24ConfigEntry
from .entity import NRF24Entity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NRF24ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor."""
    async_add_entities([LastLearnedSensor(entry)])


class LastLearnedSensor(NRF24Entity, SensorEntity):
    """State: '<id> @ HH:MM:SS'; attributes: ch/rate/addr/payload/len/count."""

    _attr_translation_key = "last_learned"
    _attr_icon = "mdi:remote"

    def __init__(self, entry: NRF24ConfigEntry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_last_learned"

    @property
    def native_value(self) -> str | None:
        learned = self._gateway.last_learned
        return learned.state if learned else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        learned = self._gateway.last_learned
        return learned.as_attributes() if learned else None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self._gateway.signal_learned, self.async_write_ha_state
            )
        )
