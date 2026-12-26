# Bluetooth gateway firmware

!!! info "Status: design, not yet implemented"
    Facts are from ESP-IDF, ESPHome, Home Assistant, GhostESP `v2.2.2` and
    Bruce sources read on 25 December 2026. Nothing here has been run against
    hardware, and the speed of the link has not been measured.

## 1. Summary

A small firmware for a cheap ESP32. It takes the place a Bluetooth device would
have: Home Assistant connects to it through an existing Bluetooth proxy or
adapter, and the app receives data as if the board were plugged into the host.

It has two inputs:

- **Built-in scan.** The ESP32 itself listens for Wi-Fi networks and BLE
  devices. One board and a phone charger are enough.
- **Cable.** Another board, for example one that runs GhostESP, is wired to the
  gateway's serial pins. The gateway passes its lines on.

Bluetooth is the way out that this page is about. The same firmware also prints
its lines over its own USB socket, for a host with a free port. That output is
off until it is chosen at setup, because a USB cable needs no key.

```mermaid
flowchart LR
  B["Scanning board"] -- "serial pins" --> G["Gateway<br/>(ESP32)"]
  W(["Built-in scan"]) --> G
  G == "Bluetooth,<br/>encrypted" ==> P["Bluetooth proxy<br/>or adapter"]
  P --> H["Home Assistant<br/>The Cookie Jar integration: relay only"]
  H --> A["The Cookie Jar<br/>decrypts and decodes"]
```

## 2. Decisions

| Question | Decision | Reason |
| --- | --- | --- |
| Imitate a Biscuit? | **No.** Same shape, own service identifier | Imitation would work with today's release, but the app would record a false origin, setup checks a Biscuit's serial and firmware, no record of a Biscuit has room for what other boards report, and the Biscuit's link has no encryption of its own that we could rely on |
| Decode on the gateway? | **No.** It passes lines | One decoder per board, in Python, tested once, the same over cable and Bluetooth |
| Who holds the key? | The app and the gateway | The proxy and Home Assistant only relay sealed data |
| Can it attack? | **No** | It has no code for it, and its command list is closed |
| Which chips? | ESP32-C6, S3 and C5 first | The owner has them. C3 and the original ESP32 later |

## 3. What already exists

