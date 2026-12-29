# Serial devices: messages between gateway and app

For people who change either end. How to use serial devices: [Gateway](README.md).
Why it is built like this: [ADR-0082](../architecture/decisions/0082-let-the-gateway-decide-what-a-serial-device-is-sent.md)
for the gateway, and [ADR-0083](../architecture/decisions/0083-work-with-the-boards-of-a-gateway-in-the-bridge.md)
for the app.

The guard (`cookie-jar-guard`) opens a WebSocket at the local socket
`/run/cookie-jar-uplink/serial.sock`, path `/node/serial`. It tries again every five
seconds for as long as nobody answers there. Text messages are JSON, binary messages
are bytes from or for a device. Whole numbers are 0 to 2³²−1 unless something else is
said, and big-endian in binary messages.

The app's end is `bridge/biscuit_bridge/gateways.py`. In between, `uplink` on the gateway
and the gate and controller of the app's radio platform let the connection in and pass it
on. None of them reads what goes over it.

## From the guard

| Message | Fields | When |
| --- | --- | --- |
| `devices` | `version` (1), `devices`: `id`, `vendor`, `product`, `name`, `has_serial`, `unlocked` | First, then whenever something in it changes. Always the whole list |
| `opened` | `request`, `stream`, `mode`, `next` | The device is in use. Its next byte is number `next` |
| `written` | `request` | The bytes are with ser2net. Not a sign that the board has read them |
| `refused` | `request`, `why` | It was not done, and nothing of it was sent |
| `closed` | `stream`, `why` | The device is not in use any more |

A binary message is `stream` (4 bytes), the number of its first byte (8 bytes), and what
the device said. The numbers count from 0 when a device is opened, so a gap shows.

`id` stays the same when the device is plugged in again. It is a hash, and says nothing
about the serial number. `has_serial` is false for a device without a usable one: its
`id` belongs to the USB socket then. `name` is chosen by the device, so treat it as such.

## From the app

| Message | Fields | Does |
| --- | --- | --- |
| `open` | `request`, `device`, `mode`, `stops` (at most 4 lines, optional) | Takes the device. Only one can have it |
| `open` with `stream` and `next` | The same, and what the app has already | Goes on with a stream after the connection was lost |
| `close` | `request`, `stream` | Lets go of it. The answer is `closed` |

A binary message is `stream` (4 bytes), `request` (4 bytes), and what the device is to be
sent. The answer is `written` or `refused`.

| `mode` | The device may be sent |
| --- | --- |
| `listen` | Nothing |
| `commands` | Whole lines from the list in `lines.py`: questions, scans that receive, and what ends them |
| `full` | Anything, but only while somebody has unlocked it on the gateway |

`stops` are the lines that end what the app is about to start, such as `stopscan`. The
guard sends them when it lets go of a device in the mode `commands`, whatever the reason.

A message that cannot be read ends the connection, on either side.

The app opens every device in the mode `commands`, and sends the `stops` of the firmware
that was added there. While it only asks a device who it is, there are none.

## Reasons

| `why` | In | Means |
| --- | --- | --- |
| `not_there` | `refused` | No such device or stream |
| `in_use` | `refused` | The app has this device open already |
| `too_many` | `refused` | 16 devices are in use |
| `not_unlocked` | `refused` | `full` needs somebody at the gateway |
| `stopping` | `refused` | It still has to be told to stop what was unlocked. Try again |
| `disk_full` | `refused` | The gateway could not write down that it owes this device a stop |
| `not_a_stop` | `refused` | A line in `stops` that ends nothing |
| `only_listening` | `refused` | Bytes for a device in the mode `listen` |
| `not_on_the_list` | `refused` | Not whole lines, or one that is not on the list |
| `too_fast` | `refused` | More than 4096 bytes a second |
| `closed` | `closed` | The app asked for it, or opened the device anew |
| `unplugged` | `closed` | The device or its ser2net is gone |
| `write_failed` | `closed` | The device took nothing for five seconds |
| `unlock_over` | `closed` | The time ran out, or somebody took it back |
| `app_away` | `closed` | Nobody asked for the stream for 30 seconds |
| `gateway_stops` | `closed` | The guard ends |

## When the connection is lost

The devices stay in use for 30 seconds, and the guard keeps the last megabyte of each.
The app connects, sends `open` with the old `stream` and with `next`, the number of the
first byte that it does not have. `opened` says where it really goes on: a higher number
means that the bytes between were too many to keep. After 30 seconds the guard sends the
`stops` and lets go. A stream that the app does not ask for is let go in the same way.

An app that is connected but does not read is cut off after five seconds.

## How something unlocked ends

Before the first byte in the mode `full` the guard writes the device down on the disk. It
crosses it out only after an empty line, `stop` and `stopscan` have gone out over a new
connection to its ser2net. The new connection makes sure that nothing older still waits
in front of them. Until then the device can be opened in the mode `full` only, and the
guard tries again every second, also after a crash or a restart.

A trusted device is not sent these lines, because it is a radio that does not know them.
It gets them when the trust is taken back.
