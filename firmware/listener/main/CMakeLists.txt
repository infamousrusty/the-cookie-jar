set(sources "main.c" "ports.c" "store.c" "radio_wifi.c" "radio_ble.c" "sender.c"
            "answer.c" "console.c" "gps.c" "heard.c" "line.c" "live.c" "seen.c" "waiting.c")
if(CONFIG_SOC_IEEE802154_SUPPORTED)
    list(APPEND sources "radio_802154.c")
endif()
idf_component_register(
    SRCS ${sources}
    INCLUDE_DIRS "."
    PRIV_REQUIRES bt esp_app_format esp_coex esp_driver_gpio esp_driver_uart
                  esp_driver_usb_serial_jtag esp_event esp_hw_support esp_netif esp_timer
                  esp_wifi ieee802154 mbedtls nvs_flash tcp_transport)
target_compile_options(${COMPONENT_LIB} PRIVATE -Wall -Wextra -Werror)
