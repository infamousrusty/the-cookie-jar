idf_component_register(
    SRCS "main.c" "sniffer.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES esp_app_format esp_driver_uart esp_driver_usb_serial_jtag ieee802154)
target_compile_options(${COMPONENT_LIB} PRIVATE -Wall -Wextra -Werror)
