#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "btstack.h"
#include "pico/cyw43_arch.h"
#include "pico/stdlib.h"
#include "pico/unique_id.h"

#include "lwip/apps/mqtt.h"
#include "lwip/dns.h"
#include "lwip/ip_addr.h"
#include "lwip/netif.h"

#ifndef WIFI_SSID
#define WIFI_SSID ""
#endif

#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD ""
#endif

#ifndef MQTT_SERVER
#define MQTT_SERVER ""
#endif

#ifndef MQTT_PORT
#define MQTT_PORT 1883
#endif

#ifndef MQTT_TOPIC_PREFIX
#define MQTT_TOPIC_PREFIX "iot"
#endif

#ifndef MQTT_DEVICE_ID
#define MQTT_DEVICE_ID "pico-joystick-01"
#endif

#ifndef BT_CONTROLLER_ADDRESS
#define BT_CONTROLLER_ADDRESS ""
#endif

#ifndef BT_CONTROLLER_NAME
#define BT_CONTROLLER_NAME "Wireless Controller"
#endif

#define HID_DESCRIPTOR_STORAGE_SIZE 512
#define MQTT_TOPIC_LEN 128
#define MQTT_PAYLOAD_LEN 320
#define MQTT_KEEP_ALIVE_S 30
#define PUBLISH_INTERVAL_MS 50
#define STATUS_INTERVAL_MS 2000
#define RECONNECT_INTERVAL_MS 7000
#define CHANGE_THRESHOLD 0.025f

#define HID_USAGE_PAGE_GENERIC_DESKTOP 0x01
#define HID_USAGE_PAGE_BUTTON 0x09
#define HID_USAGE_X 0x30
#define HID_USAGE_Y 0x31
#define HID_USAGE_RX 0x33
#define HID_USAGE_RY 0x34

typedef struct {
    float x;
    float y;
    bool button;
    int32_t raw_x;
    int32_t raw_y;
    uint32_t uptime_ms;
    bool valid;
} joystick_state_t;

static uint8_t hid_descriptor_storage[HID_DESCRIPTOR_STORAGE_SIZE];
static btstack_packet_callback_registration_t hci_event_callback_registration;
static btstack_timer_source_t hid_reconnect_timer;
static btstack_timer_source_t mqtt_reconnect_timer;
static btstack_timer_source_t status_timer;

static bd_addr_t controller_addr;
static bool controller_addr_valid;
static bool hci_working;
static bool hid_connected;
static bool hid_connecting;
static uint16_t hid_cid;
static hid_protocol_mode_t hid_report_mode = HID_PROTOCOL_MODE_REPORT_WITH_FALLBACK_TO_BOOT;

static mqtt_client_t *mqtt_client_inst;
static struct mqtt_connect_client_info_t mqtt_client_info;
static ip_addr_t mqtt_server_addr;
static bool mqtt_connected;
static bool mqtt_connecting;
static char mqtt_client_id[48];
static char topic_telemetry[MQTT_TOPIC_LEN];
static char topic_status[MQTT_TOPIC_LEN];
static char topic_events[MQTT_TOPIC_LEN];
static char topic_online[MQTT_TOPIC_LEN];

static bool wifi_connected;
static joystick_state_t current_state;
static joystick_state_t last_published_state;
static uint32_t last_publish_ms;
static uint32_t last_status_ms;

static uint32_t now_ms(void) {
    return to_ms_since_boot(get_absolute_time());
}

static float clampf(float value, float min_value, float max_value) {
    if (value < min_value) return min_value;
    if (value > max_value) return max_value;
    return value;
}

static float normalize_axis(int32_t value) {
    float normalized;
    if (value >= 0 && value <= 255) {
        normalized = ((float)value - 127.5f) / 127.5f;
    } else if (value >= -128 && value <= 127) {
        normalized = (float)value / 127.0f;
    } else if (value >= 0 && value <= 65535) {
        normalized = ((float)value - 32767.5f) / 32767.5f;
    } else {
        normalized = (float)value / 32767.0f;
    }

    if (fabsf(normalized) < 0.07f) {
        normalized = 0.0f;
    }
    return clampf(normalized, -1.0f, 1.0f);
}

static bool state_changed(const joystick_state_t *a, const joystick_state_t *b) {
    if (!b->valid) return true;
    if (a->button != b->button) return true;
    return fabsf(a->x - b->x) >= CHANGE_THRESHOLD || fabsf(a->y - b->y) >= CHANGE_THRESHOLD;
}

