/* SPDX-License-Identifier: Apache-2.0 */
#include "line.h"

#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>

struct writer {
    char *out;
    size_t used;
    bool is_full;
};

__attribute__((format(printf, 2, 3))) static void put(struct writer *to, const char *format, ...)
{
    if (to->is_full) {
        return;
    }
    va_list values;
    va_start(values, format);
    const int length = vsnprintf(to->out + to->used, LINE_MAX_SIZE - to->used, format, values);
    va_end(values);
    if (length < 0 || (size_t)length >= LINE_MAX_SIZE - to->used) {
        to->is_full = true;
    } else {
        to->used += (size_t)length;
    }
}

static size_t end(struct writer *to)
{
    put(to, "}");
    if (to->is_full) {
        to->out[0] = '\0';
        return 0;
    }
    return to->used;
}

static void put_bytes(struct writer *to, const uint8_t *bytes, size_t length, const char *between)
{
    for (size_t i = 0; i < length; i++) {
        put(to, "%s%02X", i ? between : "", bytes[i]);
    }
}

/* Names are written as the digits of their bytes, so none can end a line or add a field. */
static void put_digits(struct writer *to, const char *field, const uint8_t *bytes, size_t length)
{
    if (length > 0) {
        put(to, ",\"%s\":\"", field);
        put_bytes(to, bytes, length, "");
        put(to, "\"");
    }
}

static void put_address(struct writer *to, const struct heard *heard)
{
    if (heard->address_length == 2) {
        put(to, ",\"id\":\"%04X/", heard->network);
        put_bytes(to, heard->address, 2, "");
    } else {
        put(to, ",\"mac\":\"");
        put_bytes(to, heard->address, heard->address_length, ":");
    }
    put(to, "\"");
}

size_t line_hello(const char *version, const char *board, int64_t now_ms,
                  const struct whereabouts *where, const char *session, char out[LINE_MAX_SIZE])
{
    struct writer to = {.out = out};
    put(&to,
        "{\"schema\":\"cookiejar.lines\",\"v\":1,\"t\":\"hello\",\"fw\":\"" LINE_FIRMWARE
        "\",\"ver\":\"%s\",\"board\":\"%s\",\"ms\":%" PRId64,
        version, board, now_ms);
    if (session != NULL) {
        put(&to, ",\"session\":\"%s\"", session);
    }
    if (where->has_time) {
        put(&to, ",\"ts\":%" PRId64, where->started);
    }
    return end(&to);
}

size_t line_heard(const struct heard *heard, uint32_t times, const struct whereabouts *where,
                  char out[LINE_MAX_SIZE])
{
    static const char *const KINDS[] = {
        [HEARD_WIFI] = "wifi", [HEARD_BLE] = "ble", [HEARD_802154] = "zigbee"};
    struct writer to = {.out = out};

    put(&to, "{\"t\":\"%s\"", KINDS[heard->kind]);
    if (where->has_time) {
        put(&to, ",\"ts\":%" PRId64, where->started + heard->ms);
    } else {
        put(&to, ",\"ms\":%" PRId64, heard->ms);
    }
    put_address(&to, heard);
    if (heard->rssi != HEARD_NO_SIGNAL) {
        put(&to, ",\"rssi\":%d", heard->rssi);
    }
    if (heard->channel != 0) {
        put(&to, ",\"ch\":%u", heard->channel);
    }
    if (times > 1) {
        put(&to, ",\"n\":%" PRIu32, times);
    }
    switch (heard->kind) {
    case HEARD_WIFI:
        put_digits(&to, "ssid_hex", heard->name, heard->name_length);
        if (heard->auth != NULL) {
            put(&to, ",\"auth\":\"%s\"", heard->auth);
        }
        break;
    case HEARD_BLE:
        put_digits(&to, "name_hex", heard->name, heard->name_length);
        put(&to, ",\"addr_type\":\"%s\"", heard->address_is_random ? "random" : "public");
        if (heard->company >= 0) {
            put(&to, ",\"company\":%" PRId32, heard->company);
        }
        if (heard->uuids[0] != '\0') {
            put(&to, ",\"uuids\":\"%s\"", heard->uuids);
        }
        put_digits(&to, "data_hex", heard->data, heard->data_length);
        break;
    case HEARD_802154:
        if (heard->has_network) {
            put(&to, ",\"net\":\"%04X\"", heard->network);
        }
        put(&to, ",\"encrypted\":%s,\"frame\":\"%s\"", heard->encrypted ? "true" : "false",
            heard->frame);
        break;
    }
    if (where->has_place) {
        put(&to, ",\"lat\":%.6f,\"lon\":%.6f,\"acc\":%.1f", where->latitude, where->longitude,
            (double)where->accuracy);
    }
    return end(&to);
}
