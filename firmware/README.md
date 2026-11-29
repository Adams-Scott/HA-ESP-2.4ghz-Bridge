# nRF24 Gateway firmware

Arduino sketch for a **Wemos D1 mini (ESP8266)** with an **nRF24L01+ PA+LNA** module (external antenna).
It learns (promiscuously sniffs) and re-broadcasts 2.4 GHz nRF24-family remote
codes. It is controlled over USB serial with line-delimited JSON, either by the
`nrf24_gateway` Home Assistant integration or by hand from a serial monitor.

Sketch: [`nrf24_gateway/nrf24_gateway.ino`](nrf24_gateway/nrf24_gateway.ino) (firmware `1.3.0`).

## Wiring

![Wiring diagram: Wemos D1 mini to nRF24L01+ PA+LNA](../docs/wiring.svg)

| nRF24L01+ | Wemos D1 mini | Notes |
|-----------|---------------|-------|
| VCC  | 3V3          | **Not 5V.** 47–100 µF electrolytic + 100 nF ceramic across VCC/GND, right at the module. |
| GND  | GND          | |
| CE   | D1 / GPIO5   | `RF24 radio(5, 4);` |
| CSN  | D2 / GPIO4   | |
| SCK  | D5 / GPIO14  | Hardware SPI |
| MOSI | D7 / GPIO13  | Hardware SPI |
| MISO | D6 / GPIO12  | Hardware SPI |
| IRQ  | —            | Not used |

## PA+LNA module notes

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

## Flashing (macOS)

### Arduino IDE 2

1. **Settings → Additional boards manager URLs**: add
   `https://arduino.esp8266.com/stable/package_esp8266com_index.json`
2. **Boards Manager**: install **esp8266** by ESP8266 Community (3.x).
3. **Library Manager**: install
   - **RF24** by TMRh20 (1.4.0 or newer)
   - **ArduinoJson** by Benoit Blanchon (7.x)
