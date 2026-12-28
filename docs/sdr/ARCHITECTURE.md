# Architecture

!!! info "Status: design"
    The formats exist. The processes on this page arrive with the pull requests
    of the [roadmap](DEVELOPMENT_ROADMAP.md).

## 1. The parts

![A browser and remote nodes reach the web service over HTTPS. Behind it the api, the controller, the scanner, the signal processing, the agents and the decoders talk over Unix sockets.](architecture.svg)

| Process | Task | Devices | Network |
| --- | --- | --- | --- |
| `web` | HTTPS and the static files of the console | no | the one public port |
| `api` | HTTP and WebSocket, input checks, rate limits, also for remote nodes | no | none |
| `controller` | Radios, leases, sign-in, roles, audit, history, recordings. The only one that opens the database | no | none |
| `scanner` | Runs scan jobs, with or without a page open | no | none |
| `dsp` | Spectrum, demodulation, samples for decoders. The one link between a node and the controller | no | none; on a remote node outgoing HTTPS only |
| `agent` | USB and serial radios | **yes** | **none** |
| `agent-net` | The same program for radios on the network | no | listed addresses only |
| `decoder-*` | One external decoder each | no | none |
| `mqtt`, optional | Publishes events | no | the broker |
| `metrics`, optional | Numbers for Prometheus | no | its own |

On one machine every connection is a Unix socket in a directory of its own. The
kernel tells the receiving side which service is calling, so there are no internal
ports and no internal passwords. The reasons are in
[ADR-0051](../architecture/decisions/0051-split-the-software-radio-platform-into-processes.md).

## 2. What a part may know

| Part of the code | May import |
| --- | --- |
| `contracts` | nothing of the platform |
| `hardware` | `contracts` |

A new part gets a row here and in `sdr/tests/test_boundaries.py`, which reads the
imports and fails on any other. No part knows Home Assistant, and none imports from
`bridge/`.

## 3. A radio and its drivers

A device record stands for the physical radio. The same stick can be found by
librtlsdr and by SoapySDR; it is still one record, the driver is a setting of it,
and the [lease](../architecture/decisions/0054-lease-a-radio-to-one-holder-at-a-time.md)
is on the radio.

The radio says what it can do in a [capability record](DATA_SCHEMAS.md#3-capabilities).
The console draws only the controls that are in it, and a setting outside it is
refused before the hardware sees it.

## 4. Raw samples stay beside the radio

A stick at 2.4 million samples a second makes 4.8 megabytes a second. These go from
`agent` to `dsp` on the same machine and no further. What leaves the node is the
spectrum, a few kilobytes for each line, and audio, and results.

A receiver that is itself on the network (rtl_tcp, SoapyRemote, the ESP32-S31 by
Ethernet) sends its samples across that network, unencrypted. Such a receiver
belongs on a network that is trusted.

## 5. Which samples belong to which setting

A radio does not mark the sample at which its frequency changed. The agent throws
away what was under way, and only then raises the number of the configuration. Each
frame carries that number, and another for the opening of the radio. The scanner
ignores every frame older than its own command, so it never judges a channel by the
samples of the one before.
