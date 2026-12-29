/*
 * The live link's side of a device: docs/ingest/live-data.md. What is said, and what an
 * answer means. Who carries it is in link.c.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "waiting.h"

#define LIVE_SESSION_SIZE 25
#define LIVE_MESSAGE_SIZE 12288
#define LIVE_BATCH_LINES 100

enum live_next {
    LIVE_SEND,      /* the link is free for a batch */
    LIVE_LATER,     /* the same batch again, after `after` seconds */
    LIVE_RECONNECT, /* this link is of no more use */
    LIVE_REFUSED,   /* the receiver will not have this device */
};

struct live {
    char session[LIVE_SESSION_SIZE];
    uint64_t number; /* of the batch that is, or will be, in `message` */
    char *message;   /* LIVE_MESSAGE_SIZE */
    size_t length;   /* of the batch without its end; 0: none */
    uint32_t message_lines;
    bool is_welcome;
    uint32_t after;
    uint32_t confirmed, lost; /* lines, since the start */
};

void live_start(struct live *live, char message[LIVE_MESSAGE_SIZE], const char *session);
/* A new link: the next answer is the one to the first line. */
void live_opened(struct live *live);
/* The batch to send: the one that was not confirmed, or a new one. Its length, or 0. */
size_t live_batch(struct live *live, struct waiting *waiting);
enum live_next live_answer(struct live *live, const char *text, size_t length);