4. Open `firmware/nrf24_gateway/nrf24_gateway.ino`.
5. **Tools → Board**: *LOLIN(WEMOS) D1 R2 & mini*. Upload speed 921600 (drop to 115200 if uploads fail).
6. **Tools → Port**: `/dev/cu.usbserial-XXXX` (or `/dev/cu.wchusbserial-XXXX`; the D1 mini uses a CH340 USB chip).
7. Upload.
8. Open **Serial Monitor** at **115200** baud, line ending **Newline**. After a reset you should see
   ```
   {"event":"ready","fw":"1.3.0","radio":true}
   ```
   `"radio":false` means the nRF24 module wasn't detected, so check the wiring and the 3V3 supply
   (see [PA+LNA module notes](#pallna-module-notes)).

### arduino-cli (alternative)

```bash
arduino-cli config add board_manager.additional_urls https://arduino.esp8266.com/stable/package_esp8266com_index.json
```

```bash
arduino-cli core update-index && arduino-cli core install esp8266:esp8266
```

```bash
arduino-cli lib install RF24 ArduinoJson
```

```bash
arduino-cli compile --fqbn esp8266:esp8266:d1_mini firmware/nrf24_gateway
```

```bash
arduino-cli upload --fqbn esp8266:esp8266:d1_mini -p /dev/cu.usbserial-XXXX firmware/nrf24_gateway
```

## Serial protocol

- 115200 baud, 8N1. One JSON object per line, `\n` terminated, in both directions.
- Lines that don't start with `{` (bootloader noise at reset) are to be ignored by the host.
- Any command may carry an integer `"id"`. It is echoed on that command's final response
  (`pong`, `learn_done`, `tx_done`, `scan_done`, `error`), not on streamed `rx`/`scan_result` lines.
- `rate` is `"1M"`, `"2M"` or `"250K"` (case-insensitive on input).
- `ch` is 0–125, frequency = 2400 + ch MHz (2437 MHz = ch 37).
- `addr` and `payload` are hex strings in **on-air order** (first transmitted byte first).
  The firmware reverses the address for RF24's LSB-first register layout.
- While `learn`, `scan`, `listen` or `capture` is running, every command except `ping` is answered with
  `{"event":"error","cmd":"…","msg":"busy"}`.

### Device → host (unsolicited)

| Line | Meaning |
|------|---------|
| `{"event":"ready","fw":"1.3.0","radio":true}` | Boot finished |
| `{"event":"warn","msg":"rate_unsupported:250K"}` | Non-fatal notice (e.g. a clone chip that can't do 250 kbps, or `radio_not_found`) |
| `{"event":"error","msg":"bad_json"}` | Line could not be parsed (`line_too_long` for > 383 chars) |

### Commands

**ping**
```
→ {"cmd":"ping","id":1}
← {"event":"pong","fw":"1.3.0","radio":true,"id":1}
```

**learn**: promiscuous capture on one channel, `timeout_ms` 500–120000 (default 15000), `ch` default 37.
```
→ {"cmd":"learn","ch":37,"timeout_ms":15000,"id":2}
← {"event":"rx","ch":37,"rate":"1M","addr":"00AA","payload":"<64 hex chars>","len":32,"count":4}
← …
← {"event":"learn_done","hits":812,"unique":3,"id":2}
```
How learning works:
- The radio uses the classic nRF24 sniffer setup: 2-byte address width (an "illegal" `SETUP_AW=00`
  setting, written straight to the register), RX pipes `0x00AA` and `0x0055`, CRC off, auto-ack off,
  static 32-byte payloads. Each received 32-byte block is the raw bit stream that followed a
  preamble-like pattern. With a real packet, that's the remote's address, control field, payload and CRC.
- It rotates 1M → 2M → 250K every 300 ms for the whole window.
- Hits are grouped by rate, pipe and their **first `LEARN_MATCH_BYTES` (6) bytes**. A remote's
  packet is usually shorter than the 32 bytes captured, so the rest of each capture is random noise
  and would never repeat exactly. Each group reports the first full capture it saw (the noisy tail is
  harmless when replayed). A group is reported once it has been seen
  **`LEARN_MIN_REPEATS` (2)** times, then at most every 100 ms with a running `count`, and a final
  line at the end of the window. Remotes repeat each frame many times per press, while noise rarely
  repeats. Set `LEARN_MIN_REPEATS` to 1 in the sketch to see every raw hit (very noisy).
- `unique: 0` with many `hits` means nothing repeated: only noise was heard. Check the channel
  with `scan`, keep pressing the remote for the whole window, and hold it 1–3 m away.
- `hits` is the total number of raw matches. `unique` is the number of distinct payloads reported.

**send**: `addr` 2–5 bytes, `payload` 1–32 bytes, `repeat` 1–50 (default 5), `crc` 0/1/2 (default 0).
```
→ {"cmd":"send","ch":37,"rate":"1M","addr":"00AA","payload":"<hex>","repeat":5,"crc":0,"id":3}
← {"event":"tx_done","ok":true,"sent":5,"id":3}
```
Transmits with auto-ack off and 10 ms between repeats. `crc:0` replays a learned raw capture
bit for bit. Use `crc:2` (or 1) when you send a properly decoded packet to a receiver that
checks CRC.

**scan**: sweeps channels 0–125 at each rate (about 4 ms per channel per rate) for `timeout_ms`
(default 10000). Afterwards it reports every channel that showed activity:
```
→ {"cmd":"scan","timeout_ms":10000,"id":4}
← {"event":"scan_result","ch":37,"rpd":12,"hits":{"1M":40,"2M":3,"250K":0}}
← …
← {"event":"scan_done","id":4}
```
- `rpd` counts dwells where the chip's received-power detector saw a carrier above about −64 dBm.
- `hits` are promiscuous packet matches per data rate.

Keep pressing the remote button during a scan. A large `hits` count at one rate usually tells
you the data rate.

**listen**: sits on one channel with the receiver on and reads the received-power detector
(RPD, above about −64 dBm) back to back, tens of thousands of times a second, for `timeout_ms`
(default 10000). It doesn't decode anything. Prints one `listen_tick` per second and a summary
at the end:
- `samples`: RPD readings taken.
- `rpd`: readings that saw a strong signal.
- `bursts`: separate stretches of strong signal (off→on transitions). One remote press is
  typically a handful of bursts.
- `hits`: promiscuous packet matches at `rate` (default `1M`). RPD itself doesn't care about data
  rate or packet format.
```
→ {"cmd":"listen","ch":37,"timeout_ms":10000,"id":5}
← {"event":"listen_tick","t":1,"samples":61000,"rpd":12,"bursts":3,"hits":38}
← {"event":"listen_tick","t":2,"samples":61000,"rpd":410,"bursts":24,"hits":41}
← …
← {"event":"listen_done","ch":37,"rate":"1M","samples":610000,"rpd":520,"bursts":61,"hits":360,"id":5}
```
Use it to check whether a remote reaches the gateway at all. Run it once with the remote idle,
then again while pressing the button a few times and noting when. Seconds where you pressed
should show `bursts` and `rpd` clearly above the idle run. Channel 37 (2437 MHz) is also the
centre of Wi-Fi channel 6, so some background bursts are normal. `scan` can miss short bursts
because it only visits each channel for about 4 ms at a time.

**capture**: raw promiscuous dump on one channel at one fixed `rate` (default `1M`) for
`timeout_ms` (default 10000). A capture is printed only if the received-power detector shows a
strong signal at the moment it's read, so background-noise captures are dropped and an idle run
prints almost nothing. `t` is milliseconds since the start, so captures from one button press
group together. At most `max` lines (default 300, up to 1000) are printed.
```
→ {"cmd":"capture","ch":37,"rate":"1M","timeout_ms":10000,"id":6}
← {"event":"cap","t":3021,"addr":"00AA","payload":"<64 hex chars>"}
← …
← {"event":"capture_done","ch":37,"rate":"1M","gated":41,"ungated":230,"emitted":41,"id":6}
```
- `gated`: captures that overlapped a strong signal.
- `ungated`: background noise captures, which aren't printed.

This is a diagnostic: use it to look for the structure of an unknown remote's packets.

Error `msg` values: `bad_json`, `line_too_long`, `unknown_cmd`, `busy`, `bad_ch`, `bad_rate`,
`bad_addr`, `bad_payload`, `bad_crc`, `rate_unsupported`, `radio_not_found`.

## ⚠️ Promiscuous learning is best-effort

The sniffer trick catches packets from radios that use the nRF24/ESB air format, but there is
no guarantee:
- Bit alignment, address length and CRC of a foreign remote are unknown. A capture may be
  offset, truncated or mixed with noise.
- Many cheap 2.4 GHz remotes use **XN297-family** or similar chips. These are on-air compatible
  with the nRF24 but scramble and bit-reverse their data, so captures can look random. A raw replay
  (`crc:0`) still often works, because you re-transmit the same bits.
- Fixed-code remotes (most fan/light remotes) replay fine. Rolling-code remotes won't.

If learning doesn't give a working code, use `send` (or the HA `nrf24_gateway.send_raw` service)
with a channel, rate, address and payload you worked out yourself: from a scan, from a capture
you decoded by hand, or from published protocol details.

## Using it by hand (serial monitor)

Home Assistant holds the port open full-time. To experiment by hand, unplug the board from
HA (or disable the integration) and connect it to your Mac. Useful first steps for the Lumi
Legend remote:

```
{"cmd":"scan","timeout_ms":15000}
{"cmd":"listen","ch":37,"timeout_ms":10000}
{"cmd":"learn","ch":37,"timeout_ms":15000}
{"cmd":"send","ch":37,"rate":"1M","addr":"00AA","payload":"<payload from rx>","repeat":10}
```
