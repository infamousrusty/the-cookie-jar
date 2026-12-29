/* SPDX-License-Identifier: Apache-2.0 */
#include "console.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CERTIFICATE_BEGINS "-----BEGIN CERTIFICATE-----"
#define CERTIFICATE_ENDS "-----END CERTIFICATE-----"
#define SMALL_LETTERS "abcdefghijklmnopqrstuvwxyz"
#define BIG_LETTERS "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
#define DIGITS "0123456789"

static const char HELP[] =
    "version | status | show | lines on | lines off | restart | forget everything\r\n"
    "set wifi-name <name> | set wifi-password <password> | set country <GB>\r\n"
    "set receiver <https://host:port> | set token <token> | set certificate\r\n"
    "set hear <wifi,ble,802154> | set gps <pin> [<baud>] | set gps off\r\n";

void console_defaults(struct settings *settings, bool has_802154)
{
    *settings = (struct settings){.country = "01", /* everywhere: what every country allows */
                                  .hear_wifi = true,
                                  .hear_ble = true,
                                  .hear_802154 = has_802154,
                                  .gps_pin = -1,
                                  .gps_baud = 9600};
}

static void say(char out[CONSOLE_OUT_SIZE], const char *text)
{
    snprintf(out, CONSOLE_OUT_SIZE, "%s\r\n", text);
}

static bool only(const char *text, const char *allowed)
{
    return text[0] != '\0' && text[strspn(text, allowed)] == '\0';
}

/* A number without sign, up to `most`; -1 for anything else. */
static long number(const char *text, long most)
{
    if (!only(text, DIGITS) || strlen(text) > 7) {
        return -1;
    }
    const long value = strtol(text, NULL, 10);
    return value <= most ? value : -1;
}

static bool is_printable(const char *text)
{
    for (; *text != '\0'; text++) {
        if ((unsigned char)*text < ' ' || *text == 0x7F) {
            return false;
        }
    }
    return true;
}

/* -- what can be set. Each says whether the value is a possible one. -------- */

static bool set_wifi_name(struct console *console, char *value)
{
    const bool fits = value[0] != '\0' && strlen(value) < sizeof console->settings->wifi_name;
    if (fits) {
        strcpy(console->settings->wifi_name, value);
    }
    return fits;
}

static bool set_wifi_password(struct console *console, char *value)
{
    /* Empty is right for an open network. */
    const size_t length = strlen(value);
    const bool fits = length == 0 || (length >= 8 && length <= 63);
    if (fits) {
        strcpy(console->settings->wifi_password, value);
    }
    return fits;
}

static bool set_receiver(struct console *console, char *value)
{
    static const char SCHEME[] = "https://";
    if (strncmp(value, SCHEME, strlen(SCHEME)) != 0) {
        return false;
    }
    char *const host = value + strlen(SCHEME);
    char *const port = strrchr(host, ':');
    if (port == NULL) {
        return false;
    }
    *port = '\0';
    const long at = number(port + 1, UINT16_MAX);
    if (at < 1 || !only(host, SMALL_LETTERS BIG_LETTERS DIGITS "-.") ||
        strlen(host) >= sizeof console->settings->host) {
        return false;
    }
    strcpy(console->settings->host, host);
    console->settings->port = (uint16_t)at;
    return true;
}

static bool set_token(struct console *console, char *value)
{
    const bool fits = only(value, SMALL_LETTERS BIG_LETTERS DIGITS "._~+/=-") &&
                      strlen(value) >= 32 && strlen(value) < sizeof console->settings->token;
    if (fits) {
        strcpy(console->settings->token, value);
    }
    return fits;
}

static bool set_country(struct console *console, char *value)
{
    const bool fits = strlen(value) == 2 && (only(value, BIG_LETTERS) || strcmp(value, "01") == 0);
    if (fits) {
        strcpy(console->settings->country, value);
    }
    return fits;
}

