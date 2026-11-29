/*
 * nRF24 Gateway firmware
 * ----------------------
 * Wemos D1 mini (ESP8266) + nRF24L01+ PA+LNA module (external antenna)
 *
 * Learns (promiscuous sniff) and re-broadcasts 2.4 GHz nRF24-family remote
 * codes. Talks to the host (Home Assistant "nrf24_gateway" integration, or a
 * serial monitor) over USB serial at 115200 baud using line-delimited JSON:
 * one JSON object per line, '\n' terminated, in both directions.
 *
 * Wiring (hardware SPI):
 *   nRF24  VCC  -> 3V3        (47-100 uF electrolytic + 100 nF ceramic across
 *                              VCC/GND, soldered at the module's pins)
 *   nRF24  GND  -> GND
 *   nRF24  CE   -> D1 / GPIO5
 *   nRF24  CSN  -> D2 / GPIO4
 *   nRF24  SCK  -> D5 / GPIO14
 *   nRF24  MOSI -> D7 / GPIO13
 *   nRF24  MISO -> D6 / GPIO12
 *   nRF24  IRQ  -> not connected
 *
 * Attach the antenna BEFORE powering up: transmitting without one can damage
 * the power amplifier.
 *
 * Libraries: RF24 by TMRh20 (>= 1.4.0), ArduinoJson by Benoit Blanchon (7.x).
 * See firmware/README.md for the full protocol reference.
 */

#include <Arduino.h>
#include <ESP8266WiFi.h>
#include <SPI.h>
#include <RF24.h>
#include <ArduinoJson.h>

#define FW_VERSION "1.3.0"

// ---------------------------------------------------------------------------
// Hardware
// ---------------------------------------------------------------------------
static const uint8_t PIN_CE = 5;   // D1
static const uint8_t PIN_CSN = 4;  // D2

RF24 radio(5, 4);  // CE, CSN

// ---------------------------------------------------------------------------
// Tunables
// ---------------------------------------------------------------------------
static const uint32_t SERIAL_BAUD = 115200;
static const size_t LINE_MAX = 384;               // longest accepted command line
static const uint8_t MAX_CH = 125;                // nRF24 channels 0..125 (2400..2525 MHz)
static const uint32_t MIN_WINDOW_MS = 500;
static const uint32_t MAX_WINDOW_MS = 120000;
static const uint32_t DEFAULT_LEARN_MS = 15000;
static const uint32_t DEFAULT_SCAN_MS = 10000;
static const uint32_t DEFAULT_LISTEN_MS = 10000;
static const uint32_t DEFAULT_CAPTURE_MS = 10000;
static const uint32_t DEFAULT_CAPTURE_MAX = 300;    // cap lines per run (serial is slow)
static const uint32_t MAX_CAPTURE_MAX = 1000;

static const uint32_t LEARN_DWELL_MS = 300;       // time on each data rate before rotating
static const uint32_t LEARN_EMIT_INTERVAL_MS = 100;  // max one "rx" line per unique payload per 100 ms
// A real remote repeats each frame many times per press, random noise almost
// never produces the same 32 bytes twice. Only payloads seen at least this
// many times are reported. Set to 1 to see every raw hit (very noisy).
static const uint32_t LEARN_MIN_REPEATS = 2;
// Captures count as the same code when their first LEARN_MATCH_BYTES bytes
// match. A remote's packet is usually shorter than the 32 bytes captured, so
// the tail of every capture is random noise and an exact 32-byte match would
// never repeat. 6 bytes covers the address and the start of the packet; a
// chance match of 6 random bytes is about 1 in 2.8e14. Range 1..32.
static const uint8_t LEARN_MATCH_BYTES = 6;
static const uint8_t LEARN_TABLE_SIZE = 64;       // distinct payloads tracked per learn window

static const uint32_t SCAN_DWELL_MS = 4;          // per channel, per rate
// listen: RPD is a live snapshot of the received power (it only latches for
// valid packets addressed to us), so it is polled back-to-back over SPI while
// the receiver stays on. Each poll burst runs this long before returning to
// loop() to service serial input.
static const uint32_t LISTEN_POLL_BURST_US = 2000;
static const uint32_t LISTEN_TICK_MS = 1000;      // one listen_tick line per second

