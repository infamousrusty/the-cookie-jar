/*
 * A large piece of memory, from beside the chip if the board has any there. It is taken
 * once and kept, so there is nothing to give back.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "esp_err.h"
#include "esp_heap_caps.h"

static inline void *memory_take(size_t size)
{
    void *const memory = heap_caps_calloc_prefer(1, size, 2, MALLOC_CAP_SPIRAM, MALLOC_CAP_8BIT);
    ESP_ERROR_CHECK(memory == NULL ? ESP_ERR_NO_MEM : ESP_OK);
    return memory;
}