static bool set_hear(struct console *console, char *value)
{
    bool wifi = false, ble = false, ieee802154 = false;
    char *rest = NULL;
    for (char *word = strtok_r(value, ",", &rest); word != NULL;
         word = strtok_r(NULL, ",", &rest)) {
        if (strcmp(word, "wifi") == 0) {
            wifi = true;
        } else if (strcmp(word, "ble") == 0) {
            ble = true;
        } else if (strcmp(word, "802154") == 0 && console->has_802154) {
            ieee802154 = true;
        } else {
            return false;
        }
    }
    if (!wifi && !ble && !ieee802154) {
        return false;
    }
    console->settings->hear_wifi = wifi;
    console->settings->hear_ble = ble;
    console->settings->hear_802154 = ieee802154;
    return true;
}

static bool set_gps(struct console *console, char *value)
{
    if (strcmp(value, "off") == 0) {
        console->settings->gps_pin = -1;
        return true;
    }
    long baud = 9600;
    char *const space = strchr(value, ' ');
    if (space != NULL) {
        *space = '\0';
        baud = number(space + 1, 921600);
    }
    const long pin = number(value, INT8_MAX);
    if (pin < 0 || baud < 1200 || !console->is_free_pin((int)pin)) {
        return false;
    }
    console->settings->gps_pin = (int8_t)pin;
    console->settings->gps_baud = (uint32_t)baud;
    return true;
}

static const struct {
    const char *name;
    bool (*set)(struct console *console, char *value);
} SETTINGS[] = {
    {"wifi-name", set_wifi_name},
    {"wifi-password", set_wifi_password},
    {"receiver", set_receiver},
    {"token", set_token},
    {"country", set_country},
    {"hear", set_hear},
    {"gps", set_gps},
};

/* -- commands --------------------------------------------------------------- */

static void show(const struct settings *settings, char out[CONSOLE_OUT_SIZE])
{
    char gps[24] = "off";
    if (settings->gps_pin >= 0) {
        snprintf(gps, sizeof gps, "%d %lu", settings->gps_pin, (unsigned long)settings->gps_baud);
    }
    /* The password and the token are never said again. */
    snprintf(out, CONSOLE_OUT_SIZE,
             "wifi-name %s\r\nwifi-password %s\r\nreceiver %s%s%s%.0u\r\ntoken %s\r\n"
             "certificate %s\r\ncountry %s\r\nhear%s%s%s\r\ngps %s\r\n",
             settings->wifi_name[0] ? settings->wifi_name : "(none)",
             settings->wifi_password[0] ? "(set)" : "(none)",
             settings->port ? "https://" : "(none)", settings->host, settings->port ? ":" : "",
             settings->port, settings->token[0] ? "(set)" : "(none)",
             settings->certificate[0] ? "(set)" : "(none, a public one is expected)",
             settings->country, settings->hear_wifi ? " wifi" : "",
             settings->hear_ble ? " ble" : "", settings->hear_802154 ? " 802154" : "", gps);
}

static enum console_wants carry_out_set(struct console *console, struct console_input *input,
                                        char *rest, char out[CONSOLE_OUT_SIZE])
{
    if (strcmp(rest, "certificate") == 0) {
        input->is_certificate = true;
        input->certificate_length = 0;
        say(out, "paste the certificate now, or \"none\"");
        return CONSOLE_NOTHING;
    }
    char *const space = strchr(rest, ' ');
    if (space != NULL) {
        *space = '\0';
    }
    char *const value = space ? space + 1 : rest + strlen(rest);
    for (size_t i = 0; i < sizeof SETTINGS / sizeof SETTINGS[0]; i++) {
        if (strcmp(rest, SETTINGS[i].name) == 0) {
            if (is_printable(value) && SETTINGS[i].set(console, value)) {
                return CONSOLE_SAVE;
            }
            say(out, "error: that cannot be its value");
            return CONSOLE_NOTHING;
        }
    }
    say(out, "error: there is no such setting");
    return CONSOLE_NOTHING;
}

