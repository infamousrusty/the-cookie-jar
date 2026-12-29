# Ways in: how data reaches The Cookie Jar

!!! info "Status: designs, except where the table says that a route exists"
    Upstream facts were read from source and documentation on 25 December
    2026. Nothing on these pages has been run against hardware.

A board is only useful if its data can reach the app. Home Assistant runs in
many places, and often no serial port is free or can be passed through. These
pages design every way in, so that a board's decoder is written once and works
over all of them.

## The routes

| Route | Needs | Live | Commands | Design |
| --- | --- | --- | --- | --- |
| **Bluetooth gateway**: small firmware that stands where a Bluetooth device would | An ESP32, and a proxy or adapter that can open connections | Yes | Passive ones | [Bluetooth gateway](bluetooth-gateway.md) |
| **Files**: JSON or CSV, signed, imported in the app | Nothing | No | No | [Signed files](signed-files.md) |
| **Serial over the network**: ESPHome's serial proxy | An ESP32 on Wi-Fi, Home Assistant 2026.5 or later | Yes | Passive ones | [below](#serial-over-the-network) |
| **Serial cable** to the host | A free port that the host passes through | Yes | Passive ones | [Board designs](../devices/README.md) |
| **Biscuit over Bluetooth** | A Biscuit | Yes | Yes | Exists |
| **Upload over HTTPS** | A node with a token | No, a file afterwards | No | [Exists](../receiver-upload.md) |
| **Live link over HTTPS** | The same node and token | Yes | No | [Exists](live-data.md) |
| **Software radio** | An SDR stick in the app, or with a decoder app | Yes | No | [In the app](../sdr/IN_THE_APP.md), [other decoders](sdr.md) |

What travels is either a board's own lines, decoded by that board's adapter, or
the project's own [device lines](device-lines.md), which are JSON with a
declared schema version.

## One pipeline

```mermaid
flowchart LR
  G["Bluetooth gateway"] --> T["Transport:<br/>bytes to lines"]
  N["ESPHome serial proxy"] --> T
  S["Serial cable"] --> T
  T --> A["Adapter:<br/>one per board or schema"]
  A --> O["Live observation v1"]
  R["SDR decoder app"] --> D["Feed reader"] --> O
  F["File import"] --> V["Check signature<br/>and duplicates"] --> I["Archive and index"]
  O --> I
```

- **A transport moves lines and understands none of them.** An adapter
  understands lines and does not know how they came. This is the contract of
  [ADR-0026](../architecture/decisions/0026-transport-abstraction-and-session-supervision.md),
  and it is what lets one GhostESP adapter serve three routes.
- **Everything that arrives is untrusted**, also over an authenticated link: the
  contents come from radios nearby. Each step has a size limit, a rate limit and
  a counter for what it dropped.
- **No route carries attack functions.** The rule of
  [ADR-0021](../architecture/decisions/0021-adapter-architecture-and-offensive-policy.md)
  holds for all of them.

## Not every Bluetooth proxy is enough

Home Assistant's own documentation lists what each kind of proxy can do:

| Proxy | Hears advertisements | Opens connections |
| --- | --- | --- |
| ESPHome on an ESP32 | Yes | Yes, three by default |
| Shelly Gen2 and later | Yes | **No** |
| SMLIGHT SLZB-U | Yes | **No** |
| Adapter in or on the host | Yes | Yes |

A Biscuit already needs a connection, and so does the gateway's data. For
listen-only proxies the gateway also broadcasts its totals, which every proxy
can carry; see [Broadcast](bluetooth-gateway.md#7-broadcast-for-listen-only-proxies).
Records themselves do not fit in a broadcast.

## Serial over the network

ESPHome has a component, `serial_proxy`, that offers a serial port of an ESP32
to Home Assistant over Wi-Fi, encrypted with the node's API key. Home Assistant
has been able to open such a port since 2026.5. On an ESP32-S3 the port can also
be a USB socket, so a board plugs in with its normal cable.

This gives a host without a free port a serial board with **no firmware of our
own**, and one ESP32 can be the Bluetooth proxy at the same time.

| | Bluetooth gateway | ESPHome serial proxy |
| --- | --- | --- |
| Firmware to maintain | Ours | None |
| Needs Wi-Fi where the board is | No | Yes |
| Works alone, without a second board | Yes, with its built-in scan | No |
| Keeps records while the link is down | Yes, within memory | No |
| Limits commands on the device | Yes | No, a plain byte pipe |
| Stability | Ours to keep | Marked experimental upstream |

Both end in the same place in the app, so the second costs one small transport.
The gateway comes first, because it needs neither Wi-Fi nor a second board.

## Order

Set by the owner on 25 December 2026: what most people can use comes first.

1. **Firmware reached through Bluetooth proxies**: the
   [gateway](bluetooth-gateway.md) with its built-in scan. One ESP32, any USB
   power supply, no cable to the host.
2. **The same firmware over serial**, for hosts that have a free port.
3. **Firmware that connects to other boards**: the gateway's cable input, with
   the [GhostESP adapter](../devices/ghostesp.md) first. The ESPHome serial proxy
   goes here too.

Two parts run beside it. [Device lines v1](device-lines.md) comes before step 1,
because the gateway speaks it. [File import](signed-files.md) needs no hardware
and helps every installation, so it does not wait. [SDR](sdr.md) is independent.

The [802.15.4 firmware](../devices/esp32-c6-h2.md) planned for the ESP32-C6 and
H2 becomes one more input of the gateway, not a firmware of its own.
