"""nRF24 Gateway: learn and re-broadcast 2.4 GHz remote codes over a USB serial bridge."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .const import (
    ATTR_ADDR,
    ATTR_CH,
    ATTR_CRC,
    ATTR_NAME,
    ATTR_PAYLOAD,
    ATTR_RATE,
    ATTR_REPEAT,
    ATTR_TIMEOUT_MS,
    CONF_BAUDRATE,
    CONF_SERIAL_PORT,
    DEFAULT_BAUDRATE,
    DEFAULT_CHANNEL,
    DEFAULT_LEARN_TIMEOUT_MS,
    DEFAULT_REPEAT,
    DOMAIN,
    MAX_CHANNEL,
    MAX_REPEAT,
    MAX_TIMEOUT_MS,
    MIN_CHANNEL,
    MIN_TIMEOUT_MS,
    RATES,
    SERVICE_DELETE_CODE,
    SERVICE_LEARN,
    SERVICE_SAVE_CODE,
    SERVICE_SEND_RAW,
    code_unique_id,
    signal_code_added,
)
from .gateway import CannotConnect, Gateway, RFCode
from .store import CodeLibrary

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class NRF24RuntimeData:
    """Objects owned by the config entry."""

    gateway: Gateway
    library: CodeLibrary


type NRF24ConfigEntry = ConfigEntry[NRF24RuntimeData]


# --------------------------------------------------------------------- setup


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services (once, independent of the config entry)."""
    _async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: NRF24ConfigEntry) -> bool:
    """Open the serial port and set up entities."""
    gateway = Gateway(
        hass,
        entry.data[CONF_SERIAL_PORT],
        entry.data.get(CONF_BAUDRATE, DEFAULT_BAUDRATE),
        entry.entry_id,
    )
    try:
        await gateway.async_connect()
    except CannotConnect as err:
        raise ConfigEntryNotReady(str(err)) from err

    library = CodeLibrary(hass, entry.entry_id)
    try:
        await library.async_load()
    except Exception:
        await gateway.async_close()
        raise

    entry.runtime_data = NRF24RuntimeData(gateway=gateway, library=library)
    gateway.async_start(entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: NRF24ConfigEntry) -> bool:
    """Unload entities and close the serial port."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.gateway.async_stop()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: NRF24ConfigEntry) -> None:
    """Delete the code library when the integration is removed."""
    await CodeLibrary(hass, entry.entry_id).async_remove_storage()


# ------------------------------------------------------------------ services


def _hex_bytes(min_bytes: int, max_bytes: int):
    """Validator: hex string of min..max bytes, normalised to uppercase."""

    def validate(value: Any) -> str:
        text = re.sub(r"[\s:]", "", str(value)).upper()
        if text.startswith("0X"):
            text = text[2:]
        if not text or len(text) % 2 or not re.fullmatch(r"[0-9A-F]+", text):
            raise vol.Invalid("must be an even-length hex string, e.g. 'A1B2C3'")
        if not min_bytes <= len(text) // 2 <= max_bytes:
            raise vol.Invalid(f"must be {min_bytes}-{max_bytes} bytes")
        return text

    return validate


_CHANNEL = vol.All(vol.Coerce(int), vol.Range(min=MIN_CHANNEL, max=MAX_CHANNEL))

LEARN_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CH, default=DEFAULT_CHANNEL): _CHANNEL,
        vol.Optional(ATTR_TIMEOUT_MS, default=DEFAULT_LEARN_TIMEOUT_MS): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_TIMEOUT_MS, max=MAX_TIMEOUT_MS)
        ),
    }
)

_NAME = vol.All(cv.string, vol.Strip, vol.Length(min=1, max=64))

SAVE_CODE_SCHEMA = vol.Schema({vol.Required(ATTR_NAME): _NAME})
DELETE_CODE_SCHEMA = vol.Schema({vol.Required(ATTR_NAME): _NAME})

SEND_RAW_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CH): _CHANNEL,
        vol.Required(ATTR_RATE): vol.All(cv.string, vol.Upper, vol.In(RATES)),
        vol.Required(ATTR_ADDR): _hex_bytes(2, 5),
        vol.Required(ATTR_PAYLOAD): _hex_bytes(1, 32),
        vol.Optional(ATTR_REPEAT, default=DEFAULT_REPEAT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_REPEAT)
        ),
        vol.Optional(ATTR_CRC, default=0): vol.All(vol.Coerce(int), vol.In((0, 1, 2))),
    }
)


def _loaded_entry(hass: HomeAssistant) -> NRF24ConfigEntry:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry
    raise ServiceValidationError("nRF24 Gateway is not set up or not connected")


def _async_register_services(hass: HomeAssistant) -> None:
    async def learn(call: ServiceCall) -> ServiceResponse:
        gateway = _loaded_entry(hass).runtime_data.gateway
        learned = await gateway.async_learn(call.data[ATTR_CH], call.data[ATTR_TIMEOUT_MS])
        if learned is None:
            return {"found": False}
        return {"found": True, **learned.as_attributes()}

    async def save_code(call: ServiceCall) -> None:
        entry = _loaded_entry(hass)
        data = entry.runtime_data
        name: str = call.data[ATTR_NAME]
        if not slugify(name):
            raise ServiceValidationError(f"'{name}' is not a usable name")
        if data.gateway.last_learned is None:
            raise ServiceValidationError("Nothing learned yet; run nrf24_gateway.learn first")
        if (existing := data.library.find(name)) is not None:
            raise ServiceValidationError(
                f"A code named '{existing}' already exists; delete it first"
            )
        await data.library.async_add(name, data.gateway.last_learned.code)
        async_dispatcher_send(hass, signal_code_added(entry.entry_id), name)

    async def delete_code(call: ServiceCall) -> None:
        entry = _loaded_entry(hass)
        library = entry.runtime_data.library
        stored = library.find(call.data[ATTR_NAME])
        if stored is None:
            raise ServiceValidationError(f"No saved code named '{call.data[ATTR_NAME]}'")
        await library.async_delete(stored)
        ent_reg = er.async_get(hass)
        if entity_id := ent_reg.async_get_entity_id(
            Platform.BUTTON, DOMAIN, code_unique_id(entry.entry_id, slugify(stored))
        ):
            ent_reg.async_remove(entity_id)

    async def send_raw(call: ServiceCall) -> None:
        gateway = _loaded_entry(hass).runtime_data.gateway
        code = RFCode(
            ch=call.data[ATTR_CH],
            rate=call.data[ATTR_RATE],
            addr=call.data[ATTR_ADDR],
            payload=call.data[ATTR_PAYLOAD],
            crc=call.data[ATTR_CRC],
        )
        await gateway.async_send(code, call.data[ATTR_REPEAT])

    hass.services.async_register(
        DOMAIN, SERVICE_LEARN, learn, schema=LEARN_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_SAVE_CODE, save_code, schema=SAVE_CODE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_DELETE_CODE, delete_code, schema=DELETE_CODE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SEND_RAW, send_raw, schema=SEND_RAW_SCHEMA)
