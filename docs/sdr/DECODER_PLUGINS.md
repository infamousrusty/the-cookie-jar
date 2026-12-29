# Decoders

A decoder makes sense of what a radio picks up: a weather sensor's temperature, an
aircraft's position, a ship's name. Almost all of them are programs of other projects.
The platform gives each one samples, limits and a place without a network, and takes from it
only what is in a list. It is set up under **Decoders** in the console, by an administrator.

!!! warning "Not tested on a real radio"
    The programs were run with made signals, each inside its image. None of them has heard a
    real transmission yet, and nobody has compared how many a radio with this platform
    catches with what another receiver does.

## 1. What there is

| Kind | What it tells | Program | Where |
| --- | --- | --- | --- |
| `rtl433` | Weather and garden sensors: temperature, humidity, rain, wind and more. Of everything else that the program knows, such as key fobs, door contacts and tyre sensors, only that one was heard, its model and its sort. Of everything how it was sent, and how far above the noise | rtl_433 | 433.92, 868.3, 315, 915 MHz |
| `adsb` | Aircraft: call sign, position, height, speed. Also how good the reception is | readsb | 1090 MHz |
| `ais` | Ships and buoys: name, position, course, size. Not the messages between ships | AIS-catcher | 162 MHz, both channels |
| `aprs` | Amateur radio beacons: position and weather. Not what somebody wrote | multimon-ng | 144.8 MHz in Europe, 144.39, 145.175 |
| `lora` | That somebody sends with LoRa, and with which settings. Nothing of what is sent | the platform's own | 869.525 and 868.3 MHz in Europe, 906.875 |
| `acars` | Messages between aircraft and their airlines. **Locked** | acarsdec, not shipped | |

`GET /api/v1/decoder-kinds` gives the same list, with every field that a kind can tell.

### The sort of a device

`device_class` says what a device at 433 or 868 MHz is, such as `climate_sensor`, `key_fob`,
`gate_remote`, `alarm_sensor`, `smoke_alarm`, `meter` or `tyre_sensor`. It comes from what rtl_433
says about the format that it has recognised, not from what was sent. Two makes with the same
format cannot be told apart, and if the description names no sort, there is none.

`modulation` is `ASK`, `FSK` or `LoRa`, and `snr_db` the strength above the noise, as rtl_433
measures both. A signal that rtl_433 does not know is in no result. A
[scan](SCANNER_ENGINE.md) of the band notes that too, with its level, width and length.
Neither says that a signal means harm.

### How well aircraft are received

A decoder of the kind `adsb` has `reception`, which readsb measures for the last minute and the
platform reads every 10 seconds:

| Field | Meaning |
| --- | --- |
| `seconds` | The time that the figures are about |
| `messages`, `positions` | Whole messages, and the positions among them |
| `senders` | Aircraft that were heard of late |
| `signal_dbfs`, `noise_dbfs` | The mean level of the messages, and of what is between them. More between the two is better |
| `too_strong` | Messages near the limit of the radio. If there are many, lower the gain |

It is there while the decoder works, and in the [figures](OPERATIONS.md) for Prometheus. How
many messages were missed cannot be known, so nothing here says it.

### LoRa

The detector looks for the beginning of a LoRa transmission: eight or more rises of the
frequency in a row, all alike. It says when it was, where, how strong, how wide (62.5, 125
or 250 kHz) and with which spreading factor (7 to 12). That is what Meshtastic, MeshCore and
LoRaWAN have in common. It does not read a header, an address or a message, and cannot tell
the three apart.

- It hears one transmission at a time in each place of the band. Two at once on the same
  frequency count as one, or as none.
- What gateways of LoRaWAN send back to their nodes has falling tones instead, and is not
  looked for.
- Found in 248 of 248 tries with a clear made signal. At the lowest level at which a real
  receiver would still understand it, it was found in all of 72, but in three of them at a
  wrong frequency.
- In five minutes of made noise it found nothing, and neither did it in signals of the other
  kinds. How rarely it is wrong over weeks has not been tried.

