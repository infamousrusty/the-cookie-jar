/*
 * The sniffer without a chip, for bridge/tests/test_sniffer802154_firmware.py.
 *
 * Lines on standard input: "> <hex>" are bytes from the serial port, and
 * "! <rssi> <lqi> <time> <hex>" is a frame that the radio hears. What the sniffer
 * writes to the port goes to standard output, what it tells the radio to standard error.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sniffer.h"

static bool s_receiving;

static bool channel(uint8_t number)
{
    s_receiving = false;
    fprintf(stderr, "channel %u\n", number);
    return true;
}

static bool receive(void)
{
    s_receiving = true;
    fprintf(stderr, "receive\n");
    return true;
}

static bool sleep_(void)
{
    s_receiving = false;
    fprintf(stderr, "sleep\n");
    return true;
}

static size_t bytes(const char *hex, uint8_t *out, size_t room)
{
    size_t count = 0;
    unsigned byte;
    while (count < room && sscanf(hex + 2 * count, "%2x", &byte) == 1) {
        out[count++] = (uint8_t)byte;
    }
    return count;
}

int main(void)
{
    static const struct sniffer_radio RADIO = {channel, receive, sleep_};
    struct sniffer sniffer = {&RADIO, "1.2.3", "esp32c6", SNIFFER_FIRST_CHANNEL};
    struct sniffer_input input = {0};
    char line[4096], out[SNIFFER_LINE_MAX];

    while (fgets(line, sizeof line, stdin) != NULL) {
        uint8_t raw[2048];
        if (line[0] == '>') {
            const size_t count = bytes(line + 2, raw, sizeof raw);
            for (size_t i = 0; i < count; i++) {
                sniffer_take(&sniffer, &input, (char)raw[i], out);
                fputs(out, stdout);
            }
        } else if (line[0] == '!') {
            int rssi, lqi, at;
            uint64_t time_us;
            if (sscanf(line, "! %d %d %" SCNu64 " %n", &rssi, &lqi, &time_us, &at) != 3) {
                return 2;
            }
            /* As large as the frame, so that a read beyond its end is noticed. */
            const size_t count = bytes(line + at, raw, sizeof raw);
            uint8_t *frame = malloc(count ? count : 1);
            memcpy(frame, raw, count);
            struct sniffer_heard heard = {
                .rssi = (int8_t)rssi, .lqi = (uint8_t)lqi, .time_us = time_us};
            if (s_receiving && sniffer_keep(&heard, frame, count)) {
                fwrite(out, 1, sniffer_print(&heard, out), stdout);
            }
            free(frame);
        }
    }
    return 0;
}
