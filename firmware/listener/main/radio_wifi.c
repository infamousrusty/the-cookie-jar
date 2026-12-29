/*
 * Wi-Fi: listens for the beacons of networks on every channel, and joins the one that was
 * set.
 *
 * Nothing is sent to look for a network. A board that does not hear its own stays silent,
 * so one that is carried around does not call out its name.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <string.h>

#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"

#include "radios.h"

/* Beacons come every 102.4 ms. */
#define CHANNEL_MS 120
/* Between two channels, for what comes from the network that this board is in. */
#define AT_HOME_MS 40
/* A channel with more networks than this keeps the strongest. */
#define MOST_NETWORKS 64
#define JOIN_MS 15000
#define REST_MS 60000

enum { JOINED = BIT0, FAILED = BIT1 };

/* All that there are. The driver refuses those that the country does not have. */
static const uint8_t CHANNELS[] = {
    1,   2,   3,   4,   5,   6,   7,   8,   9,   10,  11,  12,  13,  14,
#if CONFIG_SOC_WIFI_SUPPORT_5G
    36,  40,  44,  48,  52,  56,  60,  64,  100, 104, 108, 112, 116, 120,
    124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165, 169, 173, 177,
#endif
};

static const struct settings *s_settings;
static radio_hears s_hears;
static EventGroupHandle_t s_state;
static int64_t s_not_before_ms;

static void on_event(void *unused, esp_event_base_t base, int32_t id, void *data)
{
    (void)unused;
    (void)data;
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_state, JOINED);
    } else if ((base == IP_EVENT && id == IP_EVENT_STA_LOST_IP) ||
               (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)) {
        xEventGroupClearBits(s_state, JOINED);
        xEventGroupSetBits(s_state, FAILED);
    }
}

void radio_wifi_start(const struct settings *settings, radio_hears hears)
{
    const wifi_init_config_t start = WIFI_INIT_CONFIG_DEFAULT();
    s_settings = settings;
    s_hears = hears;
    s_state = xEventGroupCreate();
    ESP_ERROR_CHECK(s_state == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_t *const network = esp_netif_create_default_wifi_sta();
    /* What the router lists it as. */
    ESP_ERROR_CHECK(esp_netif_set_hostname(network, "cookiejar-listener"));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_wifi_init(&start));
    /* The name and the password are kept in one place, which is not the driver's. */
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    /* A country that the driver does not know leaves it at what every country allows. */
    if (esp_wifi_set_country_code(settings->country, true) != ESP_OK) {
        ESP_ERROR_CHECK(esp_wifi_set_country_code("01", true));
    }
    ESP_ERROR_CHECK(esp_wifi_start());
}

static const char *auth_word(wifi_auth_mode_t mode)
{
    switch (mode) {
    case WIFI_AUTH_OPEN:
        return "OPEN";
    case WIFI_AUTH_WEP:
        return "WEP";
    case WIFI_AUTH_WPA_PSK:
        return "WPA";
    case WIFI_AUTH_WPA2_PSK:
        return "WPA2";
    case WIFI_AUTH_WPA_WPA2_PSK:
        return "WPA/WPA2";
    case WIFI_AUTH_WPA3_PSK:
    case WIFI_AUTH_WPA3_EXT_PSK:
    case WIFI_AUTH_WPA3_EXT_PSK_MIXED_MODE:
        return "WPA3";
    case WIFI_AUTH_WPA2_WPA3_PSK:
        return "WPA2/WPA3";
    case WIFI_AUTH_WPA_ENTERPRISE:
        return "WPA-EAP";
    case WIFI_AUTH_WPA2_ENTERPRISE:
        return "WPA2-EAP";
    case WIFI_AUTH_WPA2_WPA3_ENTERPRISE:
        return "WPA2/WPA3-EAP";
    case WIFI_AUTH_WPA3_ENTERPRISE:
    case WIFI_AUTH_WPA3_ENT_192:
        return "WPA3-EAP";
    case WIFI_AUTH_WAPI_PSK:
        return "WAPI";
    case WIFI_AUTH_OWE:
        return "OWE";
    case WIFI_AUTH_DPP:
        return "DPP";
    default:
        return NULL; /* Not known, and not guessed. */
    }
}

