/* SPDX-License-Identifier: Apache-2.0 */
#include "heard.h"

#include <stdio.h>
#include <string.h>

/* -- Bluetooth ------------------------------------------------------------- */

/* Assigned Numbers, 2.3: what a part of an advertisement is. */
enum {
    SERVICES_16_SOME = 0x02,
    SERVICES_16 = 0x03,
    SERVICES_32_SOME = 0x04,
    SERVICES_32 = 0x05,
    SERVICES_128_SOME = 0x06,
    SERVICES_128 = 0x07,
    NAME_SHORT = 0x08,
    NAME = 0x09,
    SERVICE_DATA_16 = 0x16,
    SERVICE_DATA_32 = 0x20,
    SERVICE_DATA_128 = 0x21,
    MAKERS_DATA = 0xFF,
};

/* As many as a line may have. */
enum { MOST_SERVICES = 16 };

static bool has_room_for_service(const char *uuids, const char *text, size_t length)
{
    size_t count = 0;
    for (const char *at = uuids; *at != '\0'; at += *at == ',') {
        const size_t size = strcspn(at, ",");
        if (size == length && memcmp(at, text, length) == 0) {
            return false; /* It is there. */
        }
        count++;
        at += size;
    }
    return count < MOST_SERVICES && strlen(uuids) + 1 + length < HEARD_UUIDS_MAX;
}

/* Adds a service that is not there yet. One that finds no room is left out whole. */
static void add_service(struct heard *heard, const uint8_t *reversed, size_t size)
{
    char text[37] = "";
    size_t length = 0;
    for (size_t i = 0; i < size; i++) {
        const bool dash = size == 16 && (i == 4 || i == 6 || i == 8 || i == 10);
        length += (size_t)snprintf(text + length, sizeof text - length, "%s%02X", dash ? "-" : "",
                                   reversed[size - 1 - i]);
    }
    const size_t used = strlen(heard->uuids);
    if (has_room_for_service(heard->uuids, text, length)) {
        snprintf(heard->uuids + used, sizeof heard->uuids - used, "%s%s", used ? "," : "", text);
    }
}

static void add_services(struct heard *heard, const uint8_t *data, size_t length, size_t size)
{
    for (size_t at = 0; at + size <= length; at += size) {
        add_service(heard, data + at, size);
    }
}

static void read_part(struct heard *heard, uint8_t type, const uint8_t *data, size_t length)
{
    switch (type) {
    case NAME_SHORT:
        if (heard->name_length > 0) {
            break;
        }
        /* fall through */
    case NAME:
        heard->name_length = (uint8_t)(length < HEARD_NAME_MAX ? length : HEARD_NAME_MAX);
        memcpy(heard->name, data, heard->name_length);
        break;
    case SERVICES_16_SOME:
    case SERVICES_16:
        add_services(heard, data, length, 2);
        break;
    case SERVICES_32_SOME:
    case SERVICES_32:
        add_services(heard, data, length, 4);
        break;
    case SERVICES_128_SOME:
    case SERVICES_128:
        add_services(heard, data, length, 16);
        break;
    case SERVICE_DATA_16:
        add_services(heard, data, length < 2 ? length : 2, 2);
        break;
    case SERVICE_DATA_32:
        add_services(heard, data, length < 4 ? length : 4, 4);
        break;
    case SERVICE_DATA_128:
        add_services(heard, data, length < 16 ? length : 16, 16);
        break;
    case MAKERS_DATA:
        if (length >= 2 && heard->company < 0) {
            length -= 2;
            heard->company = data[0] | data[1] << 8;
            heard->data_length = (uint8_t)(length < HEARD_DATA_MAX ? length : HEARD_DATA_MAX);
            memcpy(heard->data, data + 2, heard->data_length);
        }
        break;
    default:
        break;
    }
}

void heard_read_advertisement(struct heard *heard, const uint8_t *data, size_t length)
{
    heard->company = -1;
    heard->uuids[0] = '\0';
    heard->name_length = heard->data_length = 0;
    /* Each part: how long it is with its type, its type, and what it says. */
    for (size_t at = 0; at + 1 < length;) {
        const size_t size = data[at];
        if (size == 0 || at + 1 + size > length) {
            break;
        }
        read_part(heard, data[at + 1], data + at + 2, size - 1);
        at += 1 + size;
    }
}

/* -- 802.15.4 -------------------------------------------------------------- */

/* IEEE Std 802.15.4-2020, 7.2: the frame control field. */
static const char *const TYPES[] = {"beacon", "data", "ack", "command"};
enum { TYPE_COMMAND = 3 };
enum { ADDRESS_NONE = 0, ADDRESS_RESERVED = 1, ADDRESS_SHORT = 2, ADDRESS_EXTENDED = 3 };
enum { VERSION_2015 = 2 };
enum { EVERY_NETWORK = 0xFFFF };

static size_t address_size(unsigned mode)
{
    return mode == ADDRESS_EXTENDED ? 8 : mode == ADDRESS_SHORT ? 2 : 0;
}

bool heard_read_frame(struct heard *heard, const uint8_t *frame, size_t length)
{
    if (length < 2) {
        return false;
    }
    const unsigned control = frame[0] | (unsigned)frame[1] << 8;
    const unsigned version = control >> 12 & 0x3;
    const unsigned to = control >> 10 & 0x3;
    const unsigned by = control >> 14 & 0x3;
    const bool compressed = control & 0x40;
    const bool no_sequence = version == VERSION_2015 && control & 0x100;

    if ((control & 0x7) > TYPE_COMMAND || version > VERSION_2015 || to == ADDRESS_RESERVED ||
        by == ADDRESS_RESERVED || by == ADDRESS_NONE) {
        return false;
    }
    /* The network of the receiver, and that of the sender unless it is said to be the same.
     * Table 7-2: since 2015 there is one between two extended addresses, or none. */
    const bool one_or_none =
        version == VERSION_2015 && to == ADDRESS_EXTENDED && by == ADDRESS_EXTENDED;
    const size_t network_to = one_or_none ? (compressed ? 0 : 2) : to != ADDRESS_NONE ? 2 : 0;
    const size_t network_by = one_or_none || compressed ? 0 : 2;

    const size_t first = no_sequence ? 2 : 3;
    const size_t second = first + network_to + address_size(to);
    const size_t address = second + network_by;
    const size_t size = address_size(by);
    if (address + size > length) {
        return false;
    }
    heard->has_network = network_to + network_by > 0;
    if (heard->has_network) {
        const uint8_t *network = frame + (network_by ? second : first);
        heard->network = (uint16_t)(network[0] | network[1] << 8);
        heard->has_network = heard->network != EVERY_NETWORK;
    }
    bool is_nobody = true;
    for (size_t i = 0; i < size; i++) {
        heard->address[i] = frame[address + size - 1 - i];
        is_nobody = is_nobody && heard->address[i] == heard->address[0];
    }
    is_nobody = is_nobody && (heard->address[0] == 0x00 || heard->address[0] == 0xFF);
    if (by == ADDRESS_SHORT) {
        /* 0xFFFF is everybody, 0xFFFE one that has no short address yet. */
        is_nobody = heard->address[0] == 0xFF && heard->address[1] >= 0xFE;
        if (!heard->has_network) {
            return false;
        }
    }
    heard->address_length = (uint8_t)size;
    heard->encrypted = control & 0x8;
    heard->frame = TYPES[control & 0x7];
    return !is_nobody;
}