static const char *wifi_auth_name(uint32_t auth) {
    switch (auth) {
        case CYW43_AUTH_OPEN:
            return "OPEN";
        case CYW43_AUTH_WPA_TKIP_PSK:
            return "WPA_TKIP";
        case CYW43_AUTH_WPA2_AES_PSK:
            return "WPA2_AES";
        case CYW43_AUTH_WPA2_MIXED_PSK:
            return "WPA2_MIXED";
        case CYW43_AUTH_WPA3_SAE_AES_PSK:
            return "WPA3_SAE";
        case CYW43_AUTH_WPA3_WPA2_AES_PSK:
            return "WPA3_WPA2";
        default:
            return "UNKNOWN";
    }
}

static bool wifi_link_is_up(void) {
    return cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA) == CYW43_LINK_UP;
}

static const char *wifi_ip_string(void) {
    if (!netif_default) {
        return "0.0.0.0";
    }
    return ip4addr_ntoa(netif_ip4_addr(netif_default));
}

static bool connect_wifi(void) {
    if (wifi_link_is_up()) {
        wifi_connected = true;
        return true;
    }

    cyw43_arch_enable_sta_mode();
    printf("Connecting Wi-Fi: %s\n", WIFI_SSID);

    if (strlen(WIFI_PASSWORD) == 0) {
        int result = cyw43_arch_wifi_connect_timeout_ms(WIFI_SSID, WIFI_PASSWORD, CYW43_AUTH_OPEN, 15000);
        wifi_connected = result == 0 && wifi_link_is_up();
        printf("Wi-Fi OPEN result=%d link=%d ip=%s\n", result, cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA), wifi_ip_string());
        return wifi_connected;
    }

    const uint32_t auth_modes[] = {
        CYW43_AUTH_WPA2_AES_PSK,
        CYW43_AUTH_WPA2_MIXED_PSK,
        CYW43_AUTH_WPA3_WPA2_AES_PSK,
        CYW43_AUTH_WPA_TKIP_PSK,
    };

    for (size_t i = 0; i < sizeof(auth_modes) / sizeof(auth_modes[0]); i++) {
        uint32_t auth = auth_modes[i];
        printf("Trying Wi-Fi auth %s\n", wifi_auth_name(auth));
        cyw43_wifi_leave(&cyw43_state, CYW43_ITF_STA);
        sleep_ms(300);

        int result = cyw43_arch_wifi_connect_timeout_ms(WIFI_SSID, WIFI_PASSWORD, auth, 15000);
        int link_status = cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA);
        printf("Wi-Fi auth %s result=%d link=%d ip=%s\n", wifi_auth_name(auth), result, link_status, wifi_ip_string());

        if (result == 0 && link_status == CYW43_LINK_UP) {
            wifi_connected = true;
            return true;
        }
    }

    wifi_connected = false;
    printf("Wi-Fi connection failed; firmware will keep retrying.\n");
    return false;
}

static void mqtt_pub_request_cb(void *arg, err_t err) {
    (void)arg;
    if (err != ERR_OK) {
        printf("MQTT publish failed: %d\n", err);
    }
}

static void mqtt_publish_raw(const char *topic, const char *payload, bool retain) {
    if (!mqtt_client_inst || !mqtt_connected || !mqtt_client_is_connected(mqtt_client_inst)) {
        return;
    }

    cyw43_arch_lwip_begin();
    mqtt_publish(
        mqtt_client_inst,
        topic,
        payload,
        strlen(payload),
        0,
        retain ? 1 : 0,
        mqtt_pub_request_cb,
        NULL
    );
    cyw43_arch_lwip_end();
}

static void publish_event(const char *event) {
    char payload[MQTT_PAYLOAD_LEN];
    snprintf(
        payload,
        sizeof(payload),
        "{\"device_id\":\"%s\",\"service\":\"joystick\",\"mode\":\"bluetooth_hid\",\"event\":\"%s\",\"controller\":\"%s\",\"uptime_ms\":%lu}",
        MQTT_DEVICE_ID,
        event,
        BT_CONTROLLER_NAME,
        (unsigned long)now_ms()
    );
    mqtt_publish_raw(topic_events, payload, false);
}

