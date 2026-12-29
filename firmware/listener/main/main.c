/*
 * A listener for the ESP32-C5, C6 and S3: says which networks and devices it hears on
 * Wi-Fi, Bluetooth Low Energy and (C5 and C6) 802.15.4, as device lines, on its serial
 * ports and to the receiver of The Cookie Jar.
 *
 * It only listens. What it sends is its own connection to the network that was set, and
 * check_image.py refuses an image that could do more.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_attr.h"
#include "esp_err.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"

#include "gps.h"
#include "live.h"
#include "memory.h"
#include "ports.h"
#include "radios.h"
#include "seen.h"
#include "sender.h"
#include "store.h"

#if CONFIG_SOC_IEEE802154_SUPPORTED
#define HAS_802154 true
#else
#define HAS_802154 false
#endif

#define WAITING_HEARD 24
#define MOST_UNREAD 20
/* A round is over in half a minute, one that joins the network included. */
#define LONGEST_ROUND_MS 180000
/* After so many starts that did not last this long, only the serial ports are started, so
 * that whatever was set can be set right. */
#define BAD_STARTS 4
#define GOOD_START_MS 60000

/* As they were at the start. What is typed counts from the next one. */
static struct settings s_settings;
static QueueHandle_t s_heard;
static uint32_t s_count[3], s_missed;
static volatile uint32_t s_round_s;
static struct seen *s_seen;
static struct gps s_gps;
/* The sender's task asks for it too. */
static portMUX_TYPE s_gps_lock = portMUX_INITIALIZER_UNLOCKED;
static char s_session[LIVE_SESSION_SIZE];
/* Not cleared by a restart. After the power was off, they have anything in them. */
static RTC_NOINIT_ATTR uint32_t s_bad_starts, s_bad_starts_check;
static bool s_is_held;

int64_t radio_now_ms(void)
{
    return esp_timer_get_time() / 1000;
}

/* -- the radios ------------------------------------------------------------ */

static void hears(const struct heard *heard)
{
    if (xQueueSend(s_heard, heard, pdMS_TO_TICKS(20)) != pdTRUE) {
        s_missed++;
    }
}

