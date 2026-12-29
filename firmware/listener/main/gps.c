/* SPDX-License-Identifier: Apache-2.0 */
#include "gps.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define FIELDS 16
/* A receiver says how good its satellites stand (HDOP), not how far off it may be. Five
 * metres for each unit of it is what is commonly reckoned, and never less than that. */
#define METRES_FOR_EACH_HDOP 5.0F
#define WORST_HDOP 20.0F

static int hex_digit(char digit)
{
    return digit >= '0' && digit <= '9'   ? digit - '0'
           : digit >= 'A' && digit <= 'F' ? digit - 'A' + 10
                                          : -1;
}

/* "$...*hh": everything between the two signs, added without carry, is hh. */
static bool is_whole(const char *line, size_t length)
{
    if (length < 9 || line[0] != '$' || line[length - 3] != '*') {
        return false;
    }
    uint8_t all = 0;
    for (size_t i = 1; i < length - 3; i++) {
        all ^= (uint8_t)line[i];
    }
    const int high = hex_digit(line[length - 2]), low = hex_digit(line[length - 1]);
    return high >= 0 && low >= 0 && all == (high << 4 | low);
}

static size_t split(char *line, char *fields[FIELDS])
{
    size_t count = 0;
    for (char *at = line; at != NULL && count < FIELDS; count++) {
        fields[count] = at;
        if ((at = strchr(at, ',')) != NULL) {
            *at++ = '\0';
        }
    }
    return count;
}

static bool only(const char *text, const char *allowed)
{
    return text[0] != '\0' && text[strspn(text, allowed)] == '\0';
}

/* "5130.0000" and "N": degrees and minutes. */
static bool read_angle(const char *text, const char *side, const char *sides, double most,
                       double *angle)
{
    if (!only(text, "0123456789.") || side[0] == '\0' || side[1] != '\0' ||
        strchr(sides, side[0]) == NULL) {
        return false;
    }
    const double said = strtod(text, NULL);
    const double degrees = floor(said / 100.0);
    const double minutes = said - degrees * 100.0;
    *angle = degrees + minutes / 60.0;
    if (minutes >= 60.0 || *angle > most) {
        return false;
    }
    if (side[0] == sides[1]) {
        *angle = -*angle;
    }
    return true;
}

static int two_digits(const char *text)
{
    return (text[0] - '0') * 10 + (text[1] - '0');
}

/* Days since 1970 (H. Hinnant, "chrono-compatible low-level date algorithms"), after 2000. */
static int64_t days(int year, int month, int day)
{
    year -= month <= 2;
    const int era = year / 400;
    const int in_era = year - era * 400;
    const int in_year = (153 * (month + (month > 2 ? -3 : 9)) + 2) / 5 + day - 1;
    return (int64_t)era * 146097 + in_era * 365 + in_era / 4 - in_era / 100 + in_year - 719468;
}

static void read_place(struct gps *gps, char *const fields[], int64_t now_ms)
{
    double latitude, longitude;
    const float hdop = only(fields[8], "0123456789.") ? strtof(fields[8], NULL) : 0;

    gps->where.has_place = false;
    if (!only(fields[6], "123456789") || hdop <= 0 || hdop > WORST_HDOP ||
        !read_angle(fields[2], fields[3], "NS", 90.0, &latitude) ||
        !read_angle(fields[4], fields[5], "EW", 180.0, &longitude)) {
        return;
    }
    gps->where.has_place = true;
    gps->where.latitude = latitude;
    gps->where.longitude = longitude;
    gps->where.accuracy = METRES_FOR_EACH_HDOP * (hdop < 1 ? 1 : hdop);
    gps->place_ms = now_ms;
}

static void read_time(struct gps *gps, char *const fields[], int64_t now_ms)
{
    const char *const time = fields[1], *const date = fields[9];
    if (strcmp(fields[2], "A") != 0 || strlen(time) < 6 || !only(time, "0123456789.") ||
        strspn(time, "0123456789") < 6 || strlen(date) != 6 || !only(date, "0123456789")) {
        return;
    }
    const int day = two_digits(date), month = two_digits(date + 2), year = two_digits(date + 4);
    const int hour = two_digits(time), minute = two_digits(time + 2), second = two_digits(time + 4);
    /* Some say 6 January 1980 before they have heard the right one. */
    if (day < 1 || day > 31 || month < 1 || month > 12 || year < 26 || year >= 80 || hour > 23 ||
        minute > 59 || second > 60) {
        return;
    }
    const int64_t seconds =
        days(2000 + year, month, day) * 86400 + hour * 3600 + minute * 60 + second;
    gps->where.started = seconds * 1000 - now_ms;
    gps->where.has_time = true;
}

static void read_line(struct gps *gps, int64_t now_ms)
{
    char *fields[FIELDS];
    if (!is_whole(gps->line, gps->length)) {
        return;
    }
    gps->line[gps->length - 3] = '\0';
    const size_t count = split(gps->line, fields);
    /* "$GPGGA": two letters say which satellites, three which line it is. */
    if (strlen(fields[0]) != 6) {
        return;
    }
    if (strcmp(fields[0] + 3, "GGA") == 0 && count > 8) {
        read_place(gps, fields, now_ms);
    } else if (strcmp(fields[0] + 3, "RMC") == 0 && count > 9) {
        read_time(gps, fields, now_ms);
    }
}

void gps_take(struct gps *gps, char byte, int64_t now_ms)
{
    if (byte != '\r' && byte != '\n') {
        if (gps->length < sizeof gps->line - 1) {
            gps->line[gps->length++] = byte;
        } else {
            gps->is_too_long = true;
        }
        return;
    }
    gps->line[gps->length] = '\0';
    if (!gps->is_too_long && strlen(gps->line) == gps->length) {
        read_line(gps, now_ms);
    }
    gps->length = 0;
    gps->is_too_long = false;
}

struct whereabouts gps_where(const struct gps *gps, int64_t now_ms)
{
    struct whereabouts where = gps->where;
    where.has_place = where.has_place && now_ms - gps->place_ms <= GPS_PLACE_MS;
    return where;
}
