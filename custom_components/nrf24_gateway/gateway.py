"""Serial client for the nRF24 Gateway firmware (line-delimited JSON)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import itertools
import json
import logging
from typing import Any

import serial
import serial_asyncio

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_ADDR,
    ATTR_CH,
    ATTR_CODE_ID,
    ATTR_COUNT,
    ATTR_CRC,
    ATTR_LEARNED_AT,
    ATTR_LEN,
    ATTR_PAYLOAD,
    ATTR_RATE,
    COMMAND_TIMEOUT,
    HANDSHAKE_ATTEMPTS,
    HANDSHAKE_INTERVAL,
    LEARN_GRACE,
    RATES,
    RECONNECT_MAX_DELAY,
    RECONNECT_MIN_DELAY,
    signal_connection,
    signal_learned,
)

_LOGGER = logging.getLogger(__name__)

_MAX_LINE = 4096


class GatewayError(HomeAssistantError):
    """A command could not be completed."""


class CannotConnect(GatewayError):
    """The serial port could not be opened or the firmware did not answer."""


@dataclass(frozen=True, slots=True)
class RFCode:
    """One transmittable packet."""

    ch: int
    rate: str
    addr: str
    payload: str
    crc: int = 0

    @property
    def length(self) -> int:
        """Payload length in bytes."""
        return len(self.payload) // 2

    @property
    def short_id(self) -> str:
        """Short, stable fingerprint for display."""
        raw = f"{self.ch}|{self.rate}|{self.addr}|{self.payload}|{self.crc}"
        return hashlib.sha1(raw.encode()).hexdigest()[:4].upper()

    def as_dict(self) -> dict[str, Any]:
        """Serialisable form (storage and attributes)."""
        return {
            ATTR_CH: self.ch,
            ATTR_RATE: self.rate,
            ATTR_ADDR: self.addr,
            ATTR_PAYLOAD: self.payload,
            ATTR_LEN: self.length,
            ATTR_CRC: self.crc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RFCode:
        """Build from stored data; raises ValueError/KeyError/TypeError if invalid."""
        rate = str(data[ATTR_RATE]).upper()
        if rate not in RATES:
            raise ValueError(f"unknown rate {rate}")
        addr = str(data[ATTR_ADDR]).upper()
        payload = str(data[ATTR_PAYLOAD]).upper()
        bytes.fromhex(addr)
        bytes.fromhex(payload)
        return cls(
            ch=int(data[ATTR_CH]),
            rate=rate,
            addr=addr,
            payload=payload,
            crc=int(data.get(ATTR_CRC, 0)),
        )


@dataclass(frozen=True, slots=True)
class LearnedCode:
    """Best candidate from a learn window."""

    code: RFCode
    count: int
    learned_at: datetime

    @property
    def state(self) -> str:
        """Sensor state: short id and local time."""
        local = dt_util.as_local(self.learned_at)
        return f"{self.code.short_id} @ {local:%H:%M:%S}"

    def as_attributes(self) -> dict[str, Any]:
        """Sensor attributes."""
        return {
            **self.code.as_dict(),
            ATTR_COUNT: self.count,
            ATTR_CODE_ID: self.code.short_id,
            ATTR_LEARNED_AT: self.learned_at.isoformat(),
        }


class _LineProtocol(asyncio.Protocol):
    """Splits the byte stream into lines."""

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway
        self._buffer = bytearray()

    def data_received(self, data: bytes) -> None:
        self._buffer.extend(data)
        while (idx := self._buffer.find(b"\n")) >= 0:
            line = bytes(self._buffer[:idx])
            del self._buffer[: idx + 1]
            self._gateway.handle_line(line)
        if len(self._buffer) > _MAX_LINE:
            _LOGGER.debug("Discarding %d bytes without newline", len(self._buffer))
            self._buffer.clear()

    def connection_lost(self, exc: Exception | None) -> None:
        self._gateway.connection_lost(exc)


class Gateway:
    """Holds the serial port open and speaks the JSON-line protocol."""

    def __init__(
        self, hass: HomeAssistant, port: str, baudrate: int, entry_id: str
    ) -> None:
        self.hass = hass
        self.port = port
        self.baudrate = baudrate
        self.signal_connection = signal_connection(entry_id)
        self.signal_learned = signal_learned(entry_id)
        self.fw_version: str | None = None
        self.radio_ok: bool | None = None
        self.last_learned: LearnedCode | None = None

        self._transport: serial_asyncio.SerialTransport | None = None
        self._lost = asyncio.Event()
        self._lost.set()
        self._handshake: asyncio.Future[dict[str, Any]] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self._learn_hits: dict[tuple[int, str, str, str], tuple[int, int]] | None = None
        self._hit_seq = itertools.count()
        self._run_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ link

    @property
    def connected(self) -> bool:
        """True while the port is open and the firmware has answered."""
        return self._transport is not None and self._handshake is None

    def _open_serial(self) -> serial.Serial:
        """Open the port (blocking, run in executor)."""
        ser = serial.Serial()
        ser.port = self.port
        ser.baudrate = self.baudrate
        ser.timeout = 0
        ser.open()
        return ser

    async def async_connect(self) -> None:
        """Open the port and wait until the firmware answers a ping."""
        try:
            ser = await self.hass.async_add_executor_job(self._open_serial)
        except (serial.SerialException, OSError) as err:
            raise CannotConnect(f"Cannot open {self.port}: {err}") from err

        loop = asyncio.get_running_loop()
        self._lost.clear()
        self._handshake = loop.create_future()
        self._transport = serial_asyncio.SerialTransport(
            loop, _LineProtocol(self), ser
        )
        try:
            await self._async_handshake()
        except CannotConnect:
            await self.async_close()
            raise
        _LOGGER.info(
            "Connected to nRF24 Gateway on %s (firmware %s, radio %s)",
            self.port,
            self.fw_version,
            "ok" if self.radio_ok else "NOT FOUND",
        )
        if self.radio_ok is False:
            _LOGGER.warning("Firmware reports no nRF24 radio; check the wiring")
        async_dispatcher_send(self.hass, self.signal_connection)

    async def _async_handshake(self) -> None:
        handshake = self._handshake
        assert handshake is not None
        try:
            for _ in range(HANDSHAKE_ATTEMPTS):
                if self._transport is None:
                    raise CannotConnect("Port closed during handshake")
                self._write({"cmd": "ping", "id": next(self._ids)})
                try:
                    await asyncio.wait_for(
                        asyncio.shield(handshake), HANDSHAKE_INTERVAL
                    )
                except TimeoutError:
                    continue
                return
            raise CannotConnect(f"No answer from firmware on {self.port}")
        finally:
            if not handshake.done():
                handshake.cancel()
            self._handshake = None

    @callback
    def connection_lost(self, exc: Exception | None) -> None:
        """Called by the protocol when the port closes or fails."""
        was_connected = self.connected
        self._transport = None
        if self._handshake is not None and not self._handshake.done():
            self._handshake.set_exception(CannotConnect("Port closed"))
        self._fail_pending(GatewayError("Serial connection lost"))
        self._lost.set()
        if was_connected:
            if exc is not None:
                _LOGGER.warning("Lost connection to %s: %s", self.port, exc)
            async_dispatcher_send(self.hass, self.signal_connection)

    async def async_close(self) -> None:
        """Close the port and wait until it is released."""
        if (transport := self._transport) is not None:
            transport.close()
            try:
                await asyncio.wait_for(self._lost.wait(), 2)
            except TimeoutError:
                _LOGGER.debug("Timed out waiting for %s to close", self.port)

    def async_start(self, entry: ConfigEntry) -> None:
        """Start the reconnect supervisor."""
        self._run_task = entry.async_create_background_task(
            self.hass, self._async_supervise(), f"nrf24_gateway {self.port}"
        )

    async def async_stop(self) -> None:
        """Stop reconnecting and close the port."""
        if self._run_task is not None:
            self._run_task.cancel()
            try:
                await self._run_task
            except asyncio.CancelledError:
                pass
            self._run_task = None
        await self.async_close()

    async def _async_supervise(self) -> None:
        delay = RECONNECT_MIN_DELAY
        while True:
            await self._lost.wait()
            try:
                await self.async_connect()
            except CannotConnect as err:
                log = _LOGGER.warning if delay == RECONNECT_MIN_DELAY else _LOGGER.debug
                log("Reconnect to %s failed (%s); retrying in %.0fs", self.port, err, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_DELAY)
            else:
                delay = RECONNECT_MIN_DELAY

    # --------------------------------------------------------------- inbound

    def _fail_pending(self, err: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)

    @callback
    def handle_line(self, raw: bytes) -> None:
        """Handle one line from the device."""
        text = raw.decode("utf-8", errors="replace").strip()
        if not text.startswith("{"):
            if text:
                _LOGGER.debug("Ignoring non-JSON line: %r", text)
            return
        try:
            msg = json.loads(text)
        except ValueError:
            _LOGGER.debug("Ignoring malformed JSON: %r", text)
            return
        if not isinstance(msg, dict):
            return
        _LOGGER.debug("<- %s", msg)

        event = msg.get("event")
        if event in ("ready", "pong"):
            self.fw_version = msg.get("fw", self.fw_version)
            self.radio_ok = msg.get("radio", self.radio_ok)
            if self._handshake is not None:
                if not self._handshake.done():
                    self._handshake.set_result(msg)
            elif event == "ready":
                _LOGGER.warning("nRF24 Gateway on %s rebooted", self.port)
                self._fail_pending(GatewayError("Gateway rebooted"))
        elif event == "rx":
            self._on_rx(msg)
        elif event == "scan_result":
            _LOGGER.info(
                "Scan: ch %s (%s MHz) rpd=%s hits=%s",
                msg.get("ch"),
                2400 + int(msg.get("ch", 0)),
                msg.get("rpd"),
                msg.get("hits"),
            )
        elif event == "scan_done":
            _LOGGER.info("Scan finished")
        elif event == "warn":
            _LOGGER.warning("Gateway: %s", msg.get("msg"))
        elif event == "error" and "id" not in msg:
            _LOGGER.warning("Gateway error: %s", msg.get("msg"))

        req_id = msg.get("id")
        if isinstance(req_id, int) and (fut := self._pending.get(req_id)):
            if not fut.done():
                fut.set_result(msg)

    def _on_rx(self, msg: dict[str, Any]) -> None:
        if self._learn_hits is None:
            _LOGGER.debug("rx outside a learn window: %s", msg)
            return
        try:
            key = (
                int(msg["ch"]),
                str(msg["rate"]).upper(),
                str(msg["addr"]).upper(),
                str(msg["payload"]).upper(),
            )
            count = int(msg.get("count", 1))
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("Malformed rx event: %s", msg)
            return
        prev = self._learn_hits.get(key)
        self._learn_hits[key] = (max(count, prev[0] if prev else 0), next(self._hit_seq))

    # -------------------------------------------------------------- outbound

    def _write(self, obj: dict[str, Any]) -> None:
        if self._transport is None:
            raise GatewayError("nRF24 Gateway is not connected")
        _LOGGER.debug("-> %s", obj)
        self._transport.write((json.dumps(obj, separators=(",", ":")) + "\n").encode())

    async def _async_request(self, cmd: dict[str, Any], timeout: float) -> dict[str, Any]:
        if not self.connected:
            raise GatewayError("nRF24 Gateway is not connected")
        req_id = next(self._ids)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            self._write({**cmd, "id": req_id})
            resp = await asyncio.wait_for(fut, timeout)
        except TimeoutError as err:
            raise GatewayError(f"No response to '{cmd['cmd']}' from gateway") from err
        finally:
            self._pending.pop(req_id, None)
        if resp.get("event") == "error":
            raise GatewayError(f"Gateway rejected '{cmd['cmd']}': {resp.get('msg')}")
        return resp

    def _check_idle(self) -> None:
        if self._lock.locked():
            raise GatewayError("nRF24 Gateway is busy (learning or sending)")

    async def async_learn(self, ch: int, timeout_ms: int) -> LearnedCode | None:
        """Run one learn window; returns (and publishes) the best candidate."""
        self._check_idle()
        async with self._lock:
            self._learn_hits = {}
            try:
                done = await self._async_request(
                    {"cmd": "learn", "ch": ch, "timeout_ms": timeout_ms},
                    timeout_ms / 1000 + LEARN_GRACE,
                )
                hits = self._learn_hits
            finally:
                self._learn_hits = None

        _LOGGER.info(
            "Learn on ch %s finished: %s raw hits, %s distinct codes",
            ch,
            done.get("hits"),
            len(hits),
        )
        if not hits:
            return None
        (b_ch, b_rate, b_addr, b_payload), (b_count, _) = max(
            hits.items(), key=lambda item: item[1]
        )
        learned = LearnedCode(
            code=RFCode(ch=b_ch, rate=b_rate, addr=b_addr, payload=b_payload, crc=0),
            count=b_count,
            learned_at=dt_util.utcnow(),
        )
        self.last_learned = learned
        async_dispatcher_send(self.hass, self.signal_learned)
        return learned

    async def async_send(self, code: RFCode, repeat: int) -> None:
        """Broadcast a code."""
        self._check_idle()
        async with self._lock:
            resp = await self._async_request(
                {
                    "cmd": "send",
                    "ch": code.ch,
                    "rate": code.rate,
                    "addr": code.addr,
                    "payload": code.payload,
                    "repeat": repeat,
                    "crc": code.crc,
                },
                COMMAND_TIMEOUT + repeat * 0.05,
            )
        if not resp.get("ok", False):
            raise GatewayError("Radio reported a transmit failure")
