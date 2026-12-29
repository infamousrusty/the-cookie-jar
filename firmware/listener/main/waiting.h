/*
 * The lines that wait for the receiver, in memory only: a board that is taken away or loses
 * its power has nothing of what it heard. When there is no more room, the oldest go.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct waiting {
    char *room;
    size_t size, first, used;
    uint32_t lines;
    uint32_t lost; /* since the start */
};

void waiting_start(struct waiting *waiting, char *room, size_t size);
void waiting_put(struct waiting *waiting, const char *line, size_t length);
/* Takes the oldest line out. Its length, or 0 if there is none or it does not fit. */
size_t waiting_take(struct waiting *waiting, char *out, size_t room);
