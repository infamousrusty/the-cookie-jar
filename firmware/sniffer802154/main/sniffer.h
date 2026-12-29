/*
 * What the sniffer understands and what it prints, without a chip.
 *
 * It speaks as Nordic's sample 802154_sniffer does, so that one adapter in The
 * Cookie Jar serves both (docs/devices/esp32-c6-h2.md). Two differences: it cuts
 * every frame after its addresses, and it says what it is.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define SNIFFER_FIRST_CHANNEL 11
#define SNIFFER_LAST_CHANNEL 26

/* Frame control 2, sequence number 1, two networks of 2 and two addresses of 8. */
#define SNIFFER_HEADER_MAX 23
/* The longest frame, without its checksum. */
#define SNIFFER_FRAME_MAX 125

/* A line of output with its end, and an ending zero. */
#define SNIFFER_LINE_MAX 128
/* Longer than any command. */
#define SNIFFER_COMMAND_MAX 32

/* The radio. Each call says whether it was done. */
struct sniffer_radio {
    bool (*channel)(uint8_t channel);
    bool (*receive)(void);
    bool (*sleep)(void);
};

struct sniffer {
    const struct sniffer_radio *radio;
    const char *version;
    const char *chip;
    uint8_t channel;
};

/* One serial port's half-typed command. */
struct sniffer_input {
    char line[SNIFFER_COMMAND_MAX];
    size_t length;
    bool too_long;
};

struct sniffer_heard {
    uint8_t header[SNIFFER_HEADER_MAX];
    uint8_t length;
    int8_t rssi;
    uint8_t lqi;
    uint64_t time_us;
};

/*
 * How many bytes of a frame reach up to the end of its sender's address. 0 when it
 * names no sender, is cut short, or is of a kind that is not known: such a frame is
 * not printed. `length` is without the checksum.
 */
size_t sniffer_header_length(const uint8_t *frame, size_t length);

/* Keep what is printed of a frame, and nothing else of it. False: nothing is. */
bool sniffer_keep(struct sniffer_heard *heard, const uint8_t *frame, size_t length);

/* Write the line for a frame to `out` and give its length. */
size_t sniffer_print(const struct sniffer_heard *heard, char out[SNIFFER_LINE_MAX]);

/*
 * Take one byte from a serial port. At the end of a line the command is carried out
 * and its answer, which may be empty, is in `out`. True when it was a command.
 */
bool sniffer_take(struct sniffer *sniffer, struct sniffer_input *input, char byte,
                  char out[SNIFFER_LINE_MAX]);
