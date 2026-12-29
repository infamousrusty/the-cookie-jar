/*
 * The two serial ports to a computer, and the GPS receiver's.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct port {
    int (*read)(void *data, uint32_t length);
    /* False when nobody takes it. */
    bool (*write)(const char *data, size_t length);
};

#define PORTS 2
extern const struct port PORT[PORTS];

void ports_start(void);
bool ports_is_free_pin(int pin);
/* False when the chip will not have it. */
bool ports_start_gps(int pin, uint32_t baud);
int ports_read_gps(void *data, uint32_t length);
