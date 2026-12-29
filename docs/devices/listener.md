# The project's own listener for the ESP32-C5, C6 and S3

!!! info "Status: written, not yet released, never run on a real board"
    The firmware is in
    [`firmware/listener`](https://github.com/infamousrusty/the-cookie-jar/tree/main/firmware/listener)
    and builds with ESP-IDF v5.5.7. Its program for the S3 has handed lines to the real
    receiver in an emulator, which has no radios.

One firmware for three chips that listens on every radio at once and never sends anything
but its own connection to your network. It needs no other firmware, no commands and no
cable once it is set up.

| Chip | Wi-Fi | Bluetooth | 802.15.4 |
| --- | --- | --- | --- |
| ESP32-C5 | 2.4 and 5 GHz | Low Energy | Yes |
| ESP32-C6 | 2.4 GHz | Low Energy | Yes |
| ESP32-S3 | 2.4 GHz | Low Energy | No |

## Two ways to the app

- **Over Wi-Fi, by itself.** It opens the [live link](../ingest/live-data.md) to the receiver.
  A charger is enough. Without the network it keeps what it hears in memory and hands it
  over when it is back.
- **On a USB cable**, or on a [gateway](../gateway/README.md) machine. The app recognises
  it like any other board and offers networks, Bluetooth and Zigbee, all at the same time
  and without turns.

Both can be used at once.

## Set it up

1. **Write the firmware** to the board. This replaces what is on it. Do not use a board that
   is your Zigbee or Thread adapter: that network would stop.

    ```bash
    esptool --chip esp32c6 write-flash 0x0 cookiejar-listener-1.0.0-esp32c6.bin
    ```

2. **Add a node** in the app under **Upload nodes**. Its token is shown once. Copy the
   receiver's certificate from the same page.
3. **Open the board's serial port** with any terminal program, at 115200 baud, and type:

    ```text
    set country GB
    set wifi-name My network
    set wifi-password the password
    set receiver https://192.0.2.10:8443
    set token the token from step 2
    set certificate
    -----BEGIN CERTIFICATE-----
    …
    -----END CERTIFICATE-----
    restart
    ```

4. **Ask it how it is**: `status`. `"receiver":"open"` means that lines arrive.

For a board that stays on a cable to the app's machine, step 1 is enough.

## Commands

| Command | |
| --- | --- |
| `version` | The first line of the format: firmware, version, chip |
| `status` | Network, link, what was heard, confirmed and lost, free memory |
| `lines on`, `lines off` | Print what is heard at this port. `on` begins with everything that is there now |
| `show` | The settings. Password and token are never shown |
| `set …` | A setting, from the next `restart` on |
| `set certificate`, then `none` | Expect a certificate of a public authority, for the name in `receiver` |
| `set hear wifi,ble,802154` | Which radios listen |
| `set gps <pin> [<baud>]`, `set gps off` | The pin that a GPS receiver's TX is wired to. 9600 baud unless said otherwise |
| `forget everything` | Erase all settings |

### What `receiver` in the status means

| | |
| --- | --- |
| `off` | No receiver was set |
| `searching` | No network yet, or nobody answers there |
| `open` | Lines arrive |
| `later` | The receiver asked it to wait, for example during a backup |
| `refused` | The token is not known, was withdrawn, or is used by another board. It tries again after 15 minutes |
| `wrong certificate` | The machine that answers is not the one whose certificate was set. It got no token |

`"held":true` appears after four crashes in a row: the board then starts without its radios, so
that the settings can be put right. `restart` tries again.

## What it reports

- **Networks**: address, name, channel, protection and signal.
- **Bluetooth devices**: address and its type, name, maker, services and the maker's data,
  also of those that use the long-range signal.
- **802.15.4 devices**: address, network, channel, whether the frame was encrypted. Only
  the header is read. What a frame carries stays on the chip.
- With a GPS receiver, the time, and where the board was. The accuracy is five metres for each
  unit of the receiver's HDOP, which is a rule of thumb and not a measurement.

Of the same device it prints one line in 20 seconds, with how often it was heard, or sooner when
the signal is 10 dB stronger, the board has moved 25 metres, or the device says another name.

It does not report people's phones and other devices that look for a network.

## What it takes to hear everything

The chip has one radio for 2.4 GHz, so its radios share the time:

- Wi-Fi goes from channel to channel, 120 ms on each. A round takes about 2 seconds, on the
  C5 about 7 because of its 5 GHz channels.
- Bluetooth listens beside that, and pauses for 802.15.4, because Espressif's chips cannot
  search on both at once.
- 802.15.4 gets four of its 16 channels after each round, 0.4 seconds on each.

A device that speaks seldom can take minutes to be heard. The
[802.15.4 sniffer](esp32-c6-h2.md) stays on that radio alone and hears more of it.

## Security

- **The token and the Wi-Fi password are on the chip, not encrypted.** Whoever has the
  board can read them. Withdraw the token under **Upload nodes** when a board is lost, and
  put boards on a network of their own if you can.
- **It trusts one machine.** The certificate that was set is the whole list, so no other
  machine gets the token, whatever its name.
- **It does not call for your network.** It waits until it hears it, so a board that is
  carried around does not give its name away. A hidden network is therefore never joined.
- **At least WPA2** when a password is set. An open network with the same name is left alone.
- **The serial port has no password.** Whoever can reach it can change the settings and
  not read the secrets. Over Bluetooth proxies and gateways, the app passes on only
  `version` and `lines on` or `off`, and never a setting.
- **Not signed.** The chip runs any firmware that is written to it. Check the file's
  `sha256` before writing.

## What is missing

- A test on a real board: how much memory is left on a C5 without memory beside the chip, and
  how well the three radios share the time.
- An update over the network. A new version is written over USB. The second file of a build,
  `…-update.bin`, holds the program alone and keeps the settings:
  `esptool --chip esp32c6 write-flash 0x10000 cookiejar-listener-1.0.0-esp32c6-update.bin`.
  The whole file clears them.
- A radio for 433 and 868 MHz.