## 2. What is not there, and why

A decoder is only added if what it understands is meant for everybody
([ADR-0058](../architecture/decisions/README.md)), or if it keeps nothing of what is not.
For everything that is sent to somebody in particular, section 48 of the Wireless Telegraphy
Act 2006 is the measure in the United Kingdom.

These are the other decoders that OpenWebRX+ and similar receivers offer:

| Decoder | Decision |
| --- | --- |
| Pagers (POCSAG, FLEX) | Not offered. Pages are messages to one person, often about patients. multimon-ng can decode them, and the platform never starts it with that option |
| ACARS, HFDL, VDL2 | Locked. Messages between an aircraft and its airline. Until a lawyer has looked at it the kind is in the list with the reason, no setting opens it, and no image has the program |
| Digital speech (DMR, D-Star, NXDN, TETRA, P25, YSF) | Not offered. Much of it is private or encrypted, and the common speech codecs are under patents or licences that do not fit |
| Weather satellites (APT, LRPT) | Can follow. Sent for everybody. They need a recording of a whole pass, which the platform can make now, and a decoder that works on it |
| FT8, WSPR, PSK31, RTTY, Morse | Can follow. Amateurs send them for everybody to hear. They need radios for short wave, and WSJT-X's programs, which decode a whole period at once |
| RDS, the text beside FM radio | Can follow, as part of the signal processing and not as a decoder |
| DAB | Can follow. A broadcast, but a whole ensemble is a receiver of its own |
| ISM devices beyond sensors | Known to rtl_433. The platform notes that one was heard, its model and its sort, and not which one, nor what it sent |

## 3. Set one up

1. An administrator reads and accepts the notice about decoding, once for the platform.
2. On the page **Decoders** they choose a kind, a radio and one of the places, and set the
   gain, or leave it automatic.
3. The decoder works from then on, by itself, after a restart too.

A decoder has its radio whenever no person does:

- **A person comes first.** While somebody uses the radio, the decoder goes on if what they
  have tuned to contains its channel, and waits otherwise (`taken_by_person`).
- **A decoder comes before a scan.** The scan waits, and says so.
- **Decoders share a radio** if their channels fit into its band together. If not, the older
  one has it, and the other says `taken_by_decoder`.

**Only what is near.** A decoder of aircraft, ships or amateur stations can have an `area`: a
place and a distance in km. What is further away, or has not said where it is, is not shown,
stored or passed on, and `outside` counts it. A message without a position belongs to
where the same sender was in the last 10 minutes. The place is a setting of the platform. No
decoder and no other machine gets it, but everybody who can sign in sees it.

At most 8 decoders work with one radio, 8 of the same kind on one machine, and 64 altogether.
A decoder can be switched off and removed at any time, also when the notice is not accepted.

| State | Meaning |
| --- | --- |
| `stopped` | Switched off |
| `starting` | Its program is being started |
| `running` | It gets samples |
| `paused` | It waits. `reason` says for what: the radio is with somebody else, the notice was withdrawn, the machine is away, or its program does not run there (`no_decoder`) |
| `restarting` | Its program has ended. It is started again after 1, 2, 4 and so on up to 60 seconds |
| `failed` | Its program has ended more often than `restarts_per_hour`. Switch it off and on again to start it |

A decoder also counts what it has told (`results`), what was left out because it was too much
or damaged (`refused`), and the samples that never reached its program (`lost_samples`). The
counters begin anew when its work does.

## 4. What is kept

`GET /api/v1/decoder-results` has what was heard, the newest first, and the stream has it as it comes.
A [result](DATA_SCHEMAS.md) is one thing with single values: `temperature_c`, `altitude_ft`.

- **Only what is in the list** (section 1) goes further than the controller, whatever a
  program prints. Each value has to be of the right sort and possible. The reader leaves out
  what is not. The controller looks again, at every value, at the name of the thing and at the
  frequency, and refuses the whole result if one of them cannot be. What a person has chosen,
  such as the name of a ship or the model of a sensor, is at most 40 letters, digits and signs.
