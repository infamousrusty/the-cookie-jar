/* SPDX-License-Identifier: Apache-2.0 */
#include "store.h"

#include "esp_err.h"
#include "nvs.h"
#include "nvs_flash.h"

#define SPACE "listener"

enum { HEAR_WIFI = 1, HEAR_BLE = 2, HEAR_802154 = 4 };

void store_start(void)
{
    const esp_err_t error = nvs_flash_init();
    if (error == ESP_ERR_NVS_NO_FREE_PAGES || error == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        /* What another firmware left there. */
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    } else {
        ESP_ERROR_CHECK(error);
    }
}

static void load_text(nvs_handle_t store, const char *key, char *text, size_t size)
{
    nvs_get_str(store, key, text, &size);
}

void store_load(struct settings *settings)
{
    nvs_handle_t store;
    uint8_t hear;
    if (nvs_open(SPACE, NVS_READONLY, &store) != ESP_OK) {
        return; /* Nothing was ever saved. */
    }
    load_text(store, "wifi-name", settings->wifi_name, sizeof settings->wifi_name);
    load_text(store, "wifi-password", settings->wifi_password, sizeof settings->wifi_password);
    load_text(store, "host", settings->host, sizeof settings->host);
    load_text(store, "token", settings->token, sizeof settings->token);
    load_text(store, "certificate", settings->certificate, sizeof settings->certificate);
    load_text(store, "country", settings->country, sizeof settings->country);
    nvs_get_u16(store, "port", &settings->port);
    nvs_get_i8(store, "gps-pin", &settings->gps_pin);
    nvs_get_u32(store, "gps-baud", &settings->gps_baud);
    if (nvs_get_u8(store, "hear", &hear) == ESP_OK) {
        settings->hear_wifi = hear & HEAR_WIFI;
        settings->hear_ble = hear & HEAR_BLE;
        settings->hear_802154 = hear & HEAR_802154;
    }
    nvs_close(store);
}

bool store_save(const struct settings *settings)
{
    nvs_handle_t store;
    if (nvs_open(SPACE, NVS_READWRITE, &store) != ESP_OK) {
        return false;
    }
    const uint8_t hear = (settings->hear_wifi ? HEAR_WIFI : 0) |
                         (settings->hear_ble ? HEAR_BLE : 0) |
                         (settings->hear_802154 ? HEAR_802154 : 0);
    const bool saved = nvs_set_str(store, "wifi-name", settings->wifi_name) == ESP_OK &&
                       nvs_set_str(store, "wifi-password", settings->wifi_password) == ESP_OK &&
                       nvs_set_str(store, "host", settings->host) == ESP_OK &&
                       nvs_set_str(store, "token", settings->token) == ESP_OK &&
                       nvs_set_str(store, "certificate", settings->certificate) == ESP_OK &&
                       nvs_set_str(store, "country", settings->country) == ESP_OK &&
                       nvs_set_u16(store, "port", settings->port) == ESP_OK &&
                       nvs_set_i8(store, "gps-pin", settings->gps_pin) == ESP_OK &&
                       nvs_set_u32(store, "gps-baud", settings->gps_baud) == ESP_OK &&
                       nvs_set_u8(store, "hear", hear) == ESP_OK && nvs_commit(store) == ESP_OK;
    nvs_close(store);
    return saved;
}

bool store_forget(void)
{
    /* The whole of it, so that no older copy of a password stays behind on a page. */
    return nvs_flash_deinit() == ESP_OK && nvs_flash_erase() == ESP_OK;
}
