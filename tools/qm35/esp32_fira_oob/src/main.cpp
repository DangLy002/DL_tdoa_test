/*
 * FiRa DL-TDoA BLE OOB Advertiser for ESP32 DevKit
 *
 * Broadcasts exact raw BLE Legacy ADV_IND (<=31B, FiRa 0xFFF3) and
 * SCAN_RSP (<=31B, FiRa 0xFFF4) from a single static BLE MAC address,
 * overcoming Windows WinRT's 31-byte / single-publisher limitations.
 *
 * Default payload on boot matches:
 *   launch_4_anchors.py --timing-profile android-oob --symmetric-ids --oob-mode fragmented
 *   (Session=707406378, MAC=a1:a1, Vendor=07:07, IV=01..01, Ch=9, Pre=10,
 *    Slot=2400 RSTU, SlotsPerRr=10, RangingDur=250ms, RoundIdx=0)
 *
 * Runtime USB Serial commands (115200 baud, newline-terminated):
 *   ADV <hex>   - Set raw ADV_IND bytes (1..31 bytes, spaces optional)
 *   RSP <hex>   - Set raw SCAN_RSP bytes (0..31 bytes; empty clears SCAN_RSP)
 *   APPLY       - Stop, apply raw ADV + SCAN_RSP, and restart advertising
 *   STOP        - Stop advertising
 *   STATUS      - Print current BLE MAC, active state, and hex payloads
 */

#include <Arduino.h>
#include <esp_bt.h>
#include <esp_bt_main.h>
#include <esp_gap_ble_api.h>
#include <esp_mac.h>

static uint8_t g_adv_data[31] = {
    // Packet #1 (UUID 0xFFF3, frag 0xF4, AD=31B):
    // 5F 1F = UWB Config Sub-Element (46B) | 02 00 = Untracked Nav
    // 06=MAC(a1 a1) | 04=Ch(9) | 14=Pre(10) | 27=Vendor(07 07) | 28=IV(01..01)
    0x1e, 0x16, 0xf3, 0xff, 0xf4, 0x5f, 0x1f, 0x02,
    0x00, 0x06, 0x02, 0xa1, 0xa1, 0x04, 0x01, 0x09,
    0x14, 0x01, 0x0a, 0x27, 0x02, 0x07, 0x07, 0x28,
    0x06, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01
};
static size_t g_adv_len = 31;

static uint8_t g_rsp_data[31] = {
    // Packet #2 (UUID 0xFFF4, frag 0xF5, AD=27B):
    // 08=Slot(2400 LE) | 1B=SlotsPerRr(10) | 09=RangingDur(250 LE)
    // 52=RoundIdx(0) | 9F=SessionId(0x2A2A2A2A = 707406378)
    0x1a, 0x16, 0xf4, 0xff, 0xf5, 0x08, 0x02, 0x60,
    0x09, 0x1b, 0x01, 0x0a, 0x09, 0x04, 0xfa, 0x00,
    0x00, 0x00, 0x52, 0x01, 0x00, 0x9f, 0x04, 0x2a,
    0x2a, 0x2a, 0x2a
};
static size_t g_rsp_len = 27;

static volatile uint8_t g_config_mask = 0;
static volatile bool g_advertising = false;
static volatile bool g_pending_reconfig = false;
static volatile bool g_busy = false;
static volatile bool g_announce_start = true;

// Alternating primary ADV mode (for passive scanners like iOS nearbyd):
// When g_alt_ms > 0 and g_rsp_len > 0, primary ADV alternates every g_alt_ms ms
// between g_adv_data (phase 0) and g_rsp_data (phase 1) from the same public MAC.
static uint32_t g_alt_ms = 150;
static volatile bool g_alt_running = false;
static volatile uint8_t g_alt_phase = 0;
static unsigned long g_last_alt_ms = 0;

