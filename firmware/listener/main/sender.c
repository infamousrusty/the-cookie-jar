/* SPDX-License-Identifier: Apache-2.0 */
#include "sender.h"

#include <stdio.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_transport.h"
#include "esp_transport_ssl.h"
#include "esp_transport_ws.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "live.h"
#include "memory.h"
#include "radios.h"

#define PATH "/api/biscuit_wardrive/v1/live"

#define CONNECT_MS 15000
#define WRITE_MS 10000
#define ANSWER_MS 30000
/* The receiver sends a ping every 30 seconds. */
#define SILENCE_MS 90000
#define POLL_MS 500
#define BETWEEN_BATCHES_MS 2000

#define FIRST_REST_S 5
#define LONGEST_REST_S 300
/* Somebody has to do something first. */
#define REFUSED_REST_S 900

#define MOST_ROOM (64 * 1024)
#define LEAST_ROOM (16 * 1024)
/* Left for the network, TLS and the radios. */
#define OTHERS_ROOM (80 * 1024)

/* What the receiver closes the link with: the token does not count any more, or another
 * link was opened with it. */
enum { CLOSED_TOKEN = 4401, CLOSED_REPLACED = 4409 };

struct message {
    char text[1024];
    size_t length;
};

static const struct settings *s_settings;
static const char *s_version;
static struct whereabouts (*s_whereabouts)(void);
static SemaphoreHandle_t s_lock; /* of s_waiting and s_status */
static struct waiting s_waiting;
static struct sender_status s_status;
static struct live s_live;
static char *s_message;

static void set_state(enum sender_state state, int answer)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_status.state = state;
    s_status.answer = answer;
    xSemaphoreGive(s_lock);
}

void sender_put(const char *line, size_t length)
{
    if (s_settings->port != 0) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        waiting_put(&s_waiting, line, length);
        xSemaphoreGive(s_lock);
    }
}

struct sender_status sender_status(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    struct sender_status status = s_status;
    status.waiting = s_waiting.lines;
    status.lost += s_waiting.lost;
    xSemaphoreGive(s_lock);
    return status;
}

static void count(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_status.confirmed = s_live.confirmed;
    s_status.lost = s_live.lost;
    xSemaphoreGive(s_lock);
}

static bool say(esp_transport_handle_t link, char *text, size_t length)
{
    return esp_transport_ws_send_raw(link, WS_TRANSPORT_OPCODES_TEXT | WS_TRANSPORT_OPCODES_FIN,
                                     text, (int)length, WRITE_MS) == (int)length;
}

static bool say_hello(esp_transport_handle_t link)
{
    char line[LINE_MAX_SIZE];
    const struct whereabouts where = s_whereabouts();
    const size_t length =
        line_hello(s_version, CONFIG_IDF_TARGET, radio_now_ms(), &where, s_live.session, line);
    return say(link, line, length);
}

enum came { NOTHING, MESSAGE, LOST, REFUSED };

/* Waits for a message, for POLL_MS at most, and answers a ping. */
static enum came receive(esp_transport_handle_t link, struct message *message)
{
    message->length = 0;
    const int ready = esp_transport_poll_read(link, POLL_MS);
    if (ready <= 0) {
        return ready == 0 ? NOTHING : LOST;
    }
    for (;;) {
        const int count =
            esp_transport_read(link, message->text + message->length,
                               (int)(sizeof message->text - message->length), ANSWER_MS);
        const ws_transport_opcodes_t kind = esp_transport_ws_get_read_opcode(link);
        if (count < 0 || kind == WS_TRANSPORT_OPCODES_NONE) {
            return LOST;
        }
        if (kind == WS_TRANSPORT_OPCODES_PING) {
            const int sent = esp_transport_ws_send_raw(
                link, WS_TRANSPORT_OPCODES_PONG | WS_TRANSPORT_OPCODES_FIN, message->text, count,
                WRITE_MS);
            return sent == count ? NOTHING : LOST;
        }
        if (kind == WS_TRANSPORT_OPCODES_CLOSE) {
            const uint8_t *const code = (const uint8_t *)message->text;
            const int why = count >= 2 ? code[0] << 8 | code[1] : 0;
            return why == CLOSED_TOKEN || why == CLOSED_REPLACED ? REFUSED : LOST;
        }
        if (kind != WS_TRANSPORT_OPCODES_TEXT || !esp_transport_ws_get_fin_flag(link)) {
            return LOST; /* Its answers are short, and each is one piece. */
        }
        message->length += (size_t)count;
        if (message->length == (size_t)esp_transport_ws_get_read_payload_len(link)) {
            return MESSAGE;
        }
        if (count == 0 || message->length == sizeof message->text) {
            return LOST;
        }
    }
}

/* Until the link is of no more use. How long to rest then, in seconds, or 0 for as long
 * as after any other failure. */
