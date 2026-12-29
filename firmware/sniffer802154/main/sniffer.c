/* SPDX-License-Identifier: Apache-2.0 */
#include "sniffer.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

/* The checksum's place in a line. The chip has checked it and does not hand it over. */
#define NO_CHECKSUM "0000"

/* IEEE Std 802.15.4-2020, 7.2: the frame control field. */
enum { TYPE_COMMAND = 3 };
enum { ADDRESS_NONE = 0, ADDRESS_RESERVED = 1, ADDRESS_SHORT = 2, ADDRESS_EXTENDED = 3 };
enum { VERSION_2015 = 2 };

static size_t address_length(unsigned mode)
{
    return mode == ADDRESS_EXTENDED ? 8 : mode == ADDRESS_SHORT ? 2 : 0;
}

size_t sniffer_header_length(const uint8_t *frame, size_t length)
{
    if (length < 2 || length > SNIFFER_FRAME_MAX) {
        return 0;
    }
    const unsigned control = frame[0] | (unsigned)frame[1] << 8;
    const unsigned type = control & 0x7;
    const unsigned version = control >> 12 & 0x3;
    const unsigned to = control >> 10 & 0x3;
    const unsigned by = control >> 14 & 0x3;
    const bool compressed = control & 0x40;
    const bool no_sequence = version == VERSION_2015 && control & 0x100;

    if (type > TYPE_COMMAND || version > VERSION_2015 || to == ADDRESS_RESERVED ||
        by == ADDRESS_RESERVED || by == ADDRESS_NONE) {
        return 0;
    }
    /* The receiver's network, and the sender's unless it is said to be the same. */
    size_t networks = (to != ADDRESS_NONE) + !compressed;
    if (version == VERSION_2015 && to == ADDRESS_EXTENDED && by == ADDRESS_EXTENDED) {
        /* Table 7-2: between two extended addresses there is one, or none. */
        networks = !compressed;
    }
    const size_t header =
        2 + !no_sequence + 2 * networks + address_length(to) + address_length(by);
    return header <= length ? header : 0;
}

bool sniffer_keep(struct sniffer_heard *heard, const uint8_t *frame, size_t length)
{
    const size_t header = sniffer_header_length(frame, length);
    if (header == 0 || header > sizeof heard->header) {
        return false;
    }
    memcpy(heard->header, frame, header);
    heard->length = (uint8_t)header;
    return true;
}

size_t sniffer_print(const struct sniffer_heard *heard, char out[SNIFFER_LINE_MAX])
{
    char hex[2 * SNIFFER_HEADER_MAX + 1] = "";
    for (size_t i = 0; i < heard->length && i < sizeof heard->header; i++) {
        snprintf(hex + 2 * i, 3, "%02x", heard->header[i]);
    }
    const int length =
        snprintf(out, SNIFFER_LINE_MAX,
                 "received: %s" NO_CHECKSUM " power: %d lqi: %u time: %" PRIu64 "\r\n", hex,
                 heard->rssi, heard->lqi, heard->time_us);
    return length > 0 && length < SNIFFER_LINE_MAX ? (size_t)length : 0;
}

/* 11 to 26, in exactly two digits; 0 for anything else. */
static uint8_t channel_number(const char *text)
{
    if (strlen(text) != 2 || text[0] < '1' || text[0] > '2' || text[1] < '0' || text[1] > '9') {
        return 0;
    }
    const uint8_t channel = (uint8_t)(10 * (text[0] - '0') + (text[1] - '0'));
    return channel >= SNIFFER_FIRST_CHANNEL && channel <= SNIFFER_LAST_CHANNEL ? channel : 0;
}

static bool carry_out(struct sniffer *sniffer, const char *line, char out[SNIFFER_LINE_MAX])
{
    static const char SET[] = "channel ";
    bool done = true;

    if (strcmp(line, "receive") == 0) {
        done = sniffer->radio->receive();
    } else if (strcmp(line, "sleep") == 0) {
        done = sniffer->radio->sleep();
    } else if (strcmp(line, "channel") == 0) {
        snprintf(out, SNIFFER_LINE_MAX, "%u\r\n", sniffer->channel);
    } else if (strncmp(line, SET, strlen(SET)) == 0) {
        const uint8_t channel = channel_number(line + strlen(SET));
        done = channel != 0 && sniffer->radio->channel(channel);
        if (done) {
            sniffer->channel = channel;
        }
    } else if (strcmp(line, "version") == 0) {
        snprintf(out, SNIFFER_LINE_MAX, "cookiejar-sniffer802154 %s (%s)\r\n", sniffer->version,
                 sniffer->chip);
    } else if (strcmp(line, "shell echo off") != 0) { /* It never echoes. */
        return false;
    }
    if (!done) {
        snprintf(out, SNIFFER_LINE_MAX, "failed\r\n");
    }
    return true;
}

bool sniffer_take(struct sniffer *sniffer, struct sniffer_input *input, char byte,
                  char out[SNIFFER_LINE_MAX])
{
    out[0] = '\0';
    if (byte != '\r' && byte != '\n') {
        if (input->length < sizeof input->line - 1) {
            input->line[input->length++] = byte;
        } else {
            input->too_long = true;
        }
        return false;
    }
    input->line[input->length] = '\0';
    const bool whole = !input->too_long && strlen(input->line) == input->length;
    const bool empty = input->length == 0;
    input->length = 0;
    input->too_long = false;
    if (empty) {
        return false;
    }
    if (whole && carry_out(sniffer, input->line, out)) {
        return true;
    }
    /* Not repeated back: it may be noise, or somebody else's. */
    snprintf(out, SNIFFER_LINE_MAX, "unknown command\r\n");
    return false;
}
