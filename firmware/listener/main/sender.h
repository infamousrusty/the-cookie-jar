/*
 * Hands the lines to the receiver of The Cookie Jar while this board listens.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "console.h"
#include "line.h"

enum sender_state {
    SENDER_OFF,       /* no receiver was set */
    SENDER_SEARCHING, /* no network, or nobody answers */
    SENDER_OPEN,
    SENDER_LATER,   /* the receiver asked to wait */
    SENDER_REFUSED, /* the receiver will not have this board, or this token */
    SENDER_UNSURE,  /* it is not the receiver whose certificate was set, or none at all */
};

struct sender_status {
    enum sender_state state;
    int answer; /* why there is no link: what the receiver answered, or TLS said; or 0 */
    uint32_t waiting, confirmed, lost;
};

/* `whereabouts` is asked for the first line of each link. */
void sender_start(const struct settings *settings, const char *version, const char *session,
                  struct whereabouts (*whereabouts)(void));
void sender_put(const char *line, size_t length);
struct sender_status sender_status(void);