static const uint8_t DEFAULT_REPEAT = 5;
static const uint8_t MAX_REPEAT = 50;
static const uint32_t TX_GAP_MS = 10;             // pause between repeated transmissions
// Transmit power. On a PA+LNA module the external amplifier adds ~20 dB:
//   RF24_PA_MIN ~ +2 dBm, RF24_PA_LOW ~ +8 dBm, RF24_PA_HIGH ~ +14 dBm, RF24_PA_MAX ~ +20 dBm.
// LOW is plenty for a room and avoids the supply brownouts MAX often causes
// on a D1 mini's 3V3 rail. Raise to HIGH or MAX only if range is too short.
static const rf24_pa_dbm_e TX_PA_LEVEL = RF24_PA_LOW;

static const uint8_t PAYLOAD_MAX = 32;

// nRF24 registers/commands written directly (the RF24 library refuses a
// 2-byte address width on some versions, so we poke SETUP_AW ourselves).
static const uint8_t NRF_W_REGISTER = 0x20;
static const uint8_t NRF_SETUP_AW = 0x03;
static const uint32_t NRF_SPI_HZ = 4000000;

// Promiscuous "sniffer" addresses (Travis Goodspeed's trick): with a 2-byte
// address of 0x00AA / 0x0055 the radio locks onto background noise followed
// by a real preamble, and the 32 bytes that follow contain the foreign
// packet's address + control field + payload + CRC.
static const uint64_t SNIFF_ADDR_P0 = 0xAAULL;  // on air: 00 AA
static const uint64_t SNIFF_ADDR_P1 = 0x55ULL;  // on air: 00 55
static const char* const SNIFF_ADDR_HEX[2] = {"00AA", "0055"};

// ---------------------------------------------------------------------------
// Data rates
// ---------------------------------------------------------------------------
struct RateInfo {
  rf24_datarate_e dr;
  const char* name;
};
static const RateInfo RATES[3] = {
    {RF24_1MBPS, "1M"},
    {RF24_2MBPS, "2M"},
    {RF24_250KBPS, "250K"},
};
static const uint8_t RATE_COUNT = 3;

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
enum Mode { MODE_IDLE, MODE_LEARN, MODE_SCAN, MODE_LISTEN, MODE_CAPTURE };
static Mode mode = MODE_IDLE;
static bool radioOk = false;

struct Request {
  bool hasId;
  long id;
};

struct LearnEntry {
  bool used;
  uint8_t rate;
  uint8_t pipe;
  uint8_t data[PAYLOAD_MAX];
  uint32_t count;
  uint32_t emittedCount;
  uint32_t lastEmitMs;
};
static LearnEntry learnTable[LEARN_TABLE_SIZE];

struct LearnState {
  Request req;
  uint8_t ch;
  uint32_t startMs;
  uint32_t windowMs;
  uint32_t dwellStartMs;
  uint8_t rateIdx;
  uint32_t rawHits;
  uint32_t unique;
  bool rateWarned[RATE_COUNT];
};
static LearnState learn;

struct ScanState {
  Request req;
  uint32_t startMs;
  uint32_t windowMs;
  uint32_t dwellStartMs;
  uint8_t rateIdx;
  uint8_t ch;
  bool rateOk[RATE_COUNT];
};
static ScanState scan;
static uint16_t scanRpd[MAX_CH + 1];
static uint16_t scanHits[RATE_COUNT][MAX_CH + 1];

struct ListenState {
  Request req;
  uint8_t ch;
  uint8_t rateIdx;
  uint32_t startMs;
  uint32_t windowMs;
  uint32_t tickStartMs;
  uint32_t tickIndex;
  bool lastRpd;
  uint32_t samples, rpd, bursts, hits;                  // whole run
  uint32_t tickSamples, tickRpd, tickBursts, tickHits;  // current second
};
static ListenState lis;

struct CaptureState {
  Request req;
  uint8_t ch;
  uint8_t rateIdx;
  uint32_t startMs;
  uint32_t windowMs;
  uint32_t maxLines;
  uint32_t gated;     // captures taken while RPD showed a strong signal
  uint32_t ungated;   // captures with no strong signal (background noise), not printed
  uint32_t emitted;
};
static CaptureState cap;