// -1 = AUTO (NONCONN when rsp_len==0 or alt_ms>0; SCAN_IND when rsp_len>0 and alt_ms==0)
static int g_adv_type_override = -1;

static esp_ble_adv_params_t g_adv_params = {
    .adv_int_min        = 0x0020,  // 20 ms
    .adv_int_max        = 0x0030,  // 30 ms
    .adv_type           = ADV_TYPE_NONCONN_IND,
    .own_addr_type      = BLE_ADDR_TYPE_PUBLIC,
    .peer_addr          = {0},
    .peer_addr_type     = BLE_ADDR_TYPE_PUBLIC,
    .channel_map        = ADV_CHNL_ALL,
    .adv_filter_policy  = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY,
};

static const char *adv_type_name(esp_ble_adv_type_t t) {
    switch (t) {
        case ADV_TYPE_IND:         return "IND";
        case ADV_TYPE_SCAN_IND:    return "SCAN";
        case ADV_TYPE_NONCONN_IND: return "NONCONN";
        default:                   return "OTHER";
    }
}

static esp_ble_adv_type_t resolved_adv_type() {
    if (g_adv_type_override >= 0) {
        return (esp_ble_adv_type_t)g_adv_type_override;
    }
    if (g_rsp_len == 0 || g_alt_ms > 0) {
        return ADV_TYPE_NONCONN_IND;
    }
    return ADV_TYPE_SCAN_IND;
}

static void print_hex(const uint8_t *buf, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        if (i > 0) Serial.print(' ');
        if (buf[i] < 0x10) Serial.print('0');
        Serial.print(buf[i], HEX);
    }
}

static void print_status() {
    uint8_t mac[6] = {0};
    esp_read_mac(mac, ESP_MAC_BT);
    Serial.printf("STATUS active=%d mac=%02X:%02X:%02X:%02X:%02X:%02X adv_len=%u rsp_len=%u alt_ms=%u adv_type=%s\n",
                  g_advertising ? 1 : 0,
                  mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                  (unsigned)g_adv_len, (unsigned)g_rsp_len,
                  (unsigned)g_alt_ms, adv_type_name(resolved_adv_type()));
    Serial.print("ADV=");
    print_hex(g_adv_data, g_adv_len);
    Serial.println();
    Serial.print("RSP=");
    print_hex(g_rsp_data, g_rsp_len);
    Serial.println();
}

static void push_raw_config() {
    g_adv_params.adv_type = resolved_adv_type();
    const bool alt_mode = (g_alt_ms > 0 && g_rsp_len > 0);
    const uint8_t *primary_buf = (alt_mode && g_alt_phase == 1) ? g_rsp_data : g_adv_data;
    const size_t primary_len   = (alt_mode && g_alt_phase == 1) ? g_rsp_len  : g_adv_len;
    const bool send_scan_rsp   = (!alt_mode && g_rsp_len > 0 && g_adv_params.adv_type != ADV_TYPE_NONCONN_IND);

    g_config_mask = 0;
    g_busy = true;
    if (primary_len > 0) {
        g_config_mask |= 0x01;
        esp_err_t err = esp_ble_gap_config_adv_data_raw((uint8_t *)primary_buf, (uint32_t)primary_len);
        if (err != ESP_OK) {
            g_config_mask &= ~0x01;
            g_busy = false;
            Serial.printf("ERR adv_raw=0x%x\n", (unsigned)err);
            return;
        }
    }
    if (send_scan_rsp) {
        g_config_mask |= 0x02;
        esp_err_t err = esp_ble_gap_config_scan_rsp_data_raw(g_rsp_data, (uint32_t)g_rsp_len);
        if (err != ESP_OK) {
            g_config_mask &= ~0x02;
            g_busy = false;
            Serial.printf("ERR rsp_raw=0x%x\n", (unsigned)err);
            return;
        }
    }
    if (g_config_mask == 0) {
        g_busy = false;
        Serial.println("ERR EMPTY_ADV");
    }
}

