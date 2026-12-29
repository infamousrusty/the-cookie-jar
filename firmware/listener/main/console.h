/*
 * What is typed at the serial port: a closed list of commands, and the settings.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define CONSOLE_LINE_SIZE 560
#define CONSOLE_OUT_SIZE 640

struct settings {
    char wifi_name[33];
    char wifi_password[64];
    char host[128];
    uint16_t port; /* 0: no receiver */
    char token[513];
    char certificate[2049]; /* empty: the receiver has one of a public authority */
    char country[3];
    bool hear_wifi, hear_ble, hear_802154;
    int8_t gps_pin; /* -1: no GPS */
    uint32_t gps_baud;
};

enum console_wants {
    CONSOLE_NOTHING,
    CONSOLE_VERSION,
    CONSOLE_STATUS,
    CONSOLE_LINES_ON,
    CONSOLE_LINES_OFF,
    CONSOLE_SAVE, /* the settings, which have changed */
    CONSOLE_FORGET,
    CONSOLE_RESTART,
};

struct console {
    struct settings *settings;
    /* Whether a GPS receiver can be on this pin. */
    bool (*is_free_pin)(int pin);
    bool has_802154;
};

struct console_input { /* of one port */
    char line[CONSOLE_LINE_SIZE];
    size_t length;
    bool is_too_long;
    bool is_certificate;
    size_t certificate_length;
    char certificate[sizeof((struct settings *)0)->certificate];
};

void console_defaults(struct settings *settings, bool has_802154);
/* `out` is what to answer, or empty. What cannot be done here is asked for. */
enum console_wants console_take(struct console *console, struct console_input *input, char byte,
                                char out[CONSOLE_OUT_SIZE]);