// NOTE: keep every struct/enum ABOVE this point. The Arduino IDE auto-inserts
// function prototypes just before the first function in the file, so any type
// a function signature uses must already be declared by then.

static int parseRate(const char* s) {
  if (s == nullptr) return -1;
  for (uint8_t i = 0; i < RATE_COUNT; i++) {
    if (strcasecmp(s, RATES[i].name) == 0) return i;
  }
  return -1;
}

// ---------------------------------------------------------------------------
// Output helpers
// ---------------------------------------------------------------------------
static void emit(JsonDocument& doc) {
  serializeJson(doc, Serial);
  Serial.write('\n');
}

static void addId(JsonDocument& doc, const Request& req) {
  if (req.hasId) doc["id"] = req.id;
}

static void emitError(const Request& req, const char* cmd, const char* msg) {
  JsonDocument doc;
  doc["event"] = "error";
  if (cmd != nullptr && cmd[0] != '\0') doc["cmd"] = cmd;
  doc["msg"] = msg;
  addId(doc, req);
  emit(doc);
}

static void emitWarn(const char* msg) {
  JsonDocument doc;
  doc["event"] = "warn";
  doc["msg"] = msg;
  emit(doc);
}

static void toHex(const uint8_t* data, size_t len, char* out) {
  static const char HEX_CHARS[] = "0123456789ABCDEF";
  for (size_t i = 0; i < len; i++) {
    out[i * 2] = HEX_CHARS[data[i] >> 4];
    out[i * 2 + 1] = HEX_CHARS[data[i] & 0x0F];
  }
  out[len * 2] = '\0';
}

static int hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// Parses an even-length hex string. Returns byte count, or -1 on error.
static int parseHex(const char* s, uint8_t* out, size_t maxLen) {
  if (s == nullptr) return -1;
  size_t n = strlen(s);
  if (n == 0 || (n % 2) != 0 || n / 2 > maxLen) return -1;
  for (size_t i = 0; i < n / 2; i++) {
    int hi = hexNibble(s[i * 2]);
    int lo = hexNibble(s[i * 2 + 1]);
    if (hi < 0 || lo < 0) return -1;
    out[i] = (uint8_t)((hi << 4) | lo);
  }
  return (int)(n / 2);
}

// ---------------------------------------------------------------------------
// Radio helpers
// ---------------------------------------------------------------------------
static void rawWriteRegister(uint8_t reg, uint8_t value) {
  SPI.beginTransaction(SPISettings(NRF_SPI_HZ, MSBFIRST, SPI_MODE0));
  digitalWrite(PIN_CSN, LOW);
  delayMicroseconds(5);
  SPI.transfer(NRF_W_REGISTER | (reg & 0x1F));
  SPI.transfer(value);
  digitalWrite(PIN_CSN, HIGH);
  delayMicroseconds(5);
  SPI.endTransaction();
}

// Address width 2..5. Width 2 is an "illegal" setting (SETUP_AW = 0b00) that
// the chip honours; the library is kept at 3 so its pipe writes stay valid
// (the chip only uses the low 2 bytes).
static void applyAddressWidth(uint8_t width) {
  if (width >= 3) {
    radio.setAddressWidth(width);
  } else {
    radio.setAddressWidth(3);
    rawWriteRegister(NRF_SETUP_AW, 0x00);
  }
}

static bool ensureRadio() {
  if (!radioOk) {
    radioOk = radio.begin() && radio.isChipConnected();
    if (radioOk) {
      radio.setPALevel(TX_PA_LEVEL);
      radio.setAutoAck(false);
      radio.stopListening();
    }
  }
  return radioOk;
}

// Puts the radio into promiscuous capture on ch/rate. Returns false if the
// data rate is not supported (e.g. 250K on a non-plus nRF24L01 clone).
static bool configurePromiscuous(uint8_t ch, uint8_t rateIdx) {
  radio.stopListening();
  radio.setAutoAck(false);
  radio.disableDynamicPayloads();
  radio.disableCRC();
  radio.setPayloadSize(PAYLOAD_MAX);
  radio.setChannel(ch);
  bool ok = radio.setDataRate(RATES[rateIdx].dr);
  applyAddressWidth(2);
  radio.openReadingPipe(0, SNIFF_ADDR_P0);
  radio.openReadingPipe(1, SNIFF_ADDR_P1);
  radio.flush_rx();
  radio.startListening();
  return ok;
}