static void start_or_reconfig_adv() {
    g_busy = true;
    if (g_advertising) {
        g_pending_reconfig = true;
        esp_err_t err = esp_ble_gap_stop_advertising();
        if (err != ESP_OK) {
            g_pending_reconfig = false;
            g_advertising = false;
            push_raw_config();
        }
    } else {
        push_raw_config();
    }
}

static void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
    switch (event) {
        case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT:
            g_config_mask &= ~0x01;
            if (g_config_mask == 0) {
                esp_ble_gap_start_advertising(&g_adv_params);
            }
            break;
        case ESP_GAP_BLE_SCAN_RSP_DATA_RAW_SET_COMPLETE_EVT:
            g_config_mask &= ~0x02;
            if (g_config_mask == 0) {
                esp_ble_gap_start_advertising(&g_adv_params);
            }
            break;
        case ESP_GAP_BLE_ADV_START_COMPLETE_EVT:
            g_busy = false;
            if (param->adv_start_cmpl.status == ESP_BT_STATUS_SUCCESS) {
                g_advertising = true;
                g_last_alt_ms = millis();
                if (g_announce_start) {
                    g_announce_start = false;
                    Serial.println("OK ADV_STARTED");
                }
            } else {
                g_advertising = false;
                Serial.printf("ERR ADV_START status=%d\n", (int)param->adv_start_cmpl.status);
            }
            break;
        case ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT:
            g_advertising = false;
            if (g_pending_reconfig) {
                g_pending_reconfig = false;
                push_raw_config();
            } else {
                g_busy = false;
                Serial.println("OK ADV_STOPPED");
            }
            break;
        default:
            break;
    }
}

static int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool parse_hex_bytes(const String &s, uint8_t *out, size_t max_len, size_t &out_len) {
    out_len = 0;
    int hi = -1;
    for (size_t i = 0; i < s.length(); ++i) {
        char c = s[i];
        if (c == ' ' || c == '\t' || c == ':' || c == ',') continue;
        int v = hex_nibble(c);
        if (v < 0) return false;
        if (hi < 0) {
            hi = v;
        } else {
            if (out_len >= max_len) return false;
            out[out_len++] = (uint8_t)((hi << 4) | v);
            hi = -1;
        }
    }
    return hi < 0;
}

