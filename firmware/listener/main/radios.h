/*
 * The chip's radios. Each hands over what it heard; none is told to send. The one thing
 * that this firmware sends is its own connection to the network that was set.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include "console.h"
#include "heard.h"

/* What a radio does with what it heard. Not to be called from an interrupt. */
typedef void (*radio_hears)(const struct heard *heard);

int64_t radio_now_ms(void);

void radio_wifi_start(const struct settings *settings, radio_hears hears);
/* Listens once on every channel, for a few seconds, and then joins the network that was
 * set if it is there and this board is not in it. */
void radio_wifi_round(void);
bool radio_wifi_is_joined(void);
/* Waits for it, for `ms` at most. */
bool radio_wifi_wait(uint32_t ms);

void radio_ble_start(radio_hears hears);
/* Bluetooth and 802.15.4 cannot listen at the same time. */
void radio_ble_pause(void);
void radio_ble_go_on(void);

void radio_802154_start(radio_hears hears);
/* Listens on the next few channels, for a second or two. */
void radio_802154_round(void);