static enum console_wants carry_out(struct console *console, struct console_input *input,
                                    char *line, char out[CONSOLE_OUT_SIZE])
{
    static const struct {
        const char *line;
        enum console_wants wants;
    } COMMANDS[] = {
        {"version", CONSOLE_VERSION},   {"status", CONSOLE_STATUS},
        {"lines on", CONSOLE_LINES_ON}, {"lines off", CONSOLE_LINES_OFF},
        {"restart", CONSOLE_RESTART},   {"forget everything", CONSOLE_FORGET},
    };
    for (size_t i = 0; i < sizeof COMMANDS / sizeof COMMANDS[0]; i++) {
        if (strcmp(line, COMMANDS[i].line) == 0) {
            return COMMANDS[i].wants;
        }
    }
    if (strcmp(line, "show") == 0) {
        show(console->settings, out);
    } else if (strcmp(line, "help") == 0) {
        snprintf(out, CONSOLE_OUT_SIZE, "%s", HELP);
    } else if (strncmp(line, "set ", 4) == 0) {
        return carry_out_set(console, input, line + 4, out);
    } else {
        /* Not repeated back: it may be noise, or a password in the wrong place. */
        say(out, "error: unknown command, try help");
    }
    return CONSOLE_NOTHING;
}

static enum console_wants take_certificate(struct console *console, struct console_input *input,
                                           const char *line, char out[CONSOLE_OUT_SIZE])
{
    if (input->certificate_length == 0 && strcmp(line, "none") == 0) {
        input->is_certificate = false;
        console->settings->certificate[0] = '\0';
        return CONSOLE_SAVE;
    }
    const size_t length = strlen(line);
    const bool is_first = input->certificate_length == 0;
    const bool is_last = strcmp(line, CERTIFICATE_ENDS) == 0;
    if (strcmp(line, CERTIFICATE_BEGINS) != 0 ? is_first : !is_first) {
        say(out, "error: a certificate begins with " CERTIFICATE_BEGINS);
    } else if (!is_first && !is_last && !only(line, SMALL_LETTERS BIG_LETTERS DIGITS "+/=")) {
        say(out, "error: that is no certificate");
    } else if (input->certificate_length + length + 2 > sizeof input->certificate) {
        say(out, "error: the certificate is too long");
    } else {
        memcpy(input->certificate + input->certificate_length, line, length);
        input->certificate_length += length;
        input->certificate[input->certificate_length++] = '\n';
        if (!is_last) {
            return CONSOLE_NOTHING;
        }
        input->certificate[input->certificate_length] = '\0';
        input->is_certificate = false;
        strcpy(console->settings->certificate, input->certificate);
        return CONSOLE_SAVE;
    }
    input->is_certificate = false;
    return CONSOLE_NOTHING;
}

enum console_wants console_take(struct console *console, struct console_input *input, char byte,
                                char out[CONSOLE_OUT_SIZE])
{
    out[0] = '\0';
    if (byte != '\r' && byte != '\n') {
        if (input->length < sizeof input->line - 1) {
            input->line[input->length++] = byte;
        } else {
            input->is_too_long = true;
        }
        return CONSOLE_NOTHING;
    }
    input->line[input->length] = '\0';
    const bool is_whole = !input->is_too_long && strlen(input->line) == input->length;
    const bool is_empty = input->length == 0 && is_whole;
    input->length = 0;
    input->is_too_long = false;
    if (is_empty) {
        return CONSOLE_NOTHING;
    }
    enum console_wants wants = CONSOLE_NOTHING;
    if (!is_whole) {
        input->is_certificate = false;
        say(out, "error: that line is too long, or not text");
    } else if (input->is_certificate) {
        wants = take_certificate(console, input, input->line, out);
    } else {
        wants = carry_out(console, input, input->line, out);
    }
    /* A password or a token does not stay behind in it. */
    memset(input->line, 0, sizeof input->line);
    return wants;
}