| Project | What it has | Why it is not enough |
| --- | --- | --- |
| GhostESP `blebridge` | Two GhostESP boards joined by a cable, one as Bluetooth bridge | Only for GhostESP; asks for no pairing, and passes every command, attacks included |
| Bruce Bluetooth serial | Nordic UART service carrying the console | The same, for Bruce |
| ESPHome `serial_proxy` | Serial port over Wi-Fi | Good, and supported [separately](README.md#serial-over-the-network); it needs Wi-Fi |

GhostESP's bridge can serve for a quick trial. It is not a base to build on.

## 4. The link

One Bluetooth service with a new random identifier, fixed in the contract, and
three characteristics, as the Biscuit has: **command** (write), **records**
(notify), **status** (read: protocol version and state, nothing about what was
heard).

On it runs a session of the Noise protocol, pattern
`Noise_NNpsk0_25519_ChaChaPoly_SHA256`. ESPHome secures its own API with the
same pattern, so there are implementations in daily use for both ends and nothing
is invented here. It gives mutual proof of the key, encryption, protection
against replay, and a fresh key for each session.

Bluetooth's own pairing is not relied on. Whether it works through a proxy
depends on the proxy's firmware, and it would protect only the hop to the proxy.

| Limit | Value |
| --- | --- |
| Plain message | 1,024 bytes, split over notifications of the negotiated size |
| Line | 512 bytes; longer ones are dropped and counted |
| Lines forwarded | 200 a second, the session budget of ADR-0026 |
| Handshake attempts | 5 a minute, then a pause that grows |
| Connections | One |

### Nothing lost, nothing twice

Lines are sent in numbered batches. The app confirms a batch once it has kept
it; until then the gateway holds it and sends it again after a reconnect. The
batch number together with a random number chosen at start-up forms the
`batch_id` of the [live batch](../contracts/README.md), whose rule is that a
repeated batch writes nothing.

The buffer is in memory only. When it is full, the oldest lines go and the count
is reported. What was heard is never written to the gateway's flash, so a stolen
gateway holds none after it loses power.

The gateway has no clock. It stamps lines with milliseconds since start; the app
relates them to its own time on every connection.

## 5. Keys and setup

1. At first start the gateway makes a random 256-bit key and prints it once over
   USB, with a short name such as `CJ-4F2A`.
2. The operator enters both in the app. The app stores the key as it stores its
   other secrets and never shows it again.
3. Holding the button for ten seconds makes a new key and drops the old one.

A gateway without its key set in an app answers nobody. The key is needed again
only after a reset. Someone with the gateway in their hands can read its flash;
the encrypted key store of the ESP32 prevents that, but burns a fuse and cannot
be undone, so it is an option to choose and not a default.

## 6. Inputs

### Built-in scan

Wi-Fi networks through the ordinary scan function, in passive mode, and BLE
advertisements, also passive. Results go out as
[device lines v1](device-lines.md).

Espressif documents Wi-Fi scanning together with an open Bluetooth connection as
supported and stable, and Wi-Fi *sniffing* together with one as unstable. So the
gateway scans and does not sniff, and it reports networks but not the devices
connected to them. 5 GHz needs a C5.

To save the link, a device is reported when it is new, when its signal changes by
6 dB, and otherwise once a minute.

### Cable

Each supported board has a profile:

| Part of a profile | GhostESP, as example |
| --- | --- |
| Speed | 115200 |
| Lines to forward | Those that start with `WD:` |
| Commands to let through | `wdstream start -wifi`, `-ble`, `wdstream stop`, `wdstream status`, `version` |

The table is generated from the Python adapter and checked in CI, so there is no
second list to keep. A command outside it is refused on the gateway, even with
the right key: a fault or an intruder in the app cannot make a wired board
attack.

Wiring is transmit, receive and ground at 3.3 V. The board's console has to be on
its serial pins and not only on USB.

### Sub-GHz receiver, later

A CC1101 module on the gateway's SPI pins adds sensors, doorbells and meters on
433 or 868 MHz, for people without an SDR stick. Any supported ESP32 with free
SPI pins will do, with one module.

- **It is not an SDR.** It hears one frequency and one kind of modulation at a
  time, and misses what an [SDR](sdr.md) would catch. The chip covers 300 to 348,
  387 to 464 and 779 to 928 MHz; the module's antenna is made for one of them.
- **Receive only.** The chip can transmit. The driver used here has no function
  for it, and the build check of section 9 covers that too.
- Results are the kind `ism_sensor`, with the
  [same privacy rules](sdr.md#6-privacy) as from an SDR: tyre sensors are left out
  by default.
- **Licence.** The library `rtl_433_ESP` has the decoders, under GPL-3.0. This
  project is Apache-2.0. So this input is a separate build, released under
  GPL-3.0, and the ordinary gateway does not contain it.

## 7. Broadcast, for listen-only proxies

A legacy advertisement has 31 bytes. Encrypted records with names do not fit, and
a broadcast is never confirmed. What fits is a summary: lines received in the
last minute, lines waiting, and whether the wired board answers.

It is sent in the open BTHome v2 format, encrypted with a key of its own. Home
Assistant decodes that by itself, so any proxy, listen-only included, shows that a
gateway is alive and how much it is waiting to deliver. To collect the records,
one proxy or adapter that opens connections must be in range.

## 8. Changes in Home Assistant and the app

- **The Cookie Jar's integration** recognises the second service and offers the app three
  WebSocket commands: open, write, subscribe. Administrators only, a limited
  size and number, no decoding, nothing kept. It never has the key.
- **The app** gets one transport, `gateway`, behind the existing contract: the
  Noise session, batches and confirmation. The same transport runs over the
  host's own Bluetooth adapter without Home Assistant in between.
- **New dependencies**: `cryptography`, and `noiseprotocol`, whose last release
  is from 2020 but which Home Assistant's ESPHome support depends on today. Both
  ends are tested against the published Noise test vectors.

A gateway needs the app. The integration alone does not show its data.

## 9. The firmware project

- `firmware/gateway/`, in C on ESP-IDF, pinned by version and container digest.
- The protocol, filter and buffer code also builds on a normal computer, where CI
  runs its unit tests and a fuzzer on the frame parser.
- Built for each chip in CI; released with checksums and the same provenance
  attestation as the app image.
- A build check fails if a function for sending raw Wi-Fi frames is linked in.
  The Wi-Fi radio never joins a network, so the gateway has no IP address.
- Installed over USB by the operator. No update over the air in the first
  version. The app does not flash devices.

This is the first firmware the project maintains. That is a standing cost: a
toolchain to keep current and boards to test on.

## 10. Risks

| Risk | Answer |
| --- | --- |
| The link is too slow for a busy place | Measured first, see below; repeats are left out at the source |
| The gateway occupies a connection slot of the proxy all the time | Shown at setup; ESPHome offers three by default |
| Someone nearby connects first and blocks it | A connection without a valid handshake is closed after five seconds |
| Someone nearby records the radio traffic | Encrypted, with a fresh key for each session |
| A hostile network name | It is data in a line, checked like any other |
| Gateway stolen | Holds its key and no records. Remove it in the app |

## 11. Work

1. **Measure.** A test build sends numbered lines through a real proxy. Continue
   as designed if 50 lines a second of 150 bytes arrive over ten minutes without
   loss; otherwise reduce what is sent before building more.
2. Contract: service identifier, frames, batches, test vectors.
3. App and integration: the transport and the relay, against a simulated gateway.
4. Firmware with the built-in scan, over Bluetooth.
5. The same lines over USB serial, through the serial transport that exists.
6. Cable input, with the GhostESP profile.
7. Broadcast summary.
8. Sub-GHz receiver, as a separate build.

## 12. Accepted when

- A gateway on a phone charger, reached only through an ESPHome proxy, shows
  networks and BLE devices in the app.
- Cutting the link for a minute loses nothing within the buffer and doubles
  nothing.
- Home Assistant's memory and logs contain no address or name from the gateway.
- A wrong key, a replayed session and a command outside the profile are refused,
  each with a test.

## 13. Open questions

| Question | For |
| --- | --- |
| What does the link carry through a proxy? | Step 1, on the owner's hardware |
| Does each board's console run on its pins, or only on USB? | Each board's design |
| Does `rtl_433_ESP` run on the C5 and C6, and does it fit beside both radios? | Step 8 |
| How large can the buffer be on each chip with both radios running? | Step 4 |