static void tell(const wifi_ap_record_t *network)
{
    struct heard heard = {.ms = radio_now_ms(),
                          .kind = HEARD_WIFI,
                          .rssi = network->rssi,
                          .channel = network->primary,
                          .address_length = sizeof network->bssid,
                          .auth = auth_word(network->authmode)};
    memcpy(heard.address, network->bssid, sizeof network->bssid);
    /* A hidden name is empty, or as long as the right one and all zeros. */
    if (network->ssid[0] != '\0') {
        heard.name_length = (uint8_t)strnlen((const char *)network->ssid, 32);
        memcpy(heard.name, network->ssid, heard.name_length);
    }
    s_hears(&heard);
}

/* At least WPA2 when there is a password: a network with the same name and less is another. */
static bool is_ours(const wifi_ap_record_t *network)
{
    if (s_settings->wifi_name[0] == '\0' ||
        strcmp((const char *)network->ssid, s_settings->wifi_name) != 0) {
        return false;
    }
    switch (network->authmode) {
    case WIFI_AUTH_OPEN:
    case WIFI_AUTH_OWE:
        return s_settings->wifi_password[0] == '\0';
    case WIFI_AUTH_WPA2_PSK:
    case WIFI_AUTH_WPA_WPA2_PSK:
    case WIFI_AUTH_WPA3_PSK:
    case WIFI_AUTH_WPA2_WPA3_PSK:
        return s_settings->wifi_password[0] != '\0';
    default:
        return false;
    }
}

static void join(const wifi_ap_record_t *network)
{
    wifi_config_t config = {.sta = {.channel = network->primary,
                                    .bssid_set = true,
                                    .sae_pwe_h2e = WPA3_SAE_PWE_BOTH,
                                    .pmf_cfg = {.capable = true}}};
    memcpy(config.sta.bssid, network->bssid, sizeof network->bssid);
    /* Both fields may be full, without an end. */
    memcpy(config.sta.ssid, s_settings->wifi_name, strlen(s_settings->wifi_name));
    memcpy(config.sta.password, s_settings->wifi_password, strlen(s_settings->wifi_password));
    config.sta.threshold.authmode =
        s_settings->wifi_password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;

    xEventGroupClearBits(s_state, FAILED);
    if (esp_wifi_set_config(WIFI_IF_STA, &config) != ESP_OK || esp_wifi_connect() != ESP_OK ||
        !(xEventGroupWaitBits(s_state, JOINED | FAILED, pdFALSE, pdFALSE, pdMS_TO_TICKS(JOIN_MS)) &
          JOINED)) {
        esp_wifi_disconnect();
        /* A wrong password stays wrong, and a radio that joins does not listen. */
        s_not_before_ms = radio_now_ms() + REST_MS;
    }
}

/* One channel after the other, and not all in one go: the driver keeps in memory what it
 * heard until the end. */
static void listen_on(uint8_t channel, wifi_ap_record_t *best)
{
    const wifi_scan_config_t scan = {.channel = channel,
                                     .show_hidden = true,
                                     .scan_type = WIFI_SCAN_TYPE_PASSIVE,
                                     .scan_time = {.passive = CHANNEL_MS},
                                     .coex_background_scan = true,
                                     .max_scan_ap_num = MOST_NETWORKS};
    wifi_ap_record_t network;
    if (esp_wifi_scan_start(&scan, true) != ESP_OK) {
        return;
    }
    while (esp_wifi_scan_get_ap_record(&network) == ESP_OK) {
        if (s_settings->hear_wifi) {
            tell(&network);
        }
        if (is_ours(&network) && network.rssi > best->rssi) {
            *best = network;
        }
    }
    esp_wifi_clear_ap_list();
    vTaskDelay(pdMS_TO_TICKS(AT_HOME_MS));
}

void radio_wifi_round(void)
{
    const bool wants_to_join = !radio_wifi_is_joined() && s_settings->wifi_name[0] != '\0' &&
                               radio_now_ms() >= s_not_before_ms;
    wifi_ap_record_t best = {.rssi = INT8_MIN};
    if (!s_settings->hear_wifi && !wants_to_join) {
        return;
    }
    for (size_t i = 0; i < sizeof CHANNELS; i++) {
        listen_on(CHANNELS[i], &best);
    }
    if (wants_to_join && best.rssi > INT8_MIN) {
        join(&best);
    }
}

bool radio_wifi_is_joined(void)
{
    return xEventGroupGetBits(s_state) & JOINED;
}

bool radio_wifi_wait(uint32_t ms)
{
    return xEventGroupWaitBits(s_state, JOINED, pdFALSE, pdFALSE, pdMS_TO_TICKS(ms)) & JOINED;
}