static uint32_t talk(esp_transport_handle_t link)
{
    static struct message message;
    int64_t heard_ms = radio_now_ms(), sent_ms = heard_ms;
    bool is_waiting = true; /* for an answer: first for the one to the hello */

    live_opened(&s_live);
    if (!say_hello(link)) {
        return 0;
    }
    for (;;) {
        const enum came came = receive(link, &message);
        const int64_t now = radio_now_ms();
        if (came == LOST) {
            return 0;
        }
        if (came == REFUSED) {
            set_state(SENDER_REFUSED, 0);
            return REFUSED_REST_S;
        }
        if (came == MESSAGE) {
            const enum live_next next = live_answer(&s_live, message.text, message.length);
            count();
            is_waiting = false;
            heard_ms = now;
            if (next == LIVE_REFUSED) {
                set_state(SENDER_REFUSED, 0);
                return REFUSED_REST_S;
            }
            if (next == LIVE_LATER) {
                set_state(SENDER_LATER, 0);
                return s_live.after;
            }
            if (next == LIVE_RECONNECT) {
                return 0;
            }
            set_state(SENDER_OPEN, 0);
        } else if (esp_transport_ws_get_read_opcode(link) == WS_TRANSPORT_OPCODES_PING) {
            heard_ms = now;
        }
        if (is_waiting ? now - sent_ms > ANSWER_MS : now - heard_ms > SILENCE_MS) {
            return 0;
        }
        if (!is_waiting && now - sent_ms >= BETWEEN_BATCHES_MS) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            const size_t length = live_batch(&s_live, &s_waiting);
            xSemaphoreGive(s_lock);
            if (length > 0) {
                if (!say(link, s_message, length)) {
                    return 0;
                }
                sent_ms = now;
                is_waiting = true;
            }
        }
    }
}

/* One link, from its opening to its end. */
static uint32_t link_once(void)
{
    static char authorization[sizeof "Bearer " + sizeof s_settings->token];
    uint32_t rest = 0;
    esp_transport_handle_t tls = esp_transport_ssl_init();
    esp_transport_handle_t link = tls ? esp_transport_ws_init(tls) : NULL;
    if (link == NULL) {
        goto done;
    }
    if (s_settings->certificate[0] != '\0') {
        /* The receiver's own certificate is the whole list of those that are trusted, so
         * it does not matter which address it was made for. */
        esp_transport_ssl_set_cert_data(tls, s_settings->certificate,
                                        (int)strlen(s_settings->certificate));
        esp_transport_ssl_skip_common_name_check(tls);
    } else {
        esp_transport_ssl_crt_bundle_attach(tls, esp_crt_bundle_attach);
    }
    snprintf(authorization, sizeof authorization, "Bearer %s", s_settings->token);
    const esp_transport_ws_config_t config = {.ws_path = PATH,
                                              .user_agent = LINE_FIRMWARE,
                                              .auth = authorization,
                                              .propagate_control_frames = true};
    if (esp_transport_ws_set_config(link, &config) != ESP_OK) {
        goto done;
    }
    const int opened = esp_transport_connect(link, s_settings->host, s_settings->port, CONNECT_MS);
    const int http = esp_transport_ws_get_upgrade_request_status(link);
    if (opened == 0) {
        rest = talk(link);
    } else if (http >= 400 && http < 500 && http != 429) {
        set_state(SENDER_REFUSED, http);
        rest = REFUSED_REST_S;
    } else {
        int verify = 0, reason = 0;
        esp_tls_error_handle_t error = esp_transport_get_error_handle(tls);
        if (error != NULL) {
            esp_tls_get_and_clear_last_error(error, &reason, &verify);
        }
        set_state(verify != 0 ? SENDER_UNSURE : SENDER_SEARCHING, http > 0 ? http : reason);
    }
done:
    if (link != NULL) {
        esp_transport_close(link);
        esp_transport_destroy(link);
    }
    if (tls != NULL) {
        esp_transport_destroy(tls);
    }
    return rest;
}

static void run(void *unused)
{
    uint32_t rest = FIRST_REST_S;
    (void)unused;
    for (;;) {
        while (!radio_wifi_wait(60000)) {
            set_state(SENDER_SEARCHING, 0);
        }
        const uint32_t confirmed = s_live.confirmed;
        const uint32_t asked = link_once();
        if (sender_status().state == SENDER_OPEN) {
            set_state(SENDER_SEARCHING, 0);
        }
        if (asked == 0) {
            rest = s_live.confirmed != confirmed ? FIRST_REST_S
                   : rest * 2 < LONGEST_REST_S   ? rest * 2
                                                 : LONGEST_REST_S;
        }
        vTaskDelay(pdMS_TO_TICKS((asked ? asked : rest) * 1000));
    }
}

void sender_start(const struct settings *settings, const char *version, const char *session,
                  struct whereabouts (*whereabouts)(void))
{
    s_settings = settings;
    s_version = version;
    s_whereabouts = whereabouts;
    s_lock = xSemaphoreCreateMutex();
    ESP_ERROR_CHECK(s_lock == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    if (settings->port == 0) {
        return;
    }
    s_message = memory_take(LIVE_MESSAGE_SIZE);
    live_start(&s_live, s_message, session);
    /* What is left when the others have theirs, and never more than half of a piece. */
    const size_t free = heap_caps_get_free_size(MALLOC_CAP_8BIT);
    const size_t half = heap_caps_get_largest_free_block(MALLOC_CAP_8BIT) / 2;
    size_t size = free > OTHERS_ROOM ? free - OTHERS_ROOM : 0;
    size = size < half ? size : half;
    size = size < MOST_ROOM ? size : MOST_ROOM;
    size = size > LEAST_ROOM ? size : LEAST_ROOM;
    char *const room = memory_take(size);
    waiting_start(&s_waiting, room, size);
    s_status.state = SENDER_SEARCHING;
    ESP_ERROR_CHECK(xTaskCreate(run, "sender", 8192, NULL, 5, NULL) == pdPASS ? ESP_OK
                                                                              : ESP_ERR_NO_MEM);
}