static void radioIdle() {
  radio.stopListening();
  radio.flush_rx();
}

// ---------------------------------------------------------------------------
// Commands
// ---------------------------------------------------------------------------
static void emitReadyOrPong(const char* event, const Request& req) {
  JsonDocument doc;
  doc["event"] = event;
  doc["fw"] = FW_VERSION;
  doc["radio"] = radioOk;
  addId(doc, req);
  emit(doc);
}

static uint32_t clampWindow(JsonVariantConst v, uint32_t def) {
  uint32_t ms = v.is<long>() ? (uint32_t)max(0L, v.as<long>()) : def;
  if (ms < MIN_WINDOW_MS) ms = MIN_WINDOW_MS;
  if (ms > MAX_WINDOW_MS) ms = MAX_WINDOW_MS;
  return ms;
}

static bool readChannel(JsonVariantConst v, uint8_t& ch) {
  if (!v.is<long>()) return false;
  long c = v.as<long>();
  if (c < 0 || c > MAX_CH) return false;
  ch = (uint8_t)c;
  return true;
}

static void cmdLearn(JsonDocument& in, const Request& req) {
  uint8_t ch = 37;
  if (!in["ch"].isNull() && !readChannel(in["ch"], ch)) {
    emitError(req, "learn", "bad_ch");
    return;
  }
  if (!ensureRadio()) {
    emitError(req, "learn", "radio_not_found");
    return;
  }
  memset(learnTable, 0, sizeof(learnTable));
  memset(&learn, 0, sizeof(learn));
  learn.req = req;
  learn.ch = ch;
  learn.windowMs = clampWindow(in["timeout_ms"], DEFAULT_LEARN_MS);
  learn.startMs = millis();
  learn.rateIdx = 0;
  learn.dwellStartMs = learn.startMs;
  configurePromiscuous(ch, learn.rateIdx);
  mode = MODE_LEARN;
}

static void cmdScan(JsonDocument& in, const Request& req) {
  if (!ensureRadio()) {
    emitError(req, "scan", "radio_not_found");
    return;
  }
  memset(scanRpd, 0, sizeof(scanRpd));
  memset(scanHits, 0, sizeof(scanHits));
  memset(&scan, 0, sizeof(scan));
  scan.req = req;
  scan.windowMs = clampWindow(in["timeout_ms"], DEFAULT_SCAN_MS);
  scan.startMs = millis();
  for (uint8_t i = 0; i < RATE_COUNT; i++) scan.rateOk[i] = true;
  scan.rateIdx = 0;
  scan.ch = 0;
  scan.rateOk[0] = configurePromiscuous(0, 0);
  scan.dwellStartMs = millis();
  mode = MODE_SCAN;
}

static void cmdListen(JsonDocument& in, const Request& req) {
  uint8_t ch = 37;
  if (!in["ch"].isNull() && !readChannel(in["ch"], ch)) {
    emitError(req, "listen", "bad_ch");
    return;
  }
  int rateIdx = 0;
  if (!in["rate"].isNull()) {
    rateIdx = parseRate(in["rate"].as<const char*>());
    if (rateIdx < 0) {
      emitError(req, "listen", "bad_rate");
      return;
    }
  }
  if (!ensureRadio()) {
    emitError(req, "listen", "radio_not_found");
    return;
  }
  memset(&lis, 0, sizeof(lis));
  lis.req = req;
  lis.ch = ch;
  lis.rateIdx = (uint8_t)rateIdx;
  lis.windowMs = clampWindow(in["timeout_ms"], DEFAULT_LISTEN_MS);
  if (!configurePromiscuous(ch, lis.rateIdx)) {
    radioIdle();
    emitError(req, "listen", "rate_unsupported");
    return;
  }
  lis.startMs = millis();
  lis.tickStartMs = lis.startMs;
  mode = MODE_LISTEN;
}

