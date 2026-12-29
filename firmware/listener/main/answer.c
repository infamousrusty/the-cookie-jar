/* SPDX-License-Identifier: Apache-2.0 */
#include "answer.h"

#include <string.h>

struct piece {
    const char *at;
    size_t length;
};

static const char *skip_space(const char *at, const char *end)
{
    while (at < end && (*at == ' ' || *at == '\t' || *at == '\r' || *at == '\n')) {
        at++;
    }
    return at;
}

/* `at` is behind the first quotation mark. Behind the last one, or NULL. */
static const char *skip_string(const char *at, const char *end)
{
    for (; at < end && *at != '"'; at++) {
        if (*at == '\\') {
            at++;
        }
    }
    return at < end ? at + 1 : NULL;
}

static const char *skip_value(const char *at, const char *end)
{
    int depth = 0;
    while (at < end) {
        if (*at == '"') {
            if ((at = skip_string(at + 1, end)) == NULL) {
                return NULL;
            }
            continue;
        }
        if (*at == '{' || *at == '[') {
            depth++;
        } else if (*at == ',' && depth == 0) {
            return at;
        } else if ((*at == '}' || *at == ']') && depth-- == 0) {
            return at;
        }
        at++;
    }
    return NULL;
}

/* The value of `name`, as it is written. */
static bool find(const char *text, size_t length, const char *name, struct piece *value)
{
    const char *const end = text + length;
    const char *at = skip_space(text, end);
    if (at == end || *at++ != '{') {
        return false;
    }
    for (;;) {
        at = skip_space(at, end);
        if (at == end || *at != '"') {
            return false;
        }
        const char *const key = ++at;
        if ((at = skip_string(at, end)) == NULL) {
            return false;
        }
        const size_t key_length = (size_t)(at - key) - 1;
        at = skip_space(at, end);
        if (at == end || *at++ != ':') {
            return false;
        }
        value->at = skip_space(at, end);
        if ((at = skip_value(value->at, end)) == NULL) {
            return false;
        }
        value->length = (size_t)(at - value->at);
        if (key_length == strlen(name) && memcmp(key, name, key_length) == 0) {
            return true;
        }
        if (*at++ != ',') {
            return false;
        }
    }
}

bool answer_is(const char *text, size_t length, const char *name, const char *word)
{
    struct piece value;
    const size_t size = strlen(word);
    return find(text, length, name, &value) && value.length >= size + 2 && value.at[0] == '"' &&
           memcmp(value.at + 1, word, size) == 0 && value.at[size + 1] == '"';
}

bool answer_number(const char *text, size_t length, const char *name, uint64_t *number)
{
    struct piece value;
    size_t digits = 0;
    if (!find(text, length, name, &value)) {
        return false;
    }
    *number = 0;
    /* 15 digits are less than the 2^53 up to which every JSON reader is exact. */
    while (digits < value.length && digits < 16 && value.at[digits] >= '0' &&
           value.at[digits] <= '9') {
        *number = *number * 10 + (uint64_t)(value.at[digits++] - '0');
    }
    return digits > 0 && digits < 16 &&
           skip_space(value.at + digits, value.at + value.length) == value.at + value.length;
}
