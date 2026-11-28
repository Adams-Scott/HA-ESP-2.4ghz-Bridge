"""Constants for the nRF24 Gateway integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "nrf24_gateway"

CONF_SERIAL_PORT: Final = "serial_port"
CONF_BAUDRATE: Final = "baudrate"

DEFAULT_BAUDRATE: Final = 115200
DEFAULT_CHANNEL: Final = 37  # 2437 MHz (Lumi Legend remote)
DEFAULT_LEARN_TIMEOUT_MS: Final = 15000
DEFAULT_REPEAT: Final = 5

MIN_CHANNEL: Final = 0
MAX_CHANNEL: Final = 125
MIN_TIMEOUT_MS: Final = 500
MAX_TIMEOUT_MS: Final = 120000
MAX_REPEAT: Final = 50

RATES: Final = ("1M", "2M", "250K")

SERIAL_BY_ID_DIR: Final = "/dev/serial/by-id"

# Services
SERVICE_LEARN: Final = "learn"
SERVICE_SAVE_CODE: Final = "save_code"
SERVICE_SEND_RAW: Final = "send_raw"
SERVICE_DELETE_CODE: Final = "delete_code"

ATTR_CH: Final = "ch"
ATTR_RATE: Final = "rate"
ATTR_ADDR: Final = "addr"
ATTR_PAYLOAD: Final = "payload"
ATTR_LEN: Final = "len"
ATTR_REPEAT: Final = "repeat"
ATTR_CRC: Final = "crc"
ATTR_COUNT: Final = "count"
ATTR_TIMEOUT_MS: Final = "timeout_ms"
ATTR_NAME: Final = "name"
ATTR_LEARNED_AT: Final = "learned_at"
ATTR_CODE_ID: Final = "code_id"

# Storage
STORAGE_VERSION: Final = 1

# Serial link timing (seconds)
HANDSHAKE_ATTEMPTS: Final = 8  # opening the port resets the D1 mini, boot takes ~1-2 s
HANDSHAKE_INTERVAL: Final = 1.0
RECONNECT_MIN_DELAY: Final = 1.0
RECONNECT_MAX_DELAY: Final = 30.0
COMMAND_TIMEOUT: Final = 5.0
LEARN_GRACE: Final = 5.0


def signal_connection(entry_id: str) -> str:
    """Dispatcher signal: serial link went up or down."""
    return f"{DOMAIN}_{entry_id}_connection"


def signal_learned(entry_id: str) -> str:
    """Dispatcher signal: a new code was learned."""
    return f"{DOMAIN}_{entry_id}_learned"


def signal_code_added(entry_id: str) -> str:
    """Dispatcher signal: a code was saved to the library (arg: name)."""
    return f"{DOMAIN}_{entry_id}_code_added"


def code_unique_id(entry_id: str, slug: str) -> str:
    """Unique id of the broadcast button for a saved code."""
    return f"{entry_id}_code_{slug}"