static void cmdCapture(JsonDocument& in, const Request& req) {
  uint8_t ch = 37;
  if (!in["ch"].isNull() && !readChannel(in["ch"], ch)) {
    emitError(req, "capture", "bad_ch");
    return;
  }
  int rateIdx = 0;
  if (!in["rate"].isNull()) {
    rateIdx = parseRate(in["rate"].as<const char*>());
    if (rateIdx < 0) {
      emitError(req, "capture", "bad_rate");
      return;
    }
  }
  if (!ensureRadio()) {
    emitError(req, "capture", "radio_not_found");
    return;
  }
  memset(&cap, 0, sizeof(cap));
  cap.req = req;
  cap.ch = ch;
  cap.rateIdx = (uint8_t)rateIdx;
  cap.windowMs = clampWindow(in["timeout_ms"], DEFAULT_CAPTURE_MS);
  long maxLines = in["max"] | (long)DEFAULT_CAPTURE_MAX;
  if (maxLines < 1) maxLines = 1;
  if (maxLines > (long)MAX_CAPTURE_MAX) maxLines = MAX_CAPTURE_MAX;
  cap.maxLines = (uint32_t)maxLines;
  if (!configurePromiscuous(ch, cap.rateIdx)) {
    radioIdle();
    emitError(req, "capture", "rate_unsupported");
    return;
  }
  cap.startMs = millis();
  mode = MODE_CAPTURE;
}

static void cmdSend(JsonDocument& in, const Request& req) {
  uint8_t ch;
  if (!readChannel(in["ch"], ch)) {
    emitError(req, "send", "bad_ch");
    return;
  }
  int rateIdx = parseRate(in["rate"].as<const char*>());
  if (rateIdx < 0) {
    emitError(req, "send", "bad_rate");
    return;
  }
  uint8_t addr[5];
  int alen = parseHex(in["addr"].as<const char*>(), addr, sizeof(addr));
  if (alen < 2) {
    emitError(req, "send", "bad_addr");
    return;
  }
  uint8_t payload[PAYLOAD_MAX];
  int plen = parseHex(in["payload"].as<const char*>(), payload, sizeof(payload));
  if (plen < 1) {
    emitError(req, "send", "bad_payload");
    return;
  }
  long repeat = in["repeat"] | (long)DEFAULT_REPEAT;
  if (repeat < 1) repeat = 1;
  if (repeat > MAX_REPEAT) repeat = MAX_REPEAT;
  long crc = in["crc"] | 0L;
  if (crc < 0 || crc > 2) {
    emitError(req, "send", "bad_crc");
    return;
  }
  if (!ensureRadio()) {
    emitError(req, "send", "radio_not_found");
    return;
  }

  radio.stopListening();
  radio.setAutoAck(false);
  radio.disableDynamicPayloads();
  radio.setRetries(0, 0);
  if (crc == 0) {
    radio.disableCRC();
  } else {
    radio.setCRCLength(crc == 1 ? RF24_CRC_8 : RF24_CRC_16);
  }
  radio.setChannel(ch);
  if (!radio.setDataRate(RATES[rateIdx].dr)) {
    emitError(req, "send", "rate_unsupported");
    return;
  }
  radio.setPALevel(TX_PA_LEVEL);
  radio.setPayloadSize((uint8_t)plen);
  applyAddressWidth((uint8_t)alen);

  // Host gives the address in on-air order (MSB first); RF24 wants LSB first.
  uint8_t pipeAddr[5] = {0, 0, 0, 0, 0};
  for (int i = 0; i < alen; i++) pipeAddr[i] = addr[alen - 1 - i];
  radio.openWritingPipe(pipeAddr);

  bool allOk = true;
  for (long r = 0; r < repeat; r++) {
    if (!radio.write(payload, (uint8_t)plen)) allOk = false;
    delay(TX_GAP_MS);  // also yields to the ESP8266 system
  }
  radioIdle();

  JsonDocument doc;
  doc["event"] = "tx_done";
  doc["ok"] = allOk;
  doc["sent"] = repeat;
  addId(doc, req);
  emit(doc);
}

