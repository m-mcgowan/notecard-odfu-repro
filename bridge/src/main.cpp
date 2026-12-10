// Transparent USB <-> Notecard serial bridge.
//
// Every byte from the PC goes to the Notecard's main UART, and every byte from
// the Notecard goes to the PC, unchanged. The one exception is a line starting
// with '#' from the PC (never valid Notecard input): "#bridge?" is answered by
// the bridge itself and never reaches the Notecard.
//
// Platforms:
//   ESP32-S3: USB-Serial/JTAG <-> UART1 on the pins set in platformio.ini.
//   STM32 (Blues Swan R5 in a Notecarrier): native USB CDC <-> Serial1, the Feather
//   TX/RX pins the Notecarrier wires to the Notecard.

#include <Arduino.h>

#include "line_filter.h"

#ifndef BRIDGE_BOARD
#error "BRIDGE_BOARD must be defined (see platformio.ini)"
#endif

static constexpr const char* kVersion = "1";

#if defined(ARDUINO_ARCH_ESP32)

#include "esp_task_wdt.h"

HardwareSerial NotecardSerial(1);

#define BRIDGE_STR_(x) #x
#define BRIDGE_STR(x) BRIDGE_STR_(x)
static constexpr const char* kPins = "nc_rx=" BRIDGE_STR(BRIDGE_NOTECARD_RX) " nc_tx=" BRIDGE_STR(BRIDGE_NOTECARD_TX);

static void begin_ports() {
#ifdef BRIDGE_AUX_EN
    // Enable the board's AUX serial path to the Notecard.
    pinMode(BRIDGE_AUX_EN, OUTPUT);
    digitalWrite(BRIDGE_AUX_EN, HIGH);
#endif
    Serial.setRxBufferSize(4096);
    Serial.setTxBufferSize(4096);
    Serial.begin(115200);  // USB-Serial/JTAG: the rate is ignored
    NotecardSerial.setRxBufferSize(16384);
    NotecardSerial.begin(BRIDGE_NOTECARD_BAUD, SERIAL_8N1, BRIDGE_NOTECARD_RX, BRIDGE_NOTECARD_TX);
    // Never block on the USB side: with no host reading, a blocking write stalls
    // the whole bridge (seen on hardware while the Notecard streamed trace).
    Serial.setTxTimeoutMs(0);
    // If the loop ever stalls anyway, reboot rather than hang silently.
    esp_task_wdt_config_t wdt = {};
    wdt.timeout_ms = 5000;
    wdt.trigger_panic = true;
    esp_task_wdt_reconfigure(&wdt);
    esp_task_wdt_add(nullptr);
}

static void loop_alive() { esp_task_wdt_reset(); }

// Write to the PC as fast as the host drains it. Drop the rest only when the
// host has taken nothing for kStallMs (no one reading), so a closed port can't
// stall the bridge but a reading host never loses bytes.
static constexpr uint32_t kStallMs = 50;

static void write_to_pc(const uint8_t* data, size_t len) {
    uint32_t last_progress = millis();
    while (len > 0) {
        int room = Serial.availableForWrite();
        size_t n = room > 0 ? Serial.write(data, len < static_cast<size_t>(room) ? len : static_cast<size_t>(room)) : 0;
        if (n > 0) {
            data += n;
            len -= n;
            last_progress = millis();
        } else if (millis() - last_progress >= kStallMs) {
            return;
        } else {
            delay(1);
        }
    }
}

#elif defined(ARDUINO_ARCH_STM32)

#define NotecardSerial Serial1
static constexpr const char* kPins = "nc_port=Serial1";

static void begin_ports() {
    Serial.begin(115200);  // USB CDC: the rate is ignored
    NotecardSerial.begin(BRIDGE_NOTECARD_BAUD);
}

static void loop_alive() {}

static void write_to_pc(const uint8_t* data, size_t len) { Serial.write(data, len); }

#else
#error "unsupported platform: add a begin_ports() for it"
#endif

static LineFilter filter;

static void answer(const char* query) {
    char reply[128];
    if (strcmp(query, "#bridge?") == 0) {
        snprintf(reply, sizeof(reply), "#bridge v%s board=%s %s baud=%d\n", kVersion, BRIDGE_BOARD, kPins,
                 BRIDGE_NOTECARD_BAUD);
    } else {
        snprintf(reply, sizeof(reply), "#bridge unknown query: %s\n", query);
    }
    Serial.print(reply);
}

void setup() {
    begin_ports();
}

void loop() {
    uint8_t buf[256];
    loop_alive();

    // Notecard -> PC
    size_t n = NotecardSerial.available();
    if (n > 0) {
        n = NotecardSerial.readBytes(buf, n < sizeof(buf) ? n : sizeof(buf));
        write_to_pc(buf, n);
    }

    // PC -> Notecard, minus '#' lines
    n = Serial.available();
    if (n > 0) {
        n = Serial.readBytes(buf, n < sizeof(buf) ? n : sizeof(buf));
        uint8_t out[sizeof(buf)];
        size_t out_len = 0;
        for (size_t i = 0; i < n; i++) {
            switch (filter.feed(buf[i])) {
                case LineFilter::Result::Forward: out[out_len++] = buf[i]; break;
                case LineFilter::Result::Swallow: break;
                case LineFilter::Result::Query:
                    if (out_len) { NotecardSerial.write(out, out_len); out_len = 0; }
                    answer(filter.query());
                    break;
            }
        }
        if (out_len) NotecardSerial.write(out, out_len);
    }

    if (n == 0) delay(1);  // idle: let the USB and UART tasks run
}
