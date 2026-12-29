/*
 * Place and time from the lines of a GPS receiver (NMEA 0183: GGA and RMC).
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "line.h"

/* A place is not used for longer than this after it was said. */
#define GPS_PLACE_MS 5000

struct gps {
    char line[96];
    size_t length;
    bool is_too_long;
    int64_t place_ms;
    struct whereabouts where;
};

void gps_take(struct gps *gps, char byte, int64_t now_ms);
/* What is known now. */
struct whereabouts gps_where(const struct gps *gps, int64_t now_ms);