static void handleLine(char* line) {
  JsonDocument in;
  DeserializationError err = deserializeJson(in, line);
  Request req = {false, 0};
  if (err || !in.is<JsonObject>()) {
    emitError(req, nullptr, "bad_json");
    return;
  }
  if (in["id"].is<long>()) {
    req.hasId = true;
    req.id = in["id"].as<long>();
  }
  const char* cmd = in["cmd"] | "";

  if (strcmp(cmd, "ping") == 0) {
    emitReadyOrPong("pong", req);
    return;
  }
  if (mode != MODE_IDLE) {
    emitError(req, cmd, "busy");
    return;
  }
  if (strcmp(cmd, "learn") == 0) {
    cmdLearn(in, req);
  } else if (strcmp(cmd, "send") == 0) {
    cmdSend(in, req);
  } else if (strcmp(cmd, "scan") == 0) {
    cmdScan(in, req);
  } else if (strcmp(cmd, "listen") == 0) {
    cmdListen(in, req);
  } else if (strcmp(cmd, "capture") == 0) {
    cmdCapture(in, req);
  } else {
    emitError(req, cmd, "unknown_cmd");
  }
}

// ---------------------------------------------------------------------------
// Learn
// ---------------------------------------------------------------------------
static void emitRx(LearnEntry& e) {
  char hex[PAYLOAD_MAX * 2 + 1];
  toHex(e.data, PAYLOAD_MAX, hex);
  JsonDocument doc;
  doc["event"] = "rx";
  doc["ch"] = learn.ch;
  doc["rate"] = RATES[e.rate].name;
  doc["addr"] = SNIFF_ADDR_HEX[e.pipe & 1];
  doc["payload"] = hex;
  doc["len"] = PAYLOAD_MAX;
  doc["count"] = e.count;
  emit(doc);
  e.emittedCount = e.count;
  e.lastEmitMs = millis();
}

static LearnEntry* learnSlotFor(uint8_t rate, uint8_t pipe, const uint8_t* data) {
  LearnEntry* freeSlot = nullptr;
  LearnEntry* weakest = nullptr;
  for (uint8_t i = 0; i < LEARN_TABLE_SIZE; i++) {
    LearnEntry& e = learnTable[i];
    if (!e.used) {
      if (freeSlot == nullptr) freeSlot = &e;
      continue;
    }
    if (e.rate == rate && e.pipe == pipe && memcmp(e.data, data, LEARN_MATCH_BYTES) == 0) return &e;
    if (e.emittedCount == 0 && (weakest == nullptr || e.count < weakest->count)) weakest = &e;
  }
  LearnEntry* slot = freeSlot != nullptr ? freeSlot : weakest;
  if (slot == nullptr) return nullptr;  // table full of reported codes: drop
  memset(slot, 0, sizeof(*slot));
  slot->used = true;
  slot->rate = rate;
  slot->pipe = pipe;
  memcpy(slot->data, data, PAYLOAD_MAX);
  return slot;
}

static void learnFinish() {
  for (uint8_t i = 0; i < LEARN_TABLE_SIZE; i++) {
    LearnEntry& e = learnTable[i];
    if (e.used && e.count >= LEARN_MIN_REPEATS && e.emittedCount != e.count) emitRx(e);
  }
  for (uint8_t i = 0; i < LEARN_TABLE_SIZE; i++) {
    if (learnTable[i].used && learnTable[i].count >= LEARN_MIN_REPEATS) learn.unique++;
  }
  radioIdle();
  mode = MODE_IDLE;
  JsonDocument doc;
  doc["event"] = "learn_done";
  doc["hits"] = learn.rawHits;
  doc["unique"] = learn.unique;
  addId(doc, learn.req);
  emit(doc);
}

static void learnTick() {
  uint8_t pipe;
  uint8_t buf[PAYLOAD_MAX];
  while (radio.available(&pipe)) {
    radio.read(buf, PAYLOAD_MAX);
    learn.rawHits++;
    LearnEntry* e = learnSlotFor(learn.rateIdx, pipe, buf);
    if (e == nullptr) continue;
    e->count++;
    if (e->count >= LEARN_MIN_REPEATS && millis() - e->lastEmitMs >= LEARN_EMIT_INTERVAL_MS) emitRx(*e);
  }

  uint32_t now = millis();
  if (now - learn.startMs >= learn.windowMs) {
    learnFinish();
    return;
  }
  if (now - learn.dwellStartMs >= LEARN_DWELL_MS) {
    // Rotate 1M -> 2M -> 250K, skipping rates the chip refuses.
    for (uint8_t tries = 0; tries < RATE_COUNT; tries++) {
      learn.rateIdx = (learn.rateIdx + 1) % RATE_COUNT;
      if (configurePromiscuous(learn.ch, learn.rateIdx)) break;
      if (!learn.rateWarned[learn.rateIdx]) {
        learn.rateWarned[learn.rateIdx] = true;
        char msg[48];
        snprintf(msg, sizeof(msg), "rate_unsupported:%s", RATES[learn.rateIdx].name);
        emitWarn(msg);
      }
    }
    learn.dwellStartMs = millis();
  }
}

