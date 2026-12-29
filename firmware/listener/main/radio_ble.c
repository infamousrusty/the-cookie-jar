/*
 * Bluetooth Low Energy: what devices advertise, on both kinds of radio signal that they
 * may do it with. Asking for more ("scan request") would be sending, so it is not done.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <string.h>

#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "host/ble_gap.h"
#include "host/ble_hs.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"

#include "radios.h"

/* In units of 0.625 ms. The rest is Wi-Fi's. */
#define EVERY 160
#define SHORT_RANGE 80
#define LONG_RANGE 32

static radio_hears s_hears;
static SemaphoreHandle_t s_lock;
static bool s_is_paused, s_is_ready;
/* The device whose advertisement comes in pieces, of which only the first is read. */
static ble_addr_t s_in_pieces;
static bool s_has_pieces;

static int on_event(struct ble_gap_event *event, void *unused);

/* With the lock. */
static void listen(void)
{
    const struct ble_gap_ext_disc_params near = {
        .itvl = EVERY, .window = SHORT_RANGE, .passive = 1};
    const struct ble_gap_ext_disc_params far = {.itvl = EVERY, .window = LONG_RANGE, .passive = 1};
    if (s_is_ready && !s_is_paused && !ble_gap_disc_active()) {
        ble_gap_ext_disc(BLE_OWN_ADDR_PUBLIC, 0, 0, 0, BLE_HCI_SCAN_FILT_NO_WL, 0, &near, &far,
                         on_event, NULL);
    }
}

static void tell(const struct ble_gap_ext_disc_desc *device)
{
    const bool goes_on = s_has_pieces && ble_addr_cmp(&s_in_pieces, &device->addr) == 0;
    s_has_pieces = device->data_status == BLE_GAP_EXT_ADV_DATA_STATUS_INCOMPLETE;
    s_in_pieces = device->addr;
    if (goes_on) {
        return;
    }
    struct heard heard = {.ms = radio_now_ms(),
                          .kind = HEARD_BLE,
                          .rssi = device->rssi,
                          .address_length = 6,
                          .address_is_random = device->addr.type & 1};
    for (size_t i = 0; i < 6; i++) {
        heard.address[i] = device->addr.val[5 - i];
    }
    heard_read_advertisement(&heard, device->data, device->length_data);
    s_hears(&heard);
}

static int on_event(struct ble_gap_event *event, void *unused)
{
    (void)unused;
    if (event->type == BLE_GAP_EVENT_EXT_DISC) {
        /* 0xFF is a device that does not say who it is. */
        if (event->ext_disc.addr.type != 0xFF) {
            tell(&event->ext_disc);
        }
    }
    return 0;
}

static void on_ready(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_is_ready = true;
    listen();
    xSemaphoreGive(s_lock);
}

static void on_reset(int unused)
{
    (void)unused;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_is_ready = false;
    xSemaphoreGive(s_lock);
}

static void run(void *unused)
{
    (void)unused;
    nimble_port_run();
    nimble_port_freertos_deinit();
}

void radio_ble_start(radio_hears hears)
{
    s_hears = hears;
    s_lock = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_lock == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    ESP_ERROR_CHECK(nimble_port_init());
    ble_hs_cfg.sync_cb = on_ready;
    ble_hs_cfg.reset_cb = on_reset;
    nimble_port_freertos_init(run);
}

void radio_ble_pause(void)
{
    if (s_lock != NULL) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_is_paused = true;
        ble_gap_disc_cancel();
        xSemaphoreGive(s_lock);
    }
}

void radio_ble_go_on(void)
{
    if (s_lock != NULL) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_is_paused = false;
        listen();
        xSemaphoreGive(s_lock);
    }
}