static void publish_joystick(bool retain) {
    if (!current_state.valid) {
        return;
    }

    char payload[MQTT_PAYLOAD_LEN];
    snprintf(
        payload,
        sizeof(payload),
        "{\"device_id\":\"%s\",\"service\":\"joystick\",\"mode\":\"bluetooth_hid\",\"controller\":\"%s\",\"connected\":%s,\"raw_x\":%ld,\"raw_y\":%ld,\"x\":%.3f,\"y\":%.3f,\"button\":%s,\"uptime_ms\":%lu}",
        MQTT_DEVICE_ID,
        BT_CONTROLLER_NAME,
        hid_connected ? "true" : "false",
        (long)current_state.raw_x,
        (long)current_state.raw_y,
        current_state.x,
        current_state.y,
        current_state.button ? "true" : "false",
        (unsigned long)current_state.uptime_ms
    );

    mqtt_publish_raw(retain ? topic_status : topic_telemetry, payload, retain);
}

static void publish_status_message(const char *event) {
    char payload[MQTT_PAYLOAD_LEN];
    snprintf(
        payload,
        sizeof(payload),
        "{\"device_id\":\"%s\",\"service\":\"joystick\",\"mode\":\"bluetooth_hid\",\"event\":\"%s\",\"controller\":\"%s\",\"connected\":%s,\"uptime_ms\":%lu}",
        MQTT_DEVICE_ID,
        event,
        BT_CONTROLLER_NAME,
        hid_connected ? "true" : "false",
        (unsigned long)now_ms()
    );
    mqtt_publish_raw(topic_status, payload, true);
}

static void maybe_publish_joystick(void) {
    uint32_t now = now_ms();
    bool due = now - last_publish_ms >= PUBLISH_INTERVAL_MS;
    bool changed = state_changed(&current_state, &last_published_state);

    if (!due && !changed) {
        return;
    }

    publish_joystick(false);
    if (changed || now - last_status_ms >= STATUS_INTERVAL_MS) {
        publish_joystick(true);
        last_status_ms = now;
        last_published_state = current_state;
    }
    last_publish_ms = now;
}

static void status_timer_handler(btstack_timer_source_t *timer) {
    if (current_state.valid) {
        publish_joystick(true);
    } else {
        publish_status_message(hid_connected ? "connected" : "waiting_for_controller");
    }

    btstack_run_loop_set_timer(timer, STATUS_INTERVAL_MS);
    btstack_run_loop_add_timer(timer);
}

static void mqtt_connection_cb(mqtt_client_t *client, void *arg, mqtt_connection_status_t status) {
    (void)client;
    (void)arg;

    mqtt_connecting = false;
    if (status == MQTT_CONNECT_ACCEPTED) {
        mqtt_connected = true;
        printf("MQTT connected\n");
        mqtt_publish_raw(topic_online, "1", true);
        publish_event("mqtt_connected");
        publish_status_message("mqtt_connected");
        return;
    }

    mqtt_connected = false;
    printf("MQTT connection status: %d\n", status);
}

static void mqtt_connect_to_addr(void) {
    if (mqtt_connected || mqtt_connecting) {
        return;
    }

    cyw43_arch_lwip_begin();
    if (mqtt_client_inst && !mqtt_client_is_connected(mqtt_client_inst)) {
        mqtt_client_free(mqtt_client_inst);
        mqtt_client_inst = NULL;
    }
    mqtt_client_inst = mqtt_client_new();
    cyw43_arch_lwip_end();

    if (!mqtt_client_inst) {
        printf("MQTT client allocation failed\n");
        return;
    }

    mqtt_client_info.client_id = mqtt_client_id;
    mqtt_client_info.keep_alive = MQTT_KEEP_ALIVE_S;
    mqtt_client_info.client_user = NULL;
    mqtt_client_info.client_pass = NULL;
    mqtt_client_info.will_topic = topic_online;
    mqtt_client_info.will_msg = "0";
    mqtt_client_info.will_qos = 0;
    mqtt_client_info.will_retain = 1;

    printf("Connecting MQTT to %s:%d\n", ipaddr_ntoa(&mqtt_server_addr), MQTT_PORT);
    mqtt_connecting = true;

    cyw43_arch_lwip_begin();
    err_t err = mqtt_client_connect(
        mqtt_client_inst,
        &mqtt_server_addr,
        MQTT_PORT,
        mqtt_connection_cb,
        NULL,
        &mqtt_client_info
    );
    cyw43_arch_lwip_end();

    if (err != ERR_OK) {
        printf("mqtt_client_connect failed: %d\n", err);
        mqtt_connecting = false;
    }
}

