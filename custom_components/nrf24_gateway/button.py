"""Learn button and one broadcast button per saved code."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import NRF24ConfigEntry
from .const import DEFAULT_REPEAT, DOMAIN, SERVICE_LEARN, code_unique_id, signal_code_added
from .entity import NRF24Entity
from .gateway import GatewayError

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NRF24ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the Learn button, recreate saved-code buttons, and listen for new saves."""
    library = entry.runtime_data.library
    async_add_entities(
        [LearnButton(entry), *(CodeButton(entry, name) for name in library.codes)]
    )

    @callback
    def _async_code_added(name: str) -> None:
        async_add_entities([CodeButton(entry, name)])

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_code_added(entry.entry_id), _async_code_added)
    )


class LearnButton(NRF24Entity, ButtonEntity):
    """Starts a learn window (default channel and timeout)."""

    _attr_translation_key = "learn"
    _attr_icon = "mdi:radio-tower"

    def __init__(self, entry: NRF24ConfigEntry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_learn"

    async def async_press(self) -> None:
        # Fire-and-forget: the learn window runs for its full timeout and the
        # result lands on the "Last learned code" sensor.
        await self.hass.services.async_call(DOMAIN, SERVICE_LEARN, {}, blocking=False)


class CodeButton(NRF24Entity, ButtonEntity):
    """Broadcasts one saved code."""

    _attr_icon = "mdi:remote"

    def __init__(self, entry: NRF24ConfigEntry, name: str) -> None:
        super().__init__(entry)
        self._code_name = name
        self._library = entry.runtime_data.library
        self._attr_name = name
        self._attr_unique_id = code_unique_id(entry.entry_id, slugify(name))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        code = self._library.codes.get(self._code_name)
        return code.as_dict() if code else None

    async def async_press(self) -> None:
        code = self._library.codes.get(self._code_name)
        if code is None:
            raise GatewayError(f"Saved code '{self._code_name}' no longer exists")
        await self._gateway.async_send(code, DEFAULT_REPEAT)
