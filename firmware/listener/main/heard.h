/*
 * What one radio heard once, before anything is made of it.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define HEARD_NAME_MAX 64
#define HEARD_DATA_MAX 64
#define HEARD_UUIDS_MAX 112
/* A signal that the radio did not measure. */
#define HEARD_NO_SIGNAL 127

enum heard_kind { HEARD_WIFI, HEARD_BLE, HEARD_802154 };

struct heard {
    int64_t ms; /* since the start of the program */
    enum heard_kind kind;
    int8_t rssi;
    uint8_t channel;        /* 0: not known */
    uint8_t address_length; /* 6; of 802.15.4 it is 8, or 2 for a short one in its network */
    uint8_t address[8];     /* the first byte is the one that is written first */
    uint8_t name_length;
    uint8_t name[HEARD_NAME_MAX];

    const char *auth; /* Wi-Fi: how a network is protected */

    bool address_is_random; /* Bluetooth, from here */
    int32_t company;        /* -1: none was said */
    char uuids[HEARD_UUIDS_MAX];
    uint8_t data_length;
    uint8_t data[HEARD_DATA_MAX]; /* what the maker of the device put in, without its number */

    bool has_network; /* 802.15.4, from here */
    uint16_t network;
    const char *frame; /* its type */
    bool encrypted;
};

/* Fills in the name, the services and the maker's data from what a Bluetooth device sends. */
void heard_read_advertisement(struct heard *heard, const uint8_t *data, size_t length);

/*
 * Who sent an 802.15.4 frame, from its header and without its checksum. False when it does
 * not say. What the frame carries is not looked at.
 */
bool heard_read_frame(struct heard *heard, const uint8_t *frame, size_t length);
