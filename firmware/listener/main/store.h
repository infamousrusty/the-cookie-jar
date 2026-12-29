/*
 * The settings on the chip. They are not encrypted there: whoever has the board has the
 * password of the network and the token.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "console.h"

void store_start(void);
/* What was not saved stays as it is in `settings`. */
void store_load(struct settings *settings);
bool store_save(const struct settings *settings);
bool store_forget(void);
