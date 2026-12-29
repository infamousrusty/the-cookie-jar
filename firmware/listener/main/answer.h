/*
 * Reads a word or a whole number out of a JSON object, as the receiver's short answers are.
 * Only the names of the object itself count, not those of something inside it.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

bool answer_is(const char *text, size_t length, const char *name, const char *word);
bool answer_number(const char *text, size_t length, const char *name, uint64_t *number);
