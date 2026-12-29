# Architecture

!!! info "Status: seven of the processes run"
    `api`, `controller`, `scanner`, `agent`, `agent-net` and `dsp` exist, from finding a
    radio to showing its spectrum, playing it and scanning with it, and `web` in front of them without
    HTTPS. Five of them also run [inside The Cookie Jar app](IN_THE_APP.md#8-how-it-is-built),
    in one container and without `web`, with `gate` for machines elsewhere. `uplink` runs on
    those. Everything else arrives with the pull requests of the
    [roadmap](DEVELOPMENT_ROADMAP.md).

## 1. The parts

![A browser and remote nodes reach the web service over HTTPS. Behind it the api, the controller, the scanner, the signal processing, the agents and the decoders talk over Unix sockets.](architecture.svg)

| Process | Task | Devices | Network |
| --- | --- | --- | --- |
| `web` | HTTPS | no | the one public port |
| `api` | HTTP and WebSocket, the files of the console, input checks, rate limits, also for remote nodes | no | none |
| `controller` | Radios, leases, sign-in, roles, audit, history, recordings. The only one that opens the database | no | none |
| `scanner` | Runs scan jobs, with or without a page open | no | none |
| `dsp` | Spectrum, demodulation, samples for decoders. The one link between a node and the controller | no | none |
| `uplink`, on a remote node only | Passes the connections of `dsp`, and on a gateway those of its serial devices, on to the platform, and has the key of the node | no | outgoing HTTPS only |
| `gate`, in the app only | The way in for remote nodes, and for nobody else | no | the one port for them; it cannot call anybody |
| `agent` | USB and serial radios | **yes** | **none** |
| `agent-net` | The same program for radios on the network | no | yes; it calls listed addresses only |
| `decoder-*` | One kind of [decoder](DECODER_PLUGINS.md) each, and the program that it runs | no | none |
| `mqtt`, optional | Tells a broker [facts](OPERATIONS.md#3-tell-a-broker-for-mqtt) that the controller has chosen, and hears nothing from it | no | the broker |

Numbers for Prometheus are an operation of the interface, with the same rights as every other.

On one machine every connection is a Unix socket in a directory of its own. The
kernel tells the receiving side which service is calling, so there are no internal
ports and no internal passwords. The reasons are in
[ADR-0051](../architecture/decisions/0051-split-the-software-radio-platform-into-processes.md).

`api` and the controller speak HTTP over their socket, with one record for a call
and one for its answer. `api` checks the form of a request and knows about cookies
and pages. The controller checks the form again and decides about rights, because a
taken-over `api` could send anything. `sdrctl`, the command on the machine itself,
has a socket of its own, and what it can ask for is not reachable from `api`.

## 2. From an order to the radio

`agent` and `controller` talk through `dsp`, over one connection with short messages in
JSON. The agent says which radios are there and how each open one is, once a second.
The controller says who has a radio, and gives orders. A remote machine sends the same
messages to `/node`. There `dsp` calls `uplink`, which has the key of the machine, calls the
platform and passes the messages on, so that `dsp` has no network anywhere. On the side of the
platform `api` takes them, or `gate` in the app. Nobody calls the machine.
Spectra and sound have a second connection beside it, `/node/media`. They are many, and an
order must not wait behind them. The controller decides who may hear what before it asks
`dsp` for sound, so a machine is never asked for what nobody may hear.

`scanner` calls the controller in the same way. For each scan the controller sends it the
work and the spectra; it answers with a frequency to tune to and with what it has found.
The controller makes the reservation, and checks each order against the scan it is for. So
the scanner cannot touch a radio that no person has given to a scan.

Each radio at the agent has one queue. A new reservation goes through the same queue as
the orders, so an order that was on its way while the radio changed hands comes after it
and does nothing. Only a renewal goes past the queue: a radio that is slow to answer
must not lose its reservation for that.

Each open radio has a process of its own, and so has the search of each
[driver](DRIVER_ADAPTERS.md). A library that crashes takes one radio along and not the
others. One that hangs is noticed after five seconds, and killed; in a search after
twenty. A child process ends by itself when its agent is gone, so the
radio is free again. The agent has one process for one place: if the controller gives a
radio another id, what ran under the old one ends first.

| What stops | What happens |
| --- | --- |
| A radio, or its process | It is `recovering`, and opened again when it is back |
| `agent` | Its radios close. They are opened again when somebody asks for it |
| `dsp`, or the line to another machine | The radios play on for as long as their reservation holds. Afterwards everything is as before |
| `controller` | The same. When it is back, whoever wants a radio reserves and opens it again |
| `scanner` | Its scans wait, and [go on by themselves](SCANNER_ENGINE.md#6-who-comes-first) |

Every start of the controller has a higher number, the `term`, and each reservation has
its place in that term, the `fence`. The agent remembers the highest pair and does what
has exactly this pair. If the database was restored and the controller is behind, the
agent says so, and the controller goes on above it. That holds for this machine alone:
what one machine claims to have seen changes nothing for another.

Whoever gets a radio does not wait for the one before. An opening that is still under
way is given up when the radio changes hands. If a library hangs in it, its process is
killed after two seconds.

## 3. The containers

`sdr/compose.yaml` starts the processes on one machine. Four images are enough: one
with the radio libraries, one with the programs of the decoders, one for the other services,
and one with the web server, which has nothing else in it. Every container has
a user of its own, a file system that cannot be written, no right of the kernel beyond
that of an ordinary user, and a limit on memory and processes.

- Only `web` and `agent-net` have a network. The others have none at all.
- Only `agent` sees `/dev/bus/usb`. The kernel lets its container open USB devices and
  nothing else, and of these the ones that belong to the group `sdr-usb`.
- The folder of each socket is a volume in memory. It belongs to the service that
  listens there, and only the group of the one that calls can enter it.
- `state` is the only volume that lasts. It has the database and the recordings.

`sdr/compose.mqtt.yaml` adds `mqtt` with an image and a network of its own, and one more socket
at the controller. Without this file neither is there.

`sdr/compose.node.yaml` is for a machine near the antenna. It starts `agent`, `dsp`, the
decoders and `uplink`, with the same limits, and opens no port.

`web` answers to `localhost`, `127.0.0.1` and `[::1]` only. A page that points a name of
its own to this machine gets nothing. With `sdr/compose.https.yaml` it has a second port, with
encryption, for other machines, and answers there to the one name of its certificate
([ADR-0065](../architecture/decisions/0065-deliver-the-platform-as-signed-images-with-https-of-its-own.md)).
[Run it with Docker](DOCKER_DEPLOYMENT.md) says how all of this is started and looked after.

## 4. What a part may know

| Part of the code | May import |
| --- | --- |
| `contracts` | nothing of the platform |
| `hardware` | `contracts` |
| `interface`, the table of operations with their requests and answers | `contracts` |
| `link`, the sockets between the processes | `contracts`, `interface` |
| `store`, the database | `contracts`, `interface` |
| `kinds`, `plans`, the decoders and the band plans that come with the platform, as data | `contracts` |
| `controller` | `contracts`, `interface`, `kinds`, `link`, `plans`, `runtime`, `store` |
| `mqtt` | `contracts`, `interface`, `link`, `runtime` |
| `api` | `contracts`, `interface`, `link`, `runtime` |
| `scanner` | `contracts`, `interface`, `link`, `runtime` |
| `drivers`, one module for each kind of radio | `contracts`, `hardware` |
| `agent` | `contracts`, `drivers`, `link`, `runtime` |
| `dsp` | `contracts`, `link`, `runtime` |
| `runtime`, how each process starts, logs and stops | nothing of the platform |
| `sdrctl` | `agent` for the probe, `contracts`, `interface`, `link`, `runtime`, `store` |

A new part gets a row here and in `sdr/tests/test_boundaries.py`, which reads the
imports and fails on any other. No part knows Home Assistant, and none imports from
`bridge/`.

## 5. A radio and its drivers

A device record stands for the physical radio. The same stick can be found by
librtlsdr and by SoapySDR; it is still one record, the
[driver is a setting](DRIVER_ADAPTERS.md#3-choosing-a-driver) of it, and the [lease](../architecture/decisions/0054-lease-a-radio-to-one-holder-at-a-time.md)
is on the radio.

A stick that is plugged in elsewhere is known again by its serial number, if no other
radio of the same kind has the same number. Many cheap sticks do. Then each socket
counts as a radio of its own, because a wrong guess would exchange two antennas.

The radio says what it can do in a [capability record](DATA_SCHEMAS.md#3-capabilities).
The console draws only the controls that are in it, and a setting outside it is
refused before the hardware sees it.

## 6. Raw samples stay beside the radio

A stick at 2.4 million samples a second makes 4.8 megabytes a second. These go from
`agent` to `dsp` on the same machine and no further. What leaves the node is the
spectrum, a few kilobytes for each line, and audio, and results. The agent has a socket
for each open radio, and gives its samples to `dsp` alone. If `dsp` is too slow, the agent throws blocks away and says how many samples were in them.
[DSP_PIPELINE.md](DSP_PIPELINE.md) has the rest of the way.

A receiver that is itself on the network (rtl_tcp, SoapyRemote, the ESP32-S31 by
Ethernet) sends its samples across that network, unencrypted. Such a receiver
belongs on a network that is trusted.

## 7. Which samples belong to which setting

A radio does not mark the sample at which its frequency changed. The agent throws
away what was under way, and only then raises the number of the configuration. Each
frame carries that number, and another for the opening of the radio. The scanner
ignores every frame older than its own command, so it never judges a channel by the
samples of the one before.