static void dns_found_cb(const char *hostname, const ip_addr_t *ipaddr, void *arg) {
    (void)hostname;
    (void)arg;

    mqtt_connecting = false;
    if (!ipaddr) {
        printf("DNS lookup failed for %s\n", MQTT_SERVER);
        return;
    }
    mqtt_server_addr = *ipaddr;
    mqtt_connect_to_addr();
}

static void mqtt_reconnect_timer_handler(btstack_timer_source_t *timer) {
    if (!wifi_link_is_up()) {
        wifi_connected = false;
        mqtt_connected = false;
        mqtt_connecting = false;
        connect_wifi();
    }

    if (mqtt_client_inst && mqtt_client_is_connected(mqtt_client_inst)) {
        mqtt_connected = true;
    } else {
        mqtt_connected = false;
    }

    if (wifi_connected && !mqtt_connected && !mqtt_connecting) {
        if (ipaddr_aton(MQTT_SERVER, &mqtt_server_addr)) {
            mqtt_connect_to_addr();
        } else {
            mqtt_connecting = true;
            cyw43_arch_lwip_begin();
            err_t err = dns_gethostbyname(MQTT_SERVER, &mqtt_server_addr, dns_found_cb, NULL);
            cyw43_arch_lwip_end();
            if (err == ERR_OK) {
                mqtt_connecting = false;
                mqtt_connect_to_addr();
            } else if (err != ERR_INPROGRESS) {
                printf("DNS request failed: %d\n", err);
                mqtt_connecting = false;
            }
        }
    }

    btstack_run_loop_set_timer(timer, RECONNECT_INTERVAL_MS);
    btstack_run_loop_add_timer(timer);
}

static bool parse_direct_controller_report(const uint8_t *report, uint16_t len, joystick_state_t *out) {
    if (len < 7) {
        return false;
    }

    uint8_t report_id = report[0];
    uint8_t lx;
    uint8_t ly;
    uint8_t buttons0 = 0;
    uint8_t buttons2 = 0;

    if (report_id == 0x01 && len >= 7) {
        lx = report[1];
        ly = report[2];
        buttons0 = report[5];
    } else if (report_id == 0x11 && len >= 10) {
        lx = report[3];
        ly = report[4];
        buttons0 = report[7];
        buttons2 = report[9];
    } else {
        return false;
    }

    out->raw_x = lx;
    out->raw_y = ly;
    out->x = normalize_axis(lx);
    out->y = -normalize_axis(ly);
    out->button = (buttons0 & 0x20u) != 0 || (buttons2 & 0x01u) != 0;
    out->uptime_ms = now_ms();
    out->valid = true;
    return true;
}

static bool parse_hid_descriptor_report(const uint8_t *report, uint16_t len, joystick_state_t *out) {
    if (!hid_cid || len == 0) {
        return false;
    }

    const uint8_t *descriptor = hid_descriptor_storage_get_descriptor_data(hid_cid);
    uint16_t descriptor_len = hid_descriptor_storage_get_descriptor_len(hid_cid);
    if (!descriptor || descriptor_len == 0) {
        return false;
    }

    bool have_x = false;
    bool have_y = false;
    bool stop_button = false;
    int32_t raw_x = 0;
    int32_t raw_y = 0;

    btstack_hid_parser_t parser;
    btstack_hid_parser_init(&parser, descriptor, descriptor_len, HID_REPORT_TYPE_INPUT, report, len);
    while (btstack_hid_parser_has_more(&parser)) {
        uint16_t usage_page;
        uint16_t usage;
        int32_t value;
        btstack_hid_parser_get_field(&parser, &usage_page, &usage, &value);

        if (usage_page == HID_USAGE_PAGE_GENERIC_DESKTOP) {
            if (usage == HID_USAGE_X || usage == HID_USAGE_RX) {
                if (!have_x) {
                    raw_x = value;
                    have_x = true;
                }
            } else if (usage == HID_USAGE_Y || usage == HID_USAGE_RY) {
                if (!have_y) {
                    raw_y = value;
                    have_y = true;
                }
            }
        } else if (usage_page == HID_USAGE_PAGE_BUTTON && value) {
            if (usage == 1 || usage == 10 || usage == 13) {
                stop_button = true;
            }
        }
    }

    if (!have_x || !have_y) {
        return false;
    }

    out->raw_x = raw_x;
    out->raw_y = raw_y;
    out->x = normalize_axis(raw_x);
    out->y = -normalize_axis(raw_y);
    out->button = stop_button;
    out->uptime_ms = now_ms();
    out->valid = true;
    return true;
}

