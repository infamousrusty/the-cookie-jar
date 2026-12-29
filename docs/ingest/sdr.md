# Software radio (SDR)

!!! warning "Status: replaced in part"
    The first design. Since then the project has its own
    [radio in the app](../sdr/IN_THE_APP.md), and its decoders for aircraft and sensors
    come next ([roadmap](../sdr/DEVELOPMENT_ROADMAP.md)). Section 2 no longer holds: the app
    may open one USB device, not all of them
    ([ADR-0060](../architecture/decisions/0060-put-the-radio-into-the-app-with-one-usb-stick.md)).
    What is left of this page is the way to read the output of a decoder app that somebody
    else wrote, and the rules for privacy.
    Read from the sources of Home Assistant, readsb, rtl_433 and two community
    apps on 25 December 2026. Nothing here has been run with a stick.

## 1. Summary

A receive-only USB stick adds two kinds of data the ESP32 boards cannot hear:

| Band | Decoder | Data |
| --- | --- | --- |
| 1090 MHz | readsb | Aircraft: ADS-B and Mode S |
| 433 or 868 MHz | rtl_433 | Weather sensors, meters, tyre sensors and similar |

**One stick receives one band at a time.** Both at once need two sticks.

A stick can also belong to one program only: either to the radio in the app or to a
decoder app.

The stick stays at the Home Assistant host, in one place. The
[gateway firmware](bluetooth-gateway.md) has no SDR function, and none is planned. For
433 or 868 MHz it can later take a [simple receiver chip](bluetooth-gateway.md#sub-ghz-receiver-later),
which leaves the stick free for aircraft.

## 2. Why a separate app, as it was seen then

Home Assistant gives an app USB devices with one switch, `usb: true`. It opens
**every** USB device of the host to that app, Bluetooth adapter and Zigbee stick
included. The narrower choice of a single USB device exists, but such a device has
no lasting name and may change its path after a restart or when replugged.

The Cookie Jar holds credentials and personal data, talks to Home Assistant and
offers a web page. Adding every USB device to that, and a decoder written in C that
reads whatever is on the air, is the wrong direction. In its own app the decoder
has the stick and nothing else.

## 3. Which stick

| Nooelec model | Tuner | 1090 MHz | 433 and 868 MHz |
| --- | --- | --- | --- |
| NESDR SMArt v5, Nano 3 and others with R820T2 | R820T2 | Yes | Yes |
| NESDR SMArt XTR, SMArTee XTR | E4000 | **Not recommended by Nooelec**: a gap near 1100 MHz | Yes |

The USB identifier is the same for both. The name printed on the stick decides.

Two things to check on the host: that the virtual machine passes the stick through,
and that no television driver has taken it. The kernel settings read for the
virtual machine image do not switch that driver on.

## 4. Decoder apps

| App | Output | Judgement |
| --- | --- | --- |
| rtl_433 from `pbkhrv/rtl_433-hass-addons` | MQTT, HTTP and others | **Use for 433 and 868 MHz** |
| ADS-B Multi Portal Feeder from `MaxWinterstein/homeassistant-addons` | `aircraft.json` over HTTP | Use for a first test only. Its author calls it experimental, and **it is set to send to public flight-tracking sites**; switch those off first |
| Our own small readsb app | `aircraft.json`, no sending | Build if the first test proves useful |

Both existing apps are written by others and need `usb: true` themselves. That is
the operator's decision, and the page says so.

## 5. Reading the output

| | Aircraft | Sensors |
| --- | --- | --- |
| From | `aircraft.json`, once every five seconds | An MQTT topic that the operator names |
| Limits | 4 MiB, five seconds, no redirects, addresses inside the host's app network only | Message size and rate |
| New kind | `aircraft` | `ism_sensor` |
| Identifier | 24-bit aircraft address | Model and sensor id |
| Signal | dBFS, **not** dBm. Kept in its own field and never compared with Wi-Fi | As reported |

Aircraft without a position are kept without one; the position belongs to the
aircraft and not to the receiver, and is marked so. Neither kind goes to the MQTT
broker from this app.

## 6. Privacy

- **Tyre sensors identify vehicles.** Their ids are always hashed, whatever the
  privacy setting, or left out. Leaving them out is the default.
- rtl_433 itself publishes ids unchanged to the broker. To keep them off it, tyre
  sensor decoders are switched off in rtl_433. The guide gives the setting.
- Private aircraft can point to a person. They follow the same retention as
  everything else.
- Nothing is sent to a flight-tracking or mapping service.

## 7. Law

In the United Kingdom, receiving equipment needs no licence. Whether one may use
the content of messages meant for others is a separate question under section 48 of
the Wireless Telegraphy Act 2006. **This is not settled here** and belongs to the
project's legal review, with the data protection assessment. Until then the feeds
are off by default and carry a notice.

## 8. Work

1. Test: the operator installs one decoder app and the project keeps a sample of
   its output, with ids replaced.
2. Contract: the two kinds, and signal in dBFS.
3. Feed reader for rtl_433, then for aircraft.
4. Own readsb app, if wanted.

## 9. Accepted when

- The app's manifest has no `usb`.
- An unreachable, slow, oversized or malformed feed is shown as such and disturbs
  no other source.
- No tyre sensor id appears unhashed in storage, logs or exports.

## 10. Open questions

| Question | For |
| --- | --- |
| Which model is the stick, and which band comes first? | Owner |
| Section 48 | Legal review |