// ---------------------------------------------------------------------------
// Scan
// ---------------------------------------------------------------------------
static void scanFinish() {
  radioIdle();
  mode = MODE_IDLE;
  for (uint8_t ch = 0; ch <= MAX_CH; ch++) {
    bool any = scanRpd[ch] > 0;
    for (uint8_t r = 0; r < RATE_COUNT; r++) any = any || scanHits[r][ch] > 0;
    if (!any) continue;
    JsonDocument doc;
    doc["event"] = "scan_result";
    doc["ch"] = ch;
    doc["rpd"] = scanRpd[ch];
    JsonObject hits = doc["hits"].to<JsonObject>();
    for (uint8_t r = 0; r < RATE_COUNT; r++) hits[RATES[r].name] = scanHits[r][ch];
    emit(doc);
    yield();
  }
  JsonDocument doc;
  doc["event"] = "scan_done";
  addId(doc, scan.req);
  emit(doc);
}

static void scanTick() {
  uint8_t buf[PAYLOAD_MAX];
  while (radio.available()) {
    radio.read(buf, PAYLOAD_MAX);
    if (scanHits[scan.rateIdx][scan.ch] < 0xFFFF) scanHits[scan.rateIdx][scan.ch]++;
  }
  uint32_t now = millis();
  if (now - scan.dwellStartMs < SCAN_DWELL_MS) return;

  // RPD: carrier above about -64 dBm seen while listening on this channel.
  if (radio.testRPD() && scanRpd[scan.ch] < 0xFFFF) scanRpd[scan.ch]++;

  if (now - scan.startMs >= scan.windowMs) {
    scanFinish();
    return;
  }
  // Next channel; after channel 125 move to the next supported rate.
  scan.ch++;
  if (scan.ch > MAX_CH) {
    scan.ch = 0;
    for (uint8_t tries = 0; tries < RATE_COUNT; tries++) {
      scan.rateIdx = (scan.rateIdx + 1) % RATE_COUNT;
      if (scan.rateOk[scan.rateIdx]) break;
    }
  }
  if (!configurePromiscuous(scan.ch, scan.rateIdx)) {
    scan.rateOk[scan.rateIdx] = false;
    char msg[48];
    snprintf(msg, sizeof(msg), "rate_unsupported:%s", RATES[scan.rateIdx].name);
    emitWarn(msg);
  }
  scan.dwellStartMs = millis();
}

// ---------------------------------------------------------------------------
// Listen (continuous carrier detect on one channel)
// ---------------------------------------------------------------------------
static void emitListenTick() {
  lis.tickIndex++;
  JsonDocument doc;
  doc["event"] = "listen_tick";
  doc["t"] = lis.tickIndex;
  doc["samples"] = lis.tickSamples;
  doc["rpd"] = lis.tickRpd;
  doc["bursts"] = lis.tickBursts;
  doc["hits"] = lis.tickHits;
  emit(doc);
  lis.tickSamples = lis.tickRpd = lis.tickBursts = lis.tickHits = 0;
}

static void listenFinish() {
  if (lis.tickSamples > 0) emitListenTick();
  radioIdle();
  mode = MODE_IDLE;
  JsonDocument doc;
  doc["event"] = "listen_done";
  doc["ch"] = lis.ch;
  doc["rate"] = RATES[lis.rateIdx].name;
  doc["samples"] = lis.samples;
  doc["rpd"] = lis.rpd;
  doc["bursts"] = lis.bursts;
  doc["hits"] = lis.hits;
  addId(doc, lis.req);
  emit(doc);
}

