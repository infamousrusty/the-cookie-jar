/* SPDX-License-Identifier: Apache-2.0 */
#include "live.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "answer.h"

/* The number stands behind the lines, so that it can be changed without them. */
#define BATCH_BEGINS "{\"t\":\"lines\",\"lines\":["
#define BATCH_ENDS "],\"n\":%" PRIu64 "}"
#define ROOM_FOR_THE_END 32

#define LONGEST_WAIT_S 3600

void live_start(struct live *live, char message[LIVE_MESSAGE_SIZE], const char *session)
{
    *live = (struct live){.message = message};
    snprintf(live->session, sizeof live->session, "%s", session);
}

void live_opened(struct live *live)
{
    live->is_welcome = false;
}

static void gather(struct live *live, struct waiting *waiting)
{
    const size_t begin = strlen(BATCH_BEGINS);
    size_t used = begin;
    memcpy(live->message, BATCH_BEGINS, begin);
    live->message_lines = 0;
    while (live->message_lines < LIVE_BATCH_LINES) {
        const size_t comma = live->message_lines > 0;
        const size_t taken = waiting_take(waiting, live->message + used + comma,
                                          LIVE_MESSAGE_SIZE - ROOM_FOR_THE_END - used - 1);
        if (taken == 0) {
            break;
        }
        if (comma) {
            live->message[used] = ',';
        }
        used += comma + taken;
        live->message_lines++;
    }
    live->length = live->message_lines ? used : 0;
}

size_t live_batch(struct live *live, struct waiting *waiting)
{
    if (live->length == 0) {
        gather(live, waiting);
    }
    if (live->length == 0) {
        return 0;
    }
    const int end = snprintf(live->message + live->length, LIVE_MESSAGE_SIZE - live->length,
                             BATCH_ENDS, live->number);
    return live->length + (size_t)end;
}

static void confirmed(struct live *live)
{
    live->confirmed += live->message_lines;
    live->number++;
    live->length = live->message_lines = 0;
}

static enum live_next welcomed(struct live *live, const char *text, size_t length)
{
    uint64_t next;
    live->is_welcome = true;
    if (answer_number(text, length, "next", &next)) {
        if (live->length > 0 && next == live->number + 1) {
            confirmed(live); /* It was stored, and only the answer was lost. */
        }
        live->number = next;
    }
    return LIVE_SEND;
}

static enum live_next refused(struct live *live, const char *text, size_t length)
{
    uint64_t number;
    if (answer_number(text, length, "after", &number)) {
        live->after = number < 1 ? 1 : number > LONGEST_WAIT_S ? LONGEST_WAIT_S : (uint32_t)number;
        return LIVE_LATER;
    }
    if (!live->is_welcome) {
        return LIVE_REFUSED;
    }
    if (answer_is(text, length, "code", "not_the_next_batch") &&
        answer_number(text, length, "next", &number) && number != live->number) {
        live->number = number;
        return LIVE_SEND;
    }
    /* It would refuse the same again. The rest can still be taken. */
    live->lost += live->message_lines;
    live->length = live->message_lines = 0;
    return LIVE_RECONNECT;
}

enum live_next live_answer(struct live *live, const char *text, size_t length)
{
    uint64_t number;
    if (answer_is(text, length, "t", "refused")) {
        return refused(live, text, length);
    }
    if (!live->is_welcome) {
        return answer_is(text, length, "t", "welcome") ? welcomed(live, text, length)
                                                       : LIVE_RECONNECT;
    }
    if (live->length > 0 && answer_is(text, length, "t", "stored") &&
        answer_number(text, length, "n", &number) && number == live->number) {
        confirmed(live);
        return LIVE_SEND;
    }
    return LIVE_RECONNECT;
}
