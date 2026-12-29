/*
 * Device lines v1: docs/ingest/device-lines.md.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "heard.h"

/* The longest is a Bluetooth device with everything. The format allows 1,024. */
#define LINE_MAX_SIZE 768

#define LINE_FIRMWARE "cookiejar-listener"

/* Where this device is, and what time it is, as far as it knows. */
struct whereabouts {
    bool has_place;
    double latitude, longitude;
    float accuracy; /* metres */
    bool has_time;
    int64_t started; /* when its milliseconds began, in milliseconds since 1970 */
};

/* Each writes one line without its end, and returns its length, or 0 if it has no room.
 * The first line says how far this device has counted, for a reader that has a clock. */
size_t line_hello(const char *version, const char *board, int64_t now_ms,
                  const struct whereabouts *where, const char *session, char out[LINE_MAX_SIZE]);
size_t line_heard(const struct heard *heard, uint32_t times, const struct whereabouts *where,
                  char out[LINE_MAX_SIZE]);
