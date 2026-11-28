"""Persistent library of saved RF codes."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify

from .const import DOMAIN, STORAGE_VERSION
from .gateway import RFCode

_LOGGER = logging.getLogger(__name__)


class CodeLibrary:
    """Saved codes, keyed by display name, persisted with Store (version 1)."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.codes"
        )
        self._data: dict[str, dict[str, Any]] = {}
        self.codes: dict[str, RFCode] = {}

    async def async_load(self) -> None:
        """Load the library from disk."""
        data = await self._store.async_load() or {}
        for name, raw in (data.get("codes") or {}).items():
            try:
                self.codes[name] = RFCode.from_dict(raw)
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.warning("Skipping invalid saved code %r: %s", name, err)
                continue
            self._data[name] = raw

    def find(self, name: str) -> str | None:
        """Return the stored name matching name (case/punctuation-insensitive)."""
        wanted = slugify(name)
        for stored in self.codes:
            if slugify(stored) == wanted:
                return stored
        return None

    async def async_add(self, name: str, code: RFCode) -> None:
        """Save a code under name."""
        self.codes[name] = code
        self._data[name] = {**code.as_dict(), "saved_at": dt_util.utcnow().isoformat()}
        await self._store.async_save({"codes": self._data})

    async def async_delete(self, name: str) -> None:
        """Delete a saved code."""
        self.codes.pop(name, None)
        self._data.pop(name, None)
        await self._store.async_save({"codes": self._data})

    async def async_remove_storage(self) -> None:
        """Delete the storage file (config entry removed)."""
        await self._store.async_remove()
