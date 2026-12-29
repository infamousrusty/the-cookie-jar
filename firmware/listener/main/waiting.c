/* SPDX-License-Identifier: Apache-2.0 */
#include "waiting.h"

/* Each line has its length before it, in two bytes. */
enum { LENGTH_BYTES = 2 };

static uint8_t byte_at(const struct waiting *waiting, size_t at)
{
    return (uint8_t)waiting->room[(waiting->first + at) % waiting->size];
}

static size_t oldest(const struct waiting *waiting)
{
    return byte_at(waiting, 0) | (size_t)byte_at(waiting, 1) << 8;
}

static void drop_oldest(struct waiting *waiting)
{
    const size_t gone = LENGTH_BYTES + oldest(waiting);
    waiting->first = (waiting->first + gone) % waiting->size;
    waiting->used -= gone;
    waiting->lines--;
}

static void append(struct waiting *waiting, uint8_t byte)
{
    waiting->room[(waiting->first + waiting->used++) % waiting->size] = (char)byte;
}

void waiting_start(struct waiting *waiting, char *room, size_t size)
{
    *waiting = (struct waiting){.room = room, .size = size};
}

void waiting_put(struct waiting *waiting, const char *line, size_t length)
{
    if (length == 0 || length > UINT16_MAX || LENGTH_BYTES + length > waiting->size) {
        waiting->lost++;
        return;
    }
    while (waiting->size - waiting->used < LENGTH_BYTES + length) {
        drop_oldest(waiting);
        waiting->lost++;
    }
    append(waiting, (uint8_t)length);
    append(waiting, (uint8_t)(length >> 8));
    for (size_t i = 0; i < length; i++) {
        append(waiting, (uint8_t)line[i]);
    }
    waiting->lines++;
}

size_t waiting_take(struct waiting *waiting, char *out, size_t room)
{
    if (waiting->lines == 0) {
        return 0;
    }
    const size_t length = oldest(waiting);
    if (length > room) {
        return 0;
    }
    for (size_t i = 0; i < length; i++) {
        out[i] = (char)byte_at(waiting, LENGTH_BYTES + i);
    }
    drop_oldest(waiting);
    return length;
}