- **No text.** What radio amateurs write is counted and not kept.
- **Names** of aircraft, ships and amateur stations stay as they are sent, because they are
  sent for everyone. The number of a sensor becomes a code that is made with a key of this
  installation, and means nothing elsewhere. Of a key fob there is no number at all.
- **The same thing is told every 10 seconds at most, and stored once a minute at most.** What
  says something else about it, as a ship that sends now its position and now its name, counts
  apart. A LoRa transmission counts each time.
- **For how long** is the setting `history_days`. What a removed decoder has stored stays until it is too old.

If the notice is withdrawn, all decoders stop at once.

## 5. How a program is held

```text
dsp ── the channel, as samples or as sound ──▶ decoder-KIND ── standard input ──▶ program
 ▲                                                  │                                │
 └───────────── what it understood, checked ◀───────┴── one line of text for each ◀──┘
```

- **It has no radio, no network and no key.** It gets the one channel that it needs, cut out
  of the band, on its standard input. Each kind is a container and a user of its own. In the
  app it is a user, a filter that refuses every socket but Unix ones, and an AppArmor profile.
- **It is expected to be taken over.** It reads what anybody can send. Whoever takes it over
  can tell wrong results of its own kind, and nothing else. Whatever it starts besides is ended
  with it, also what has left its group, and the user of a kind has at most 128 processes and
  threads.
- **It has limits.** Memory (`limits.memory_mib`, 256 unless it is changed, and besides that what a
  program sets aside without using it, `untouched_mib` of its reader), 64 open files,
  files of at most 16 MB in a folder that is gone when it ends, a lower priority than the rest,
  the first place in the row when the machine runs out of memory, and so many results in a second (`limits.results_per_s`).
- **It is watched.** If it does not take samples for `limits.silence_s` seconds, or ends, it is
  started again. A program that hears nothing is not started again for that: a quiet band is no
  fault. After a minute without samples it is ended, and started with the next ones. readsb
  would give up by itself after ten seconds, so for it this is five seconds.
- **It is slower than the radio?** Then samples are lost and counted. Nothing waits for it.

The programs are built from fixed commits
([`sdr/native/decoders.txt`](https://github.com/infamousrusty/the-cookie-jar/blob/dev/sdr/native/decoders.txt)),
without the parts that open radios, web pages or connections as far as these can be left out.
Their source is in the image, as their licences ask.

## 6. Add one

A decoder is code of this project. The platform loads none while it runs, neither from a
folder nor from a network, because whoever could put one there could run anything.

1. **Settle what it may tell**, and whether what it understands is meant for everybody. If
   that is not clear, it does not go in, or goes in as `locked` with the reason.
2. **`kinds/__init__.py`**: an entry with its places, their width and sample rate, the class of
   its content, and each field with its unit. In `kinds/fields.py`, what each new field can hold
   and how a thing can be called that keeps its name. This is the list of section 4. The console, the
   interface and the check of every result follow from it.
3. **`decoders/readers.py`**: a class that says how the program is started and turns one line of
   its output into a `Fact`. It takes what it knows, and passes over the rest without an error.
4. **`link/sockets.py`**: a user for its process.
5. **The program**: a line in `sdr/native/decoders.txt` and a step in `build-decoders.sh`, and in
   the app's Dockerfile and `addon/radio/build-decoders.sh`. Fixed commits, no other source.
6. **A service** in `sdr/compose.yaml`, `sdr/compose.node.yaml` and in the app.
7. **Tests**: lines that the real program has printed, damaged and lying ones, and a made
   signal in `tests/senders.py` that the real program understands.

A detector that is written here, as `lora` is, is a program too, and is held in the same way.

## 7. Try it with the real programs

```sh
sdr/native/build-decoders.sh "$HOME/decoder-programs"
SDR_TEST_DECODERS="$HOME/decoder-programs" python -m pytest sdr/tests/test_decoder_programs.py
```

Without `SDR_TEST_DECODERS` these tests are left out. CI builds the programs and runs them.
