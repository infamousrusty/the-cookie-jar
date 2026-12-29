/* SPDX-License-Identifier: Apache-2.0 */
#include "ports.h"

#include "driver/gpio.h"
#include "driver/uart.h"
#include "driver/usb_serial_jtag.h"
#include "esp_err.h"
#include "esp_private/esp_gpio_reserve.h"
#include "freertos/FreeRTOS.h"
#include "soc/uart_pins.h"

#define BAUD_RATE 115200
#define INPUT_BUFFER 512
#define OUTPUT_BUFFER 4096
/* What cannot be written in this time is lost: nobody is reading. */
#define WRITE_TICKS pdMS_TO_TICKS(50)

#if CONFIG_IDF_TARGET_ESP32S3
#define USB_PINS (BIT64(19) | BIT64(20))
#elif CONFIG_IDF_TARGET_ESP32C6
#define USB_PINS (BIT64(12) | BIT64(13))
#elif CONFIG_IDF_TARGET_ESP32C5
#define USB_PINS (BIT64(13) | BIT64(14))
#else
#error "The listener is for the ESP32-C5, C6 and S3."
#endif

static const uart_config_t UART = {.baud_rate = BAUD_RATE,
                                   .data_bits = UART_DATA_8_BITS,
                                   .parity = UART_PARITY_DISABLE,
                                   .stop_bits = UART_STOP_BITS_1,
                                   .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
                                   .source_clk = UART_SCLK_DEFAULT};

static int usb_read(void *data, uint32_t length)
{
    return usb_serial_jtag_read_bytes(data, length, 0);
}

static bool usb_write(const char *data, size_t length)
{
    return usb_serial_jtag_write_bytes(data, length, WRITE_TICKS) == (int)length;
}

static int uart_read(void *data, uint32_t length)
{
    return uart_read_bytes(UART_NUM_0, data, length, 0);
}

static bool uart_write(const char *data, size_t length)
{
    size_t room = 0;
    /* uart_write_bytes() would wait for as long as it takes. */
    return uart_get_tx_buffer_free_size(UART_NUM_0, &room) == ESP_OK && room >= length &&
           uart_write_bytes(UART_NUM_0, data, length) == (int)length;
}

const struct port PORT[PORTS] = {{.read = usb_read, .write = usb_write},
                                 {.read = uart_read, .write = uart_write}};

void ports_start(void)
{
    usb_serial_jtag_driver_config_t usb = {.tx_buffer_size = OUTPUT_BUFFER,
                                           .rx_buffer_size = INPUT_BUFFER};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, INPUT_BUFFER, OUTPUT_BUFFER, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_0, &UART));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0, U0TXD_GPIO_NUM, U0RXD_GPIO_NUM, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE));
}

bool ports_is_free_pin(int pin)
{
    if (pin < 0 || pin >= GPIO_NUM_MAX || !GPIO_IS_VALID_GPIO(pin)) {
        return false;
    }
    const uint64_t taken = USB_PINS | BIT64(U0RXD_GPIO_NUM) | BIT64(U0TXD_GPIO_NUM);
    /* Those of the flash and of the memory beside the chip are reserved. */
    return !(taken & BIT64(pin)) && !esp_gpio_is_reserved(BIT64(pin));
}

bool ports_start_gps(int pin, uint32_t baud)
{
    uart_config_t gps = UART;
    gps.baud_rate = (int)baud;
    return ports_is_free_pin(pin) &&
           uart_driver_install(UART_NUM_1, INPUT_BUFFER * 2, 0, 0, NULL, 0) == ESP_OK &&
           uart_param_config(UART_NUM_1, &gps) == ESP_OK &&
           uart_set_pin(UART_NUM_1, UART_PIN_NO_CHANGE, pin, UART_PIN_NO_CHANGE,
                        UART_PIN_NO_CHANGE) == ESP_OK;
}

int ports_read_gps(void *data, uint32_t length)
{
    return uart_read_bytes(UART_NUM_1, data, length, 0);
}
