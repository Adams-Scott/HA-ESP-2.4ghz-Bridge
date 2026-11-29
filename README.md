# nRF24 Gateway for Home Assistant

Learn and re-broadcast 2.4 GHz RF remote codes (nRF24-family radios) from Home Assistant,
using a **Wemos D1 mini + nRF24L01+ PA+LNA module** plugged into the HA host over USB.

- **No MQTT, no Wi-Fi.** The `nrf24_gateway` custom integration opens the USB serial port
  directly from Home Assistant Core, the same way ZHA talks to a Zigbee stick.
- The firmware speaks a small line-delimited JSON protocol (see [`firmware/README.md`](firmware/README.md)).
- Generic for any nRF24-family remote. The first target is a Lumi Legend fan/light remote:
  2437 MHz = channel 37, GFSK, data rate unknown (1M/2M/250K are all swept), most likely a fixed code.
  Its FCC ID is 2AG62RMT-02 and its radio chip is a Beken BK2461 (an 8051 microcontroller with an
  nRF24L01-compatible radio).

```
custom_components/nrf24_gateway/   Home Assistant integration
firmware/nrf24_gateway/            ESP8266 Arduino sketch
```

## 1. Hardware

![Wiring diagram: Wemos D1 mini to nRF24L01+ PA+LNA](docs/wiring.svg)

| nRF24L01+ | Wemos D1 mini | Notes |
|-----------|---------------|-------|
| VCC  | 3V3          | **Not 5V.** 47–100 µF + 100 nF across VCC/GND, at the module (see below) |
| GND  | GND          | |
| CE   | D1 / GPIO5   | |
| CSN  | D2 / GPIO4   | |
| SCK  | D5 / GPIO14  | hardware SPI |
| MOSI | D7 / GPIO13  | hardware SPI |
| MISO | D6 / GPIO12  | hardware SPI |
| IRQ  | —            | not used |

### PA+LNA module notes

- **Check the header before wiring.** GND is the square pad (it also beeps to the shield or SMA
  body on a continuity test) and VCC is next to it in the same row. Clone boards vary, so if your
  square pad isn't where the diagram shows it, go by the pad, not the picture.
- **Attach the antenna before powering up.** Transmitting without one can damage the power amplifier.
- **Power:** the module pulls ~115 mA bursts when transmitting. The D1 mini's 3V3 pin copes only
  with solid decoupling: a **47–100 µF electrolytic plus a 100 nF ceramic**, soldered right at the
  module's VCC/GND pins. If you see random resets, `"radio":false`, or `tx_done` with `"ok":false`,
  use an **nRF24 socket adapter board** (with its own 3.3 V regulator) fed from the D1 mini's **5V** pin.
- **Transmit power** is set by `TX_PA_LEVEL` in the sketch and defaults to `RF24_PA_LOW`
  (about +8 dBm after the amplifier), which is plenty for a room. Raise it to `RF24_PA_HIGH` or
  `RF24_PA_MAX` (about +20 dBm) only if range is short; MAX is the usual cause of brownouts.
- **Mounting:** keep the module and antenna a few cm away from the D1 mini and the USB cable.
  The firmware switches the ESP8266's own Wi-Fi off at boot so it doesn't interfere.
- **When learning, hold the remote 1–3 m from the antenna**, not right against it. At very close
  range the LNA can overload the receiver and garble the capture.
- Many PA+LNA boards carry clone chips that can't do 250 kbps. The firmware detects this and
  skips that rate with a warning.

## 2. Flash the firmware

Full steps are in [`firmware/README.md`](firmware/README.md). In short, using Arduino IDE 2 on macOS:

1. Install the **esp8266** board package and the **RF24** (TMRh20, ≥ 1.4) and **ArduinoJson** (7.x) libraries.
2. Open `firmware/nrf24_gateway/nrf24_gateway.ino`, select board *LOLIN(WEMOS) D1 R2 & mini*
   and port `/dev/cu.usbserial-…`, then upload.
3. Serial Monitor at 115200 baud should print `{"event":"ready","fw":"1.3.0","radio":true}`.

Then plug the D1 mini into the Home Assistant machine.

## 3. Install the integration

### HACS (custom repository)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/Adams-Scott/HA-ESP-2.4ghz-Bridge`, type **Integration**.
2. Find **nRF24 Gateway** in HACS and download it.
3. **Restart Home Assistant** (see below).

### Manual

Copy `custom_components/nrf24_gateway/` into `/config/custom_components/` (e.g. with the
Samba or File editor add-on), so you end up with `/config/custom_components/nrf24_gateway/manifest.json`.
Then restart.

### Restart (required for a new custom integration)

A new custom integration is only picked up on a **full Core restart**. Reloading YAML is not
enough.

1. **Developer Tools → YAML → Check configuration** must report the configuration is valid.
2. **Settings → System → ⏻ (top right) → Restart Home Assistant**.

