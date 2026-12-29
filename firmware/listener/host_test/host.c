/*
 * The listener's parts without a chip, driven from the standard input by
 * bridge/tests/test_listener_firmware.py. One step a line, bytes as hexadecimal digits:
 *
 *   wifi <ms> <rssi> <channel> <address> <name or -> <auth>
 *   ble <ms> <rssi> <address> <advertisement or ->
 *   frame <ms> <rssi> <channel> <frame>
 *   gps <ms> <bytes>        what the GPS receiver says
 *   type <bytes>            what is typed at the serial port
 *   hello                   the first line
 *   opened | batch | answer <bytes>   the live link
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "console.h"
#include "gps.h"
#include "heard.h"
#include "line.h"
#include "live.h"
#include "seen.h"
#include "waiting.h"

#define STEP_SIZE 40000

static struct seen s_seen;
static struct waiting s_waiting;
static struct gps s_gps;

/* In a place of exactly its size, so that a read behind its end is noticed. */
static uint8_t *bytes_of(const char *digits, size_t *length)
{
    *length = strcmp(digits, "-") == 0 ? 0 : strlen(digits) / 2;
    uint8_t *const bytes = malloc(*length ? *length : 1);
    for (size_t i = 0; i < *length; i++) {
        unsigned byte;
        sscanf(digits + 2 * i, "%2x", &byte);
        bytes[i] = (uint8_t)byte;
    }
    return bytes;
}

static void tell(const struct heard *heard)
{
    char line[LINE_MAX_SIZE];
    const struct whereabouts where = gps_where(&s_gps, heard->ms);
    const uint32_t times = seen_again(&s_seen, heard, &where);
    if (times == 0) {
        puts("nothing");
        return;
    }
    const size_t length = line_heard(heard, times, &where, line);
    waiting_put(&s_waiting, line, length);
    printf("%.*s\n", (int)length, line);
}

static bool is_free_pin(int pin)
{
    return pin == 4 || pin == 5;
}

static void type(struct console *console, struct console_input *input, const char *digits)
{
    static const char *const WANTS[] = {"nothing",   "version", "status", "lines on",
                                        "lines off", "save",    "forget", "restart"};
    char out[CONSOLE_OUT_SIZE];
    size_t length;
    uint8_t *const bytes = bytes_of(digits, &length);
    for (size_t i = 0; i < length; i++) {
        const enum console_wants wants = console_take(console, input, (char)bytes[i], out);
        if (wants != CONSOLE_NOTHING) {
            printf("%s\n", WANTS[wants]);
        }
        fputs(out, stdout);
    }
    free(bytes);
}

int main(int count, char *arguments[])
{
    static const char *const NEXT[] = {"send", "later", "reconnect", "refused"};
    static char step[STEP_SIZE], message[LIVE_MESSAGE_SIZE];
    static struct settings settings;
    static struct console_input input;
    const size_t room = count > 1 ? strtoul(arguments[1], NULL, 10) : 65536;
    struct console console = {
        .settings = &settings, .is_free_pin = is_free_pin, .has_802154 = count <= 2};
    struct live live;

    waiting_start(&s_waiting, malloc(room), room);
    live_start(&live, message, "0123456789abcdef01234567");
    console_defaults(&settings, console.has_802154);
    setvbuf(stdout, NULL, _IOLBF, 0);

    while (fgets(step, sizeof step, stdin) != NULL) {
        char word[8] = "", address[32], auth[24];
        static char digits[STEP_SIZE];
        struct heard heard = {0};
        int rssi = 0;
        unsigned channel = 0;
        size_t length;
        uint8_t *bytes = NULL;

        sscanf(step, "%7s", word);
        if (sscanf(step, "wifi %" SCNd64 " %d %u %31s %s %23s", &heard.ms, &rssi, &channel, address,
                   digits, auth) == 6) {
            heard.kind = HEARD_WIFI;
            heard.auth = auth;
            bytes = bytes_of(digits, &length);
            heard.name_length = (uint8_t)length;
            memcpy(heard.name, bytes, length);
        } else if (sscanf(step, "ble %" SCNd64 " %d %31s %s", &heard.ms, &rssi, address, digits) ==
                   4) {
            heard.kind = HEARD_BLE;
            heard.address_is_random = true;
            bytes = bytes_of(digits, &length);
            heard_read_advertisement(&heard, bytes, length);
        } else if (sscanf(step, "frame %" SCNd64 " %d %u %s", &heard.ms, &rssi, &channel, digits) ==
                   4) {
            heard.kind = HEARD_802154;
            heard.rssi = (int8_t)rssi;
            heard.channel = (uint8_t)channel;
            bytes = bytes_of(digits, &length);
            if (heard_read_frame(&heard, bytes, length)) {
                tell(&heard);
            } else {
                puts("nobody");
            }
            free(bytes);
            continue;
        } else if (sscanf(step, "gps %" SCNd64 " %s", &heard.ms, digits) == 2) {
            bytes = bytes_of(digits, &length);
            for (size_t i = 0; i < length; i++) {
                gps_take(&s_gps, (char)bytes[i], heard.ms);
            }
            free(bytes);
            continue;
        } else if (sscanf(step, "type %s", digits) == 1) {
            type(&console, &input, digits);
            puts(".");
            continue;
        } else if (sscanf(step, "answer %s", digits) == 1) {
            bytes = bytes_of(digits, &length);
            const enum live_next next = live_answer(&live, (const char *)bytes, length);
            printf("%s number=%" PRIu64 " after=%" PRIu32 " confirmed=%" PRIu32 " lost=%" PRIu32
                   "\n",
                   NEXT[next], live.number, live.after, live.confirmed, live.lost + s_waiting.lost);
            free(bytes);
            continue;
        } else if (strcmp(word, "batch") == 0) {
            const size_t size = live_batch(&live, &s_waiting);
            printf("%.*s\n", (int)size, message);
            continue;
        } else if (strcmp(word, "opened") == 0) {
            live_opened(&live);
            continue;
        } else if (strcmp(word, "hello") == 0) {
            char line[LINE_MAX_SIZE];
            const struct whereabouts where = gps_where(&s_gps, 0);
            line_hello("1.2.3", "esp32c6", 1500, &where, live.session, line);
            puts(line);
            continue;
        } else {
            fprintf(stderr, "what is \"%s\"?\n", word);
            return 2;
        }
        free(bytes);
        heard.rssi = (int8_t)rssi;
        heard.channel = (uint8_t)channel;
        bytes = bytes_of(address, &length);
        heard.address_length = (uint8_t)length;
        memcpy(heard.address, bytes, length);
        free(bytes);
        tell(&heard);
    }
    return 0;
}
