/*
 * 802.15.4 (Zigbee, Thread, Matter over Thread), on the chips that have this radio. The
 * driver's own acknowledgements are turned off, and check_image.py refuses an image with
 * its function for sending.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <string.h>

#include "esp_attr.h"
#include "esp_coexist.h"
#include "esp_err.h"
#include "esp_ieee802154.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"

#include "radios.h"

#define FIRST_CHANNEL 11
#define LAST_CHANNEL 26
#define CHANNELS_A_ROUND 4
#define CHANNEL_MS 400
#define WAITING_FRAMES 32
/* The longest header up to the end of its sender. What a frame carries is not taken. */
#define HEADER_SIZE 23
#define CHECKSUM_SIZE 2

struct header {
    int8_t rssi;
    uint8_t length;
    uint8_t bytes[HEADER_SIZE];
};

static radio_hears s_hears;
static QueueHandle_t s_headers;

/* Called by the driver, in an interrupt. frame[0] is the length with the checksum. */
void IRAM_ATTR esp_ieee802154_receive_done(uint8_t *frame, esp_ieee802154_frame_info_t *info)
{
    struct header header = {.rssi = info->rssi};
    BaseType_t woken = pdFALSE;
    if (frame[0] > CHECKSUM_SIZE) {
        const size_t length = frame[0] - CHECKSUM_SIZE;
        header.length = length < HEADER_SIZE ? length : HEADER_SIZE;
        for (size_t i = 0; i < header.length; i++) {
            header.bytes[i] = frame[1 + i];
        }
        xQueueSendFromISR(s_headers, &header, &woken);
    }
    esp_ieee802154_receive_handle_done(frame);
    portYIELD_FROM_ISR(woken);
}

void radio_802154_start(radio_hears hears)
{
    s_hears = hears;
    s_headers = xQueueCreate(WAITING_FRAMES, sizeof(struct header));
    ESP_ERROR_CHECK(s_headers == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    ESP_ERROR_CHECK(esp_coex_wifi_i154_enable());
    ESP_ERROR_CHECK(esp_ieee802154_enable());
    /* This is also what turns the automatic acknowledgements off. The driver starts
     * promiscuous but acknowledging, so it has to be said although it is the default. */
    ESP_ERROR_CHECK(esp_ieee802154_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_ieee802154_set_rx_when_idle(true));
    ESP_ERROR_CHECK(esp_ieee802154_sleep());
}

static void listen_on(uint8_t channel)
{
    struct header header;
    if (esp_ieee802154_set_channel(channel) != ESP_OK || esp_ieee802154_receive() != ESP_OK) {
        return;
    }
    const TickType_t start = xTaskGetTickCount(), whole = pdMS_TO_TICKS(CHANNEL_MS);
    for (;;) {
        const TickType_t gone = xTaskGetTickCount() - start;
        if (gone >= whole || xQueueReceive(s_headers, &header, whole - gone) != pdTRUE) {
            break;
        }
        struct heard heard = {
            .ms = radio_now_ms(), .kind = HEARD_802154, .rssi = header.rssi, .channel = channel};
        if (heard_read_frame(&heard, header.bytes, header.length)) {
            s_hears(&heard);
        }
    }
    esp_ieee802154_sleep();
    /* What still waits was heard on this channel, not on the next. */
    xQueueReset(s_headers);
}

void radio_802154_round(void)
{
    static uint8_t channel = FIRST_CHANNEL;
    for (int i = 0; i < CHANNELS_A_ROUND; i++) {
        listen_on(channel);
        channel = channel == LAST_CHANNEL ? FIRST_CHANNEL : channel + 1;
    }
}