Requires Home Assistant 2025.2 or newer. The `pyserial-asyncio` dependency is installed
automatically on first load.

## 4. Add the integration

**Settings → Devices & Services → Add Integration → nRF24 Gateway**

- Pick the serial port. `/dev/serial/by-id/…` paths are listed first and selected by default,
  for example `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`. These stay stable across
  reboots and re-plugging, unlike `/dev/ttyUSB0`. Use **Enter path manually…** if the device
  isn't listed.
- Baud rate: **115200**.
- The flow opens the port and pings the firmware before it creates the entry. Opening the port
  resets the D1 mini, so this takes a second or two.

Only one program can use the port. Don't also add the D1 mini to ESPHome or ZHA, or keep a
serial monitor open on it.

You get one device, **nRF24 Gateway**, with:

| Entity | What it does |
|--------|--------------|
| `sensor.nrf24_gateway_last_learned_code` | State `A3F1 @ 14:02:11` (short code id @ time). Attributes: `ch`, `rate`, `addr`, `payload`, `len`, `crc`, `count`, `code_id`, `learned_at` |
| `button.nrf24_gateway_learn` | Starts a 15 s learn window on channel 37 |
| `button.nrf24_gateway_<name>` | One per saved code; pressing it broadcasts the code (5 repeats) |

Entities go *unavailable* while the USB link is down. The integration reconnects automatically,
backing off from 1 s to 30 s between attempts.

## 5. Learn → save → press

1. **Learn.** Press the **Learn** button, then press and hold the remote button
   (or press it repeatedly) within 15 seconds, holding it 1–3 m from the antenna. To change the channel or window, call the
   service instead:
   ```yaml
   action: nrf24_gateway.learn
   data:
     ch: 37
     timeout_ms: 15000
   ```
   When the window closes, the packet seen most often becomes the **Last learned code**. Called
   from Developer Tools with *Return response* ticked, the service also returns that code.
2. **Save.** Give it a name. A new button appears straight away, no restart needed:
   ```yaml
   action: nrf24_gateway.save_code
   data:
     name: Fan off
   ```
3. **Press.** `button.nrf24_gateway_fan_off` now broadcasts the code. Use it on dashboards or in
   automations (`button.press`). Saved codes are stored in `.storage/nrf24_gateway.<entry_id>.codes`
   and survive restarts.
4. **Test.** If the fan doesn't react, learn again and keep the one that works. Try learning
   closer to (or further from) the gateway.

Remove a code (and its button):
```yaml
action: nrf24_gateway.delete_code
data:
  name: Fan off
```

### Sending a code by hand

Promiscuous learning is **best-effort** (see below). You can always send a packet you
specified yourself:
```yaml
action: nrf24_gateway.send_raw
data:
  ch: 37
  rate: 1M          # 1M | 2M | 250K
  addr: "00AA"      # 2-5 bytes, hex, on-air order
  payload: "…"      # 1-32 bytes, hex
  repeat: 5         # optional, 1-50
  crc: 0            # optional: 0 (raw replay), 1 or 2 bytes of CRC
```

## Services

| Service | Fields |
|---------|--------|
| `nrf24_gateway.learn` | `ch` (0–125, default 37), `timeout_ms` (500–120000, default 15000). Optional response with the learned code |
| `nrf24_gateway.save_code` | `name`: saves the last learned code and creates its button. Names are matched case-insensitively and must be unique |
| `nrf24_gateway.send_raw` | `ch`, `rate`, `addr`, `payload`, `repeat?`, `crc?` |
| `nrf24_gateway.delete_code` | `name`: deletes the code and its button |

The firmware also has a `scan` command, which sweeps all channels and rates and reports
activity. It is meant for use from a serial monitor while you work out a new remote. If scan
results ever reach Home Assistant, they are only written to the log. See
[`firmware/README.md`](firmware/README.md).

## ⚠️ Limits of learning

- The nRF24 can't truly capture packets from an unknown radio. The firmware uses the well-known
  2-byte-address / no-CRC "sniffer" trick, which records the raw bits that follow a
  preamble-like pattern. That's usually enough to **replay** a fixed code, but captures can be
  misaligned or noisy, and remotes with XN297-style scrambling won't decode into anything
  readable.
- Rolling-code remotes can't be replayed.
- If learning doesn't work for a remote, use `send_raw` with parameters you worked out manually.

## Troubleshooting

- **"Could not open the port or the firmware did not answer"**: check the path, the cable
  (it must carry data, not just charge) and that the sketch is flashed. Close any other program
  using the port.
- **`"radio":false` / "Firmware reports no nRF24 radio"**: check the wiring, the 3V3 supply and
  the decoupling capacitors. A PA+LNA module may need an adapter board fed from 5V
  (see [PA+LNA module notes](#pallna-module-notes)).
- **Debug logging:**
  ```yaml
  logger:
    logs:
      custom_components.nrf24_gateway: debug
  ```
  This logs every JSON line in both directions.
