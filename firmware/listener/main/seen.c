/* SPDX-License-Identifier: Apache-2.0 */
#include "seen.h"

#include <math.h>

#define METRES_IN_A_DEGREE 111320.0
#define RADIANS_IN_A_DEGREE 0.017453292519943295

/* FNV-1a. Nobody gains anything from two devices with the same sum but a line less. */
static uint64_t sum(uint64_t start, const uint8_t *bytes, size_t length)
{
    for (size_t i = 0; i < length; i++) {
        start = (start ^ bytes[i]) * 0x100000001B3ULL;
    }
    return start;
}

static uint64_t key_of(const struct heard *heard)
{
    const uint8_t kind[] = {(uint8_t)heard->kind, heard->address_length,
                            (uint8_t)(heard->address_length == 2 ? heard->network >> 8 : 0),
                            (uint8_t)(heard->address_length == 2 ? heard->network : 0)};
    const uint64_t key =
        sum(sum(0xCBF29CE484222325ULL, kind, sizeof kind), heard->address, heard->address_length);
    return key ? key : 1;
}

static uint16_t name_of(const struct heard *heard)
{
    if (heard->name_length == 0) {
        return 0;
    }
    const uint64_t name = sum(0xCBF29CE484222325ULL, heard->name, heard->name_length);
    const uint16_t folded = (uint16_t)(name ^ name >> 16 ^ name >> 32 ^ name >> 48);
    return folded ? folded : 1;
}

static bool has_moved(const struct seen_device *device, const struct whereabouts *where)
{
    if (!where->has_place || !device->had_place) {
        return where->has_place;
    }
    const double north = (where->latitude - (double)device->latitude) * METRES_IN_A_DEGREE;
    const double east = (where->longitude - (double)device->longitude) * METRES_IN_A_DEGREE *
                        cos(where->latitude * RADIANS_IN_A_DEGREE);
    return hypot(north, east) >= SEEN_MOVED_M;
}

uint32_t seen_again(struct seen *seen, const struct heard *heard, const struct whereabouts *where)
{
    const uint64_t key = key_of(heard);
    const uint32_t now = (uint32_t)heard->ms; /* Begins again after 49 days, and so do ages. */
    const uint16_t name = name_of(heard);
    const bool has_signal = heard->rssi != HEARD_NO_SIGNAL;
    struct seen_device *device = NULL, *place = &seen->devices[0];

    for (size_t i = 0; i < SEEN_DEVICES && device == NULL; i++) {
        struct seen_device *one = &seen->devices[i];
        if (one->key == key) {
            device = one;
        } else if (place->key != 0 &&
                   (one->key == 0 || now - one->told_ms > now - place->told_ms)) {
            place = one; /* a free one, or the one that was silent for the longest time */
        }
    }
    uint32_t times = 1;
    if (device != NULL) {
        const bool stronger = has_signal && heard->rssi - device->rssi >= SEEN_STRONGER_DB;
        /* Some devices say their name only now and then. */
        const bool renamed = name != 0 && name != device->name;
        if (now - device->told_ms < SEEN_AGAIN_MS && !stronger && !renamed &&
            !has_moved(device, where)) {
            device->untold += device->untold < UINT16_MAX;
            return 0;
        }
        times += device->untold;
    } else {
        device = place;
        *device = (struct seen_device){.key = key};
    }
    device->told_ms = now;
    device->untold = 0;
    device->rssi = has_signal ? heard->rssi : INT8_MIN;
    device->name = name ? name : device->name;
    device->had_place = where->has_place;
    device->latitude = (float)where->latitude;
    device->longitude = (float)where->longitude;
    return times;
}