static void listenTick() {
  uint8_t buf[PAYLOAD_MAX];
  while (radio.available()) {
    radio.read(buf, PAYLOAD_MAX);
    lis.hits++;
    lis.tickHits++;
  }
  // Poll RPD continuously; count samples above -64 dBm and rising edges
  // (each rising edge is one distinct burst of signal).
  uint32_t burstStart = micros();
  while (micros() - burstStart < LISTEN_POLL_BURST_US) {
    bool on = radio.testRPD();
    lis.samples++;
    lis.tickSamples++;
    if (on) {
      lis.rpd++;
      lis.tickRpd++;
      if (!lis.lastRpd) {
        lis.bursts++;
        lis.tickBursts++;
      }
    }
    lis.lastRpd = on;
  }
  uint32_t now = millis();
  if (now - lis.startMs >= lis.windowMs) {
    listenFinish();
    return;
  }
  if (now - lis.tickStartMs >= LISTEN_TICK_MS) {
    lis.tickStartMs += LISTEN_TICK_MS;
    emitListenTick();
  }
}

// ---------------------------------------------------------------------------
// Capture (raw promiscuous dump, gated on RPD)
// ---------------------------------------------------------------------------
static void captureFinish() {
  radioIdle();
  mode = MODE_IDLE;
  JsonDocument doc;
  doc["event"] = "capture_done";
  doc["ch"] = cap.ch;
  doc["rate"] = RATES[cap.rateIdx].name;
  doc["gated"] = cap.gated;
  doc["ungated"] = cap.ungated;
  doc["emitted"] = cap.emitted;
  addId(doc, cap.req);
  emit(doc);
}

static void captureTick() {
  uint8_t pipe;
  uint8_t buf[PAYLOAD_MAX];
  while (radio.available(&pipe)) {
    radio.read(buf, PAYLOAD_MAX);
    // RPD is a live snapshot: high here means a strong signal is on the air
    // right now, i.e. this capture overlaps a real transmission.
    if (!radio.testRPD()) {
      cap.ungated++;
      continue;
    }
    cap.gated++;
    if (cap.emitted >= cap.maxLines) continue;
    char hex[PAYLOAD_MAX * 2 + 1];
    toHex(buf, PAYLOAD_MAX, hex);
    JsonDocument doc;
    doc["event"] = "cap";
    doc["t"] = millis() - cap.startMs;
    doc["addr"] = SNIFF_ADDR_HEX[pipe & 1];
    doc["payload"] = hex;
    emit(doc);
    cap.emitted++;
  }
  if (millis() - cap.startMs >= cap.windowMs) captureFinish();
}

// ---------------------------------------------------------------------------
// Serial input
// ---------------------------------------------------------------------------
static char lineBuf[LINE_MAX];
static size_t lineLen = 0;
static bool lineOverflow = false;

static void readSerial() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      if (lineOverflow) {
        Request req = {false, 0};
        emitError(req, nullptr, "line_too_long");
      } else if (lineLen > 0) {
        lineBuf[lineLen] = '\0';
        handleLine(lineBuf);
      }
      lineLen = 0;
      lineOverflow = false;
    } else if (lineLen < LINE_MAX - 1) {
      lineBuf[lineLen++] = c;
    } else {
      lineOverflow = true;
    }
  }
}

// ---------------------------------------------------------------------------
// Arduino entry points
// ---------------------------------------------------------------------------
void setup() {
  // Wi-Fi is never used. Switch it off so the ESP8266's own 2.4 GHz radio
  // doesn't interfere with the nRF24's LNA or load the 3V3 rail.
  WiFi.persistent(false);
  WiFi.mode(WIFI_OFF);
  WiFi.forceSleepBegin();
  delay(1);
  Serial.begin(SERIAL_BAUD);
  delay(50);
  Serial.println();  // separate our output from the ROM bootloader noise
  ensureRadio();
  Request none = {false, 0};
  emitReadyOrPong("ready", none);
  if (!radioOk) emitWarn("radio_not_found");
}

void loop() {
  readSerial();
  if (mode == MODE_LEARN) {
    learnTick();
  } else if (mode == MODE_SCAN) {
    scanTick();
  } else if (mode == MODE_LISTEN) {
    listenTick();
  } else if (mode == MODE_CAPTURE) {
    captureTick();
  }
}
