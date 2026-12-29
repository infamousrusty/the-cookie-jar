/*
 * What was told already. A radio hears the same device many times a minute, and one line of
 * it says as much as a hundred.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "line.h"

#define SEEN_DEVICES 640
/* The receiver keeps one line a minute of each device. Three make sure that it has one. */
#define SEEN_AGAIN_MS 20000
#define SEEN_STRONGER_DB 10
#define SEEN_MOVED_M 25.0

struct seen_device {
    uint64_t key; /* 0: a free place */
    uint32_t told_ms;
    float latitude, longitude; /* where this board was then */
    uint16_t name;             /* a sum of it; 0 is none */
    uint16_t untold;
    int8_t rssi;
    bool had_place;
};

struct seen {
    struct seen_device devices[SEEN_DEVICES];
};

/* How many times the next line of this device stands for, or 0 if there is nothing to tell. */
uint32_t seen_again(struct seen *seen, const struct heard *heard, const struct whereabouts *where);