static void handle_line(String line) {
    line.trim();
    if (line.isEmpty()) return;

    if (line.equalsIgnoreCase("STATUS")) {
        print_status();
    } else if (line.equalsIgnoreCase("APPLY")) {
        unsigned long t0 = millis();
        while (g_busy && (millis() - t0) < 400) {
            delay(5);
        }
        g_alt_phase = 0;
        g_alt_running = (g_alt_ms > 0 && g_rsp_len > 0);
        g_announce_start = true;
        start_or_reconfig_adv();
    } else if (line.equalsIgnoreCase("STOP")) {
        g_alt_running = false;
        g_pending_reconfig = false;
        if (g_advertising) {
            g_busy = true;
            esp_ble_gap_stop_advertising();
        } else {
            g_busy = false;
            Serial.println("OK ADV_STOPPED");
        }
    } else if (line.startsWith("ALT ") || line.startsWith("alt ")) {
        long ms = line.substring(4).toInt();
        if (ms < 0 || ms > 10000) {
            Serial.println("ERR BAD_ALT");
            return;
        }
        g_alt_ms = (uint32_t)ms;
        g_alt_running = (g_alt_ms > 0 && g_rsp_len > 0 && g_advertising);
        Serial.printf("OK ALT_SET %u\n", (unsigned)g_alt_ms);
    } else if (line.startsWith("ADVTYPE ") || line.startsWith("advtype ")) {
        String arg = line.substring(8);
        arg.trim();
        arg.toUpperCase();
        if (arg == "AUTO") {
            g_adv_type_override = -1;
        } else if (arg == "NONCONN") {
            g_adv_type_override = (int)ADV_TYPE_NONCONN_IND;
        } else if (arg == "SCAN") {
            g_adv_type_override = (int)ADV_TYPE_SCAN_IND;
        } else if (arg == "IND") {
            g_adv_type_override = (int)ADV_TYPE_IND;
        } else {
            Serial.println("ERR BAD_ADVTYPE");
            return;
        }
        Serial.printf("OK ADVTYPE_SET %s\n", adv_type_name(resolved_adv_type()));
    } else if (line.startsWith("ADV ") || line.startsWith("adv ")) {
        uint8_t tmp[31];
        size_t n = 0;
        if (!parse_hex_bytes(line.substring(4), tmp, sizeof(tmp), n) || n == 0) {
            Serial.println("ERR BAD_ADV");
            return;
        }
        memcpy(g_adv_data, tmp, n);
        g_adv_len = n;
        Serial.printf("OK ADV_SET %u\n", (unsigned)n);
    } else if (line.equalsIgnoreCase("RSP") || line.startsWith("RSP ") || line.startsWith("rsp ")) {
        uint8_t tmp[31];
        size_t n = 0;
        String arg = (line.length() > 4) ? line.substring(4) : "";
        if (!parse_hex_bytes(arg, tmp, sizeof(tmp), n)) {
            Serial.println("ERR BAD_RSP");
            return;
        }
        memcpy(g_rsp_data, tmp, n);
        g_rsp_len = n;
        if (g_rsp_len == 0) {
            g_alt_running = false;
        }
        Serial.printf("OK RSP_SET %u\n", (unsigned)n);
    } else {
        Serial.println("ERR UNKNOWN_CMD");
    }
}

void setup() {
    Serial.begin(115200);
    delay(300);
    Serial.println("\n[ESP32-FIRA-OOB] Booting...");

    // Apple nearbyd derives the initiator anchor's 2-byte UWB short MAC from the
    // last 2 bytes of the BLE advertiser's MAC address (overriding TLV 0x06).
    // On ESP32, ESP_MAC_BT = base_mac + 2, so ending base_mac with A1:9F yields
    // public BT MAC 94:E6:86:0D:A1:A1 -> short UWB MAC 0xA1A1 (symmetric).
    uint8_t base_mac[6] = {0x94, 0xE6, 0x86, 0x0D, 0xA1, 0x9F};
    esp_err_t mac_err = esp_base_mac_addr_set(base_mac);
    if (mac_err != ESP_OK) {
        Serial.printf("ERR base_mac=0x%x\n", (unsigned)mac_err);
    }

    if (!btStart()) {
        Serial.println("ERR btStart failed");
        return;
    }
    esp_err_t err = esp_bluedroid_init();
    if (err != ESP_OK) {
        Serial.printf("ERR bluedroid_init=0x%x\n", (unsigned)err);
        return;
    }
    err = esp_bluedroid_enable();
    if (err != ESP_OK) {
        Serial.printf("ERR bluedroid_enable=0x%x\n", (unsigned)err);
        return;
    }
    esp_ble_gap_register_callback(gap_event_handler);

    g_alt_phase = 0;
    g_alt_running = (g_alt_ms > 0 && g_rsp_len > 0);
    g_announce_start = true;
    print_status();
    push_raw_config();
}

static String g_rx_line;

void loop() {
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == '\r') continue;
        if (c == '\n') {
            handle_line(g_rx_line);
            g_rx_line = "";
        } else if (g_rx_line.length() < 200) {
            g_rx_line += c;
        }
    }

    if (g_alt_running && !g_busy && g_advertising && g_alt_ms > 0 && g_rsp_len > 0) {
        unsigned long now = millis();
        if ((now - g_last_alt_ms) >= g_alt_ms) {
            g_alt_phase ^= 1;
            g_announce_start = false;
            start_or_reconfig_adv();
        }
    }

    delay(5);
}
