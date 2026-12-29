/*
 * An 802.15.4 sniffer for the ESP32-C6, C5 and H2: the radio, the two serial ports,
 * and nothing else. What it says and understands is in sniffer.c.
 *
 * It only listens. Nothing here sends, the driver's own acknowledgements are turned
 * off, and check_image.py refuses a build that has the driver's transmit function.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <string.h>

#include "driver/uart.h"
#include "driver/usb_serial_jtag.h"
#include "esp_app_desc.h"
#include "esp_attr.h"
#include "esp_err.h"
#include "esp_ieee802154.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "soc/uart_pins.h"

#include "sniffer.h"

#define BAUD_RATE 115200
#define INPUT_BUFFER 256
#define OUTPUT_BUFFER 4096
/* What cannot be written in this time is lost: nobody is reading. */
#define WRITE_TICKS pdMS_TO_TICKS(50)
#define WAIT_TICKS pdMS_TO_TICKS(10)
#define WAITING_FRAMES 64

struct port {
    int (*read)(void *data, uint32_t length);
    void (*write)(const char *data, size_t length);
    struct sniffer_input input;
};

static QueueHandle_t s_heard;

/* -- the radio ------------------------------------------------------------- */

/* Called by the driver, in an interrupt. frame[0] is the length with the checksum. */
void IRAM_ATTR esp_ieee802154_receive_done(uint8_t *frame, esp_ieee802154_frame_info_t *info)
{
    struct sniffer_heard heard = {
        .rssi = info->rssi, .lqi = info->lqi, .time_us = info->timestamp};
    BaseType_t woken = pdFALSE;

    if (frame[0] > 2 && sniffer_keep(&heard, frame + 1, frame[0] - 2U)) {
        xQueueSendFromISR(s_heard, &heard, &woken);
    }
    esp_ieee802154_receive_handle_done(frame);
    portYIELD_FROM_ISR(woken);
}

static bool radio_sleep(void)
{
    const bool done = esp_ieee802154_sleep() == ESP_OK;
    /* What still waits was heard before, perhaps on another channel. */
    xQueueReset(s_heard);
    return done;
}

static bool radio_channel(uint8_t channel)
{
    return radio_sleep() && esp_ieee802154_set_channel(channel) == ESP_OK;
}

static bool radio_receive(void)
{
    return esp_ieee802154_receive() == ESP_OK;
}

static void radio_start(void)
{
    ESP_ERROR_CHECK(esp_ieee802154_enable());
    /* This is also what turns the automatic acknowledgements off. The driver starts
     * promiscuous but acknowledging, so it has to be said although it is the default. */
    ESP_ERROR_CHECK(esp_ieee802154_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_ieee802154_set_rx_when_idle(true));
    ESP_ERROR_CHECK(esp_ieee802154_set_channel(SNIFFER_FIRST_CHANNEL));
    ESP_ERROR_CHECK(esp_ieee802154_sleep());
}

/* -- the serial ports ------------------------------------------------------ */

static int usb_read(void *data, uint32_t length)
{
    return usb_serial_jtag_read_bytes(data, length, 0);
}

static void usb_write(const char *data, size_t length)
{
    usb_serial_jtag_write_bytes(data, length, WRITE_TICKS);
}

static int uart_read(void *data, uint32_t length)
{
    return uart_read_bytes(UART_NUM_0, data, length, 0);
}

static void uart_write(const char *data, size_t length)
{
    size_t room = 0;
    /* uart_write_bytes() would wait for as long as it takes. */
    if (uart_get_tx_buffer_free_size(UART_NUM_0, &room) == ESP_OK && room >= length) {
        uart_write_bytes(UART_NUM_0, data, length);
    }
}

static void ports_start(void)
{
    usb_serial_jtag_driver_config_t usb = {.tx_buffer_size = OUTPUT_BUFFER,
                                           .rx_buffer_size = INPUT_BUFFER};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));

    const uart_config_t uart = {.baud_rate = BAUD_RATE,
                                .data_bits = UART_DATA_8_BITS,
                                .parity = UART_PARITY_DISABLE,
                                .stop_bits = UART_STOP_BITS_1,
                                .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
                                .source_clk = UART_SCLK_DEFAULT};
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, INPUT_BUFFER, OUTPUT_BUFFER, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_0, &uart));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0, U0TXD_GPIO_NUM, U0RXD_GPIO_NUM, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE));
}

/* -- the program ----------------------------------------------------------- */

void app_main(void)
{
    static const struct sniffer_radio RADIO = {
        .channel = radio_channel, .receive = radio_receive, .sleep = radio_sleep};
    static struct port ports[] = {{.read = usb_read, .write = usb_write},
                                  {.read = uart_read, .write = uart_write}};
    static char out[SNIFFER_LINE_MAX];
    struct sniffer sniffer = {.radio = &RADIO,
                              .version = esp_app_get_description()->version,
                              .chip = CONFIG_IDF_TARGET,
                              .channel = SNIFFER_FIRST_CHANNEL};
    /* Frames go to the port that last gave a command. */
    const struct port *listener = &ports[0];

    s_heard = xQueueCreate(WAITING_FRAMES, sizeof(struct sniffer_heard));
    ESP_ERROR_CHECK(s_heard == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    ports_start();
    radio_start();

    for (;;) {
        for (size_t i = 0; i < sizeof ports / sizeof ports[0]; i++) {
            char bytes[INPUT_BUFFER / 4];
            const int count = ports[i].read(bytes, sizeof bytes);
            for (int at = 0; at < count; at++) {
                if (sniffer_take(&sniffer, &ports[i].input, bytes[at], out)) {
                    listener = &ports[i];
                }
                if (out[0] != '\0') {
                    ports[i].write(out, strlen(out));
                }
            }
        }
        struct sniffer_heard heard;
        /* At most as many as can wait, so that a busy channel cannot hold up "sleep". */
        for (int i = 0; i < WAITING_FRAMES; i++) {
            if (xQueueReceive(s_heard, &heard, i == 0 ? WAIT_TICKS : 0) != pdTRUE) {
                break;
            }
            listener->write(out, sniffer_print(&heard, out));
        }
    }
}
