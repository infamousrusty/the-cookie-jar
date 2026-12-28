---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0062. Hold each decoder as a program that may be taken over

## Context and problem statement

What sensors, aircraft, ships and amateurs send is understood by programs that other projects
have written and improved for years: rtl_433, readsb, AIS-catcher, multimon-ng. They are
written in C and C++, and read what anybody within reach can send. Each has its own way to be
started and to answer, and most would like to open the radio themselves. How does the platform
use them without depending on them, and without trusting them?

## Decision drivers

- The interface and the console must not know a program.
- A fault in one must not reach the radio, the network, the settings or another decoder.
- What is not meant for everybody must not be stored because a program understands it.
- Several decoders have to share one radio, with people and with scans.
- It has to run in containers, and inside the app, which is one container.

## Considered options

1. **A process for each kind, that gives one channel to the program on its standard input, and
   takes from its output only what is in a list of ours.**
2. Each program opens the radio, or an rtl_tcp server, itself.
3. The programs answer over the network, as most can (JSON over UDP, MQTT, a web page).
4. Libraries inside the signal processing, or decoders written anew.
5. Plug-ins that a person puts into a folder.

## Decision outcome

Chosen option: 1. With option 2 a radio works for one program, and that program can tune it.
Option 3 needs a network where there is none, and takes over whatever a program chooses to
say. Option 4 puts code that reads strangers' data into the process that has everybody's
samples, or takes years. Option 5 runs whatever somebody has put there.

- **`dsp` cuts out the channel** and brings it to the rate that the program wants, as samples or
  as the sound of an FM receiver. The program does not know which radio it is, or that there is
  one.
- **A process for each kind** has a user of its own and one socket, to `dsp`. It starts the
  program, limits it, watches it, and starts it again with growing waits until it has failed too
  often. It reads each line and passes on known fields with possible values.
- **The list of what a kind may tell is data** (`kinds`). The controller checks each result
  against it once more, because it does not trust the process either. It makes codes out of the
  numbers of sensors, and stores.
- **The controller shares out the radio**: people first, then decoders, then scans. Decoders
  whose channels fit into one band have the radio together, and a person who tunes to a place
  that contains a channel takes nothing away.
- **An administrator accepts a notice** before any decoder works (ADR-0058).
- **ACARS is locked, and pagers are not there.** Both are messages to somebody in particular.
- **The programs are built from fixed commits**, without the parts for radios and connections as
  far as they can be left out, for Debian and for the app's Alpine. The images hold their source.
- **LoRa has a detector of our own**, held in the same way. It says that there was a
  transmission and with which settings. Programs that decode LoRa would read its content.

### Consequences

- Good: whoever takes a program over by radio can tell wrong results of its kind, and no more.
- Good: another program for the same kind changes one class and nothing that anybody else sees.
- Good: a decoder goes on while a person looks at the same band.
- Bad / trade-off: each kind takes about 26 MB of memory while it waits, in the app too. There
  the option `radio_decoders` switches all of them off.
- Bad / trade-off: a channel is cut out before the program sees it. What the program would do
  better with the whole band of a certain radio is lost.
- Bad / trade-off: a new field of a program does not show until somebody has put it in the list.
- Bad / trade-off: two builds of the same four programs, for two C libraries.
- Bad / trade-off: the app's image holds programs under GPL-3.0, beside the app and not linked
  with it.
- Security impact: the parts most exposed to strangers have the fewest rights of all. In the app
  they share a kernel, a container and `/dev/shm` with the rest, and are kept apart by users, a
  filter for system calls and an AppArmor profile, not by containers.

## More information

- [Decoders](../../sdr/DECODER_PLUGINS.md)
- [Security and privacy](../../sdr/SECURITY.md)
