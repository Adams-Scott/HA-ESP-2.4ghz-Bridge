"""Config flow for nRF24 Gateway."""

from __future__ import annotations

import os
from typing import Any

from serial.tools import list_ports
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import (
    CONF_BAUDRATE,
    CONF_SERIAL_PORT,
    DEFAULT_BAUDRATE,
    DOMAIN,
    SERIAL_BY_ID_DIR,
)
from .gateway import CannotConnect, Gateway

MANUAL_PATH = "__manual__"

_BAUDRATE = vol.All(vol.Coerce(int), vol.Range(min=1200, max=4000000))


def _list_ports() -> dict[str, str]:
    """Return {path: label}, /dev/serial/by-id paths first (blocking)."""
    by_id: dict[str, str] = {}
    try:
        for name in sorted(os.listdir(SERIAL_BY_ID_DIR)):
            path = os.path.join(SERIAL_BY_ID_DIR, name)
            by_id.setdefault(os.path.realpath(path), path)
    except OSError:
        pass

    stable: dict[str, str] = {}
    other: dict[str, str] = {}
    seen: set[str] = set()
    for port in sorted(list_ports.comports(), key=lambda p: p.device):
        real = os.path.realpath(port.device)
        seen.add(real)
        path = by_id.get(real, port.device)
        details = [
            d
            for d in (port.description, port.manufacturer)
            if d and d != "n/a" and d not in path
        ]
        label = f"{path} — {', '.join(dict.fromkeys(details))}" if details else path
        (stable if path.startswith(SERIAL_BY_ID_DIR) else other)[path] = label
    for real, path in by_id.items():
        if real not in seen:
            stable[path] = path
    return {**stable, **other}


class NRF24GatewayConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick the serial port the D1 mini is on."""

    VERSION = 1

    async def _async_probe(self, port: str, baudrate: int) -> dict[str, str]:
        gateway = Gateway(self.hass, port, baudrate, "config_flow_probe")
        try:
            await gateway.async_connect()
        except CannotConnect:
            return {"base": "cannot_connect"}
        finally:
            await gateway.async_close()
        return {}

    def _async_create(self, port: str, baudrate: int) -> ConfigFlowResult:
        return self.async_create_entry(
            title="nRF24 Gateway",
            data={CONF_SERIAL_PORT: port, CONF_BAUDRATE: baudrate},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose from detected ports."""
        errors: dict[str, str] = {}
        if user_input is not None:
            port = user_input[CONF_SERIAL_PORT]
            if port == MANUAL_PATH:
                return await self.async_step_manual()
            errors = await self._async_probe(port, user_input[CONF_BAUDRATE])
            if not errors:
                return self._async_create(port, user_input[CONF_BAUDRATE])

        ports = await self.hass.async_add_executor_job(_list_ports)
        if not ports:
            return await self.async_step_manual()

        options = {**ports, MANUAL_PATH: "Enter path manually…"}
        default = next(iter(ports))
        if user_input is not None and user_input[CONF_SERIAL_PORT] in options:
            default = user_input[CONF_SERIAL_PORT]
        schema = vol.Schema(
            {
                vol.Required(CONF_SERIAL_PORT, default=default): vol.In(options),
                vol.Required(CONF_BAUDRATE, default=DEFAULT_BAUDRATE): _BAUDRATE,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Type a device path."""
        errors: dict[str, str] = {}
        port = f"{SERIAL_BY_ID_DIR}/"
        if user_input is not None:
            port = user_input[CONF_SERIAL_PORT].strip()
            errors = await self._async_probe(port, user_input[CONF_BAUDRATE])
            if not errors:
                return self._async_create(port, user_input[CONF_BAUDRATE])

        schema = vol.Schema(
            {
                vol.Required(CONF_SERIAL_PORT, default=port): str,
                vol.Required(CONF_BAUDRATE, default=DEFAULT_BAUDRATE): _BAUDRATE,
            }
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)