static void listen(void *unused)
{
    (void)unused;
    for (;;) {
        s_round_s = (uint32_t)(radio_now_ms() / 1000);
        radio_wifi_round();
#if CONFIG_SOC_IEEE802154_SUPPORTED
        if (s_settings.hear_802154) {
            radio_ble_pause();
            radio_802154_round();
            radio_ble_go_on();
        }
#endif
        /* For Bluetooth and the network alone, and for a round that had nothing to do. */
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

/* -- starts that end badly ------------------------------------------------- */

static void set_bad_starts(uint32_t count)
{
    s_bad_starts = count;
    s_bad_starts_check = ~count;
}

static void count_start(void)
{
    const bool is_known = s_bad_starts_check == ~s_bad_starts;
    const esp_reset_reason_t why = esp_reset_reason();
    const bool was_bad = why == ESP_RST_PANIC || why == ESP_RST_INT_WDT ||
                         why == ESP_RST_TASK_WDT || why == ESP_RST_WDT;
    set_bad_starts(is_known && was_bad ? s_bad_starts + 1 : 0);
    s_is_held = s_bad_starts >= BAD_STARTS;
}

/* -- what is said ---------------------------------------------------------- */

static struct whereabouts whereabouts(void)
{
    portENTER_CRITICAL(&s_gps_lock);
    const struct gps gps = s_gps;
    portEXIT_CRITICAL(&s_gps_lock);
    return gps_where(&gps, radio_now_ms());
}

static bool say(const struct port *port, char *line, size_t length)
{
    line[length++] = '\r';
    line[length++] = '\n';
    return port->write(line, length);
}

static void say_status(const struct port *port)
{
    static const char *const STATES[] = {
        [SENDER_OFF] = "off",         [SENDER_SEARCHING] = "searching",
        [SENDER_OPEN] = "open",       [SENDER_LATER] = "later",
        [SENDER_REFUSED] = "refused", [SENDER_UNSURE] = "wrong certificate",
    };
    char line[LINE_MAX_SIZE];
    const struct sender_status sender = s_is_held ? (struct sender_status){0} : sender_status();
    const struct whereabouts where = whereabouts();
    const int length = snprintf(
        line, sizeof line - 2,
        "{\"t\":\"status\",\"ms\":%" PRId64 ",\"wifi\":\"%s\",\"receiver\":\"%s\",\"answer\":%d,"
        "\"waiting\":%" PRIu32 ",\"confirmed\":%" PRIu32 ",\"lost\":%" PRIu32
        ",\"heard_wifi\":%" PRIu32 ",\"heard_ble\":%" PRIu32 ",\"heard_802154\":%" PRIu32
        ",\"missed\":%" PRIu32 ",\"gps\":\"%s\",\"memory\":%" PRIu32 ",\"least_memory\":%" PRIu32
        ",\"started_by\":%d,\"held\":%s}",
        radio_now_ms(),
        s_settings.wifi_name[0] == '\0'        ? "off"
        : !s_is_held && radio_wifi_is_joined() ? "joined"
                                               : "searching",
        STATES[sender.state], sender.answer, sender.waiting, sender.confirmed, sender.lost,
        s_count[HEARD_WIFI], s_count[HEARD_BLE], s_count[HEARD_802154], s_missed,
        s_settings.gps_pin < 0 ? "off"
        : where.has_place      ? "place"
        : where.has_time       ? "time"
                               : "searching",
        esp_get_free_heap_size(), esp_get_minimum_free_heap_size(), (int)esp_reset_reason(),
        s_is_held ? "true" : "false");
    say(port, line, (size_t)length);
}

static void answer(const struct port *port, const char *text)
{
    port->write(text, strlen(text));
}

/* -- the program ----------------------------------------------------------- */

static void carry_out(enum console_wants wants, const struct settings *typed,
                      const struct port *port, const struct port **listener)
{
    char line[LINE_MAX_SIZE];
    switch (wants) {
    case CONSOLE_NOTHING:
        break;
    case CONSOLE_VERSION: {
        const struct whereabouts where = whereabouts();
        say(port, line,
            line_hello(esp_app_get_description()->version, CONFIG_IDF_TARGET, radio_now_ms(),
                       &where, s_session[0] ? s_session : NULL, line));
        break;
    }
    case CONSOLE_STATUS:
        say_status(port);
        break;
    case CONSOLE_LINES_ON:
        *listener = port;
        if (s_seen != NULL) {
            memset(s_seen, 0, sizeof *s_seen); /* To hear of everything that is here now. */
        }
        answer(port, "ok\r\n");
        break;
    case CONSOLE_LINES_OFF:
        *listener = NULL;
        answer(port, "ok\r\n");
        break;
    case CONSOLE_SAVE:
        answer(port, store_save(typed) ? "ok, from the next restart\r\n"
                                       : "error: it could not be saved\r\n");
        break;
    case CONSOLE_FORGET:
    case CONSOLE_RESTART:
        answer(port, wants == CONSOLE_RESTART || store_forget() ? "ok, restarting\r\n"
                                                                : "error: it is still there\r\n");
        vTaskDelay(pdMS_TO_TICKS(200));
        esp_restart();
    }
}

static void take_input(struct console *console, const struct port **listener)
{
    static struct console_input inputs[PORTS];
    char bytes[128], out[CONSOLE_OUT_SIZE];
    for (size_t i = 0; i < PORTS; i++) {
        const int count = PORT[i].read(bytes, sizeof bytes);
        for (int at = 0; at < count; at++) {
            const enum console_wants wants = console_take(console, &inputs[i], bytes[at], out);
            if (out[0] != '\0') {
                answer(&PORT[i], out);
            }
            carry_out(wants, console->settings, &PORT[i], listener);
        }
    }
}

static void take_gps(void)
{
    static struct gps gps;
    char bytes[128];
    const int count = s_settings.gps_pin < 0 ? 0 : ports_read_gps(bytes, sizeof bytes);
    if (count <= 0) {
        return;
    }
    for (int i = 0; i < count; i++) {
        gps_take(&gps, bytes[i], radio_now_ms());
    }
    portENTER_CRITICAL(&s_gps_lock);
    s_gps = gps;
    portEXIT_CRITICAL(&s_gps_lock);
}

static void take_heard(const struct port **listener)
{
    static uint32_t unread;
    struct heard heard;
    char line[LINE_MAX_SIZE + 2];
    /* At most as many as can wait, so that a busy place cannot hold up a command. */
    for (int i = 0; i < WAITING_HEARD; i++) {
        if (xQueueReceive(s_heard, &heard, i == 0 ? pdMS_TO_TICKS(10) : 0) != pdTRUE) {
            break;
        }
        s_count[heard.kind]++;
        const struct whereabouts where = whereabouts();
        const uint32_t times = seen_again(s_seen, &heard, &where);
        const size_t length = times ? line_heard(&heard, times, &where, line) : 0;
        if (length > 0) {
            sender_put(line, length);
            if (*listener != NULL && !say(*listener, line, length)) {
                if (++unread == MOST_UNREAD) {
                    *listener = NULL; /* Nobody reads, and waiting for them costs time. */
                }
            } else {
                unread = 0;
            }
        }
    }
}

static void start_listening(void)
{
    s_seen = memory_take(sizeof *s_seen);
    if (s_settings.gps_pin >= 0 && !ports_start_gps(s_settings.gps_pin, s_settings.gps_baud)) {
        s_settings.gps_pin = -1;
    }
    radio_wifi_start(&s_settings, hears);
    /* The chip's random numbers are good ones while a radio is on. */
    for (size_t i = 0; i + 1 < sizeof s_session; i += 8) {
        snprintf(s_session + i, sizeof s_session - i, "%08" PRIx32, esp_random());
    }
    if (s_settings.hear_ble) {
        radio_ble_start(hears);
    }
#if CONFIG_SOC_IEEE802154_SUPPORTED
    if (s_settings.hear_802154) {
        radio_802154_start(hears);
    }
#endif
    sender_start(&s_settings, esp_app_get_description()->version, s_session, whereabouts);
    ESP_ERROR_CHECK(xTaskCreate(listen, "listen", 4096, NULL, 4, NULL) == pdPASS ? ESP_OK
                                                                                 : ESP_ERR_NO_MEM);
}

/* Starts again when a driver never comes back. */
static void watch(void)
{
    const int64_t now = radio_now_ms();
    if (s_bad_starts > 0 && !s_is_held && now > GOOD_START_MS) {
        set_bad_starts(0);
    }
    if (!s_is_held && now - (int64_t)s_round_s * 1000 > LONGEST_ROUND_MS) {
        esp_restart();
    }
}

void app_main(void)
{
    static struct settings typed;
    struct console console = {
        .settings = &typed, .is_free_pin = ports_is_free_pin, .has_802154 = HAS_802154};
    const struct port *listener = NULL;

    ports_start();
    store_start();
    console_defaults(&typed, HAS_802154);
    store_load(&typed);
    s_settings = typed;

    s_heard = xQueueCreate(WAITING_HEARD, sizeof(struct heard));
    ESP_ERROR_CHECK(s_heard == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    count_start();
    if (!s_is_held) {
        start_listening();
    }
    for (;;) {
        take_input(&console, &listener);
        take_gps();
        take_heard(&listener);
        watch();
    }
}