static void handle_hid_report(const uint8_t *report, uint16_t len) {
    if (len > 0 && report[0] == 0xa1) {
        report++;
        len--;
    }

    joystick_state_t parsed = {0};
    if (!parse_hid_descriptor_report(report, len, &parsed)) {
        if (!parse_direct_controller_report(report, len, &parsed)) {
            return;
        }
    }

    current_state = parsed;
    maybe_publish_joystick();
}

static void hid_try_connect(void) {
    if (!hci_working || hid_connected || hid_connecting || !controller_addr_valid) {
        return;
    }

    printf("Connecting Bluetooth HID controller %s (%s)\n", BT_CONTROLLER_NAME, BT_CONTROLLER_ADDRESS);
    uint8_t status = hid_host_connect(controller_addr, hid_report_mode, &hid_cid);
    if (status == ERROR_CODE_SUCCESS) {
        hid_connecting = true;
    } else {
        printf("hid_host_connect failed: 0x%02x\n", status);
    }
}

static void hid_reconnect_timer_handler(btstack_timer_source_t *timer) {
    hid_try_connect();
    btstack_run_loop_set_timer(timer, RECONNECT_INTERVAL_MS);
    btstack_run_loop_add_timer(timer);
}

static void packet_handler(uint8_t packet_type, uint16_t channel, uint8_t *packet, uint16_t size) {
    (void)channel;
    (void)size;

    uint8_t event;
    uint8_t status;
    bd_addr_t event_addr;

    if (packet_type != HCI_EVENT_PACKET) {
        return;
    }

    event = hci_event_packet_get_type(packet);
    switch (event) {
        case BTSTACK_EVENT_STATE:
            if (btstack_event_state_get_state(packet) == HCI_STATE_WORKING) {
                bd_addr_t local_addr;
                hci_working = true;
                gap_local_bd_addr(local_addr);
                printf("BTstack ready on %s\n", bd_addr_to_str(local_addr));
                publish_status_message("bluetooth_ready");
                hid_try_connect();
            }
            break;

        case HCI_EVENT_PIN_CODE_REQUEST:
            hci_event_pin_code_request_get_bd_addr(packet, event_addr);
            printf("PIN request, using 0000\n");
            gap_pin_code_response(event_addr, "0000");
            break;

        case HCI_EVENT_USER_CONFIRMATION_REQUEST:
            hci_event_user_confirmation_request_get_bd_addr(packet, event_addr);
            printf("SSP confirmation auto-accepted\n");
            gap_ssp_confirmation_response(event_addr);
            break;

        case HCI_EVENT_HID_META:
            switch (hci_event_hid_meta_get_subevent_code(packet)) {
                case HID_SUBEVENT_INCOMING_CONNECTION:
                    hid_host_accept_connection(
                        hid_subevent_incoming_connection_get_hid_cid(packet),
                        hid_report_mode
                    );
                    break;

                case HID_SUBEVENT_CONNECTION_OPENED:
                    status = hid_subevent_connection_opened_get_status(packet);
                    hid_connecting = false;
                    if (status != ERROR_CODE_SUCCESS) {
                        printf("HID connection failed: 0x%02x\n", status);
                        hid_connected = false;
                        hid_cid = 0;
                        publish_status_message("controller_connect_failed");
                        return;
                    }
                    hid_connected = true;
                    hid_cid = hid_subevent_connection_opened_get_hid_cid(packet);
                    printf("HID controller connected\n");
                    cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 1);
                    publish_event("controller_connected");
                    publish_status_message("controller_connected");
                    break;

                case HID_SUBEVENT_DESCRIPTOR_AVAILABLE:
                    status = hid_subevent_descriptor_available_get_status(packet);
                    if (status == ERROR_CODE_SUCCESS) {
                        printf("HID descriptor available\n");
                    } else {
                        printf("HID descriptor unavailable: 0x%02x\n", status);
                    }
                    break;

                case HID_SUBEVENT_REPORT:
                    handle_hid_report(
                        hid_subevent_report_get_report(packet),
                        hid_subevent_report_get_report_len(packet)
                    );
                    break;

                case HID_SUBEVENT_CONNECTION_CLOSED:
                    printf("HID controller disconnected\n");
                    hid_connected = false;
                    hid_connecting = false;
                    hid_cid = 0;
                    current_state.valid = false;
                    cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
                    publish_event("controller_disconnected");
                    publish_status_message("controller_disconnected");
                    break;

                default:
                    break;
            }
            break;

        default:
            break;
    }
}

static void setup_topics(void) {
    snprintf(topic_telemetry, sizeof(topic_telemetry), "%s/%s/telemetry", MQTT_TOPIC_PREFIX, MQTT_DEVICE_ID);
    snprintf(topic_status, sizeof(topic_status), "%s/%s/status/joystick", MQTT_TOPIC_PREFIX, MQTT_DEVICE_ID);
    snprintf(topic_events, sizeof(topic_events), "%s/%s/events", MQTT_TOPIC_PREFIX, MQTT_DEVICE_ID);
    snprintf(topic_online, sizeof(topic_online), "%s/%s/status/online", MQTT_TOPIC_PREFIX, MQTT_DEVICE_ID);
}

static void setup_client_id(void) {
    char unique_id[17];
    pico_get_unique_board_id_string(unique_id, sizeof(unique_id));
    snprintf(mqtt_client_id, sizeof(mqtt_client_id), "%s-%s", MQTT_DEVICE_ID, unique_id + 8);
}

static void setup_hid_host(void) {
    l2cap_init();
    hid_host_init(hid_descriptor_storage, sizeof(hid_descriptor_storage));
    hid_host_register_packet_handler(packet_handler);

    gap_set_local_name("Pico W2 MQTT HID Host 00:00:00:00:00:00");
    gap_ssp_set_enable(1);
    gap_ssp_set_io_capability(SSP_IO_CAPABILITY_NO_INPUT_NO_OUTPUT);
    gap_ssp_set_auto_accept(1);
    gap_set_default_link_policy_settings(LM_LINK_POLICY_ENABLE_SNIFF_MODE | LM_LINK_POLICY_ENABLE_ROLE_SWITCH);
    hci_set_master_slave_policy(HCI_ROLE_MASTER);
    gap_discoverable_control(1);

    hci_event_callback_registration.callback = &packet_handler;
    hci_add_event_handler(&hci_event_callback_registration);

    if (strlen(BT_CONTROLLER_ADDRESS) > 0) {
        controller_addr_valid = sscanf_bd_addr(BT_CONTROLLER_ADDRESS, controller_addr);
        if (controller_addr_valid) {
            printf("Configured controller: %s %s\n", BT_CONTROLLER_NAME, BT_CONTROLLER_ADDRESS);
        } else {
            printf("Invalid BT_CONTROLLER_ADDRESS: %s\n", BT_CONTROLLER_ADDRESS);
        }
    } else {
        printf("No BT_CONTROLLER_ADDRESS configured; waiting for an incoming HID connection.\n");
    }
}

static void setup_timers(void) {
    btstack_run_loop_set_timer_handler(&hid_reconnect_timer, hid_reconnect_timer_handler);
    btstack_run_loop_set_timer(&hid_reconnect_timer, RECONNECT_INTERVAL_MS);
    btstack_run_loop_add_timer(&hid_reconnect_timer);

    btstack_run_loop_set_timer_handler(&mqtt_reconnect_timer, mqtt_reconnect_timer_handler);
    btstack_run_loop_set_timer(&mqtt_reconnect_timer, 1000);
    btstack_run_loop_add_timer(&mqtt_reconnect_timer);

    btstack_run_loop_set_timer_handler(&status_timer, status_timer_handler);
    btstack_run_loop_set_timer(&status_timer, STATUS_INTERVAL_MS);
    btstack_run_loop_add_timer(&status_timer);
}

int main(void) {
    stdio_init_all();
    sleep_ms(1500);
    printf("Pico W2 Bluetooth HID -> MQTT starting\n");

    setup_topics();
    setup_client_id();

    if (cyw43_arch_init()) {
        panic("CYW43 init failed");
    }

    cyw43_arch_gpio_put(CYW43_WL_GPIO_LED_PIN, 0);
    connect_wifi();
    if (wifi_connected) {
        printf("Wi-Fi connected: %s\n", wifi_ip_string());
    }

    setup_hid_host();
    setup_timers();
    hci_power_control(HCI_POWER_ON);

    btstack_run_loop_execute();
    return 0;
}
