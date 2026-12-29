# Scanner

The scanner goes through frequencies with a radio that nobody uses, and notes when and
where there was a signal. It says nothing of what a signal contained.

It is a process of its own, `scanner`, and works without a page being open. A scan belongs
to the `controller`: it is stored there, started and stopped there, and waits for its radio
like everybody else. The scanner gets the work and the spectra, says where to tune to and
what it has found, and can do nothing else. It has no radio, no database and no network.

!!! warning "Not tested on a real radio"
    Everything here is measured with made signals. How long a real stick needs after it was
    tuned, and what it makes by itself, is not in these figures.

## 1. A radio is not everywhere at once

A radio hears a band as wide as its sample rate. What is wider than that is heard one piece
after the other, and while the scanner listens to one of them, it hears nothing of the
others. So every scan says two things about its last round:

- `round_s`, how long the round took;
- `heard_share`, how much of all there was to hear it has listened to: of the whole range
  *and* of the whole time. It is 1 only if the radio was never tuned and lost nothing. The
  time at a priority channel does not count, and of a channel that is wider than what the
  radio hears only the part that it does hear.

Unless `heard_share` is 1, a signal can have come and gone without a trace. The console says
so, and never calls such a scan continuous.

Measured with a simulated radio, all processes on one machine, 7 MHz to search and
0.1 seconds for each place:

| Sample rate | Tunings in a round | Round | Heard |
| --- | --- | --- | --- |
| 2,400,000 | 4 | 0.65 s | 16 % |
| 1,000,000 | 9 | 1.45 s | 7 % |

## 2. What is scanned

A [scan profile](API_REFERENCE.md#7-bookmarks-band-plans-and-scan-profiles) says it. There
are three modes:

| Mode | Goes through | A signal is |
| --- | --- | --- |
| `activity` | ranges | anywhere in them. `bandwidth_hz` says about how wide one is; what lies closer together is one signal |
| `range` | ranges, in steps of `step_hz` | in one of the channels |
| `bookmarks` | saved frequencies | in one of them |

A channel is as wide as its `bandwidth_hz`, and lies where its mode has it: above its
frequency with `usb`, below it with `lsb`, and around it otherwise. Two channels that take
the same band are one.

Channels are not tuned to one after the other. All that fit into what the radio hears are
judged at the same time, so the scanner tunes as seldom as it can. The outer tenth on both
sides of the band is not used, because there the filters of the radio make it deaf.

`lockouts` are passed over. Those of a running scan are added with the action `lock_out`,
and last until the scan ends; the profile is not changed. A channel is passed over if a
lockout reaches into it, and what a search has found if a lockout reaches into the inner
half of its width. A `priority` channel is looked at again after `every_s` seconds, also
while the scan stays with another signal.

A profile has at most 100,000 channels in all its ranges, and a scan at most 20,000 tunings.

A scan works with the profile and the bookmarks as they were when it was started.

### Ready-made profiles

The page **Scanner** offers what a radio is mostly wanted for, with the frequencies of the
United Kingdom. None starts by itself. **Use** opens a new profile that is filled in already.

| For | Through | How |
| --- | --- | --- |
| FM stations | 87.5 to 108 MHz | 11 tunings; 5 seconds with each station |
| Weather stations and sensors | 433.92 or 868.3 MHz | the [decoder](DECODER_PLUGINS.md) `rtl433`, without moving |
| Weather balloons and satellites | 137 to 138 and 401 to 406 MHz | 4 tunings; that something is heard, and nothing decoded |
| Aircraft | 1090 MHz | the decoder `adsb`, without moving |
| Remote controls and sensors | 433.05 to 434.79 MHz, and another one for 868 to 869.7 MHz | 1 tuning each, so short signals are heard too |
| Everything | 25 to 1,700 MHz | 873 tunings; an overview, in which most short signals are missed |

The tunings are those of an RTL-SDR stick at 2.4 million samples a second. One radio does one
of these at a time. While a scan goes on, its card says where it is, how much it hears at once,
and how much of everything it has heard; the page **Receivers** says from where to where each
radio hears at this moment.

## 3. What counts as a signal

**The bar.** A signal is what is `above_noise_db` above the noise in one point of the
spectrum, or reaches `fixed_dbfs` with all of its power together, which is the level that is
told of a signal. It is over when it falls `hysteresis_db` below that. Whatever a profile
wants, the bar stays so high above the noise that the noise alone reaches it once in a
thousand million points, and that it keeps a signal alive that is over in one case of a
thousand at most.

**The noise** is measured anew in each line of the spectrum, from its quietest quarter. Only
where one signal can fill all that the radio hears can that be the signal itself. There the
noise rises no faster than with the time `noise_time_s`.

**One signal or two.** Two hills are two signals if there is a valley of 6 dB between them,
and more where the line is noisy. The slope of a strong station in the channel beside it is
no signal there, and neither is the edge of a wide one. Where channels overlap, a station is
heard in several of them: it is noted once, in the one that is nearest to its middle.

**What a radio makes by itself.** Many radios have a line of their own in the middle of the
band. So the middle is put between two channels where that is possible. If something is
there all the same, the radio is tuned a sixteenth of its sample rate aside: what is still
at the same frequency is real. What is not is not reported, and is looked at again after
one round, two, four and at most 64, or at once if it becomes 6 dB louder.

**What a strong signal leaves beside itself.** A remote control that switches hard is seen
far round its frequency. Whatever is more than 30 dB weaker than a neighbour, and more yet
the farther away, is taken for that; from 12 dB on if the same is seen on the other side of
the neighbour.

One kind of false signal is left. If the gain is so low that the noise is smaller than the
smallest step of the radio's converter, a strong station makes thin lines elsewhere, with
eight bits about 60 dB weaker than itself. The scanner cannot tell them from signals. More
gain ends that: it is enough when the noise of the spectrum rises with it.

`narrowest_hz` leaves out everything narrower than that, for places where radios or
computers make many thin lines. It also leaves out stations whose carrier is silent for a
moment.

## 4. How long it stays

| `resume` | The scan goes on |
| --- | --- |
| `silence` | when the signal has been away for `resume_after_s` seconds |
| `time` | after `resume_after_s` seconds. With 0 it notes the signal and does not stay at all |
| `person` | when somebody says so, with the action `resume` or `skip` |

`hold_limit_s` ends a stay in any case, by the clock of the scanner. A signal that has had
its time does not hold the scan again before it has been away. A priority channel in which
the signal itself lies is not visited during the stay, because it is heard already.

**Listening along.** While a scan stays with a signal, `channel` of the scan says how that
is heard: frequency, mode, width and squelch, ready for the message `listen` of
[the stream](API_REFERENCE.md#listening). Whether it may be heard is decided there, like for
every other channel. The squelch lies above the noise that the scan has measured: by 6 dB,
or by half of what the signal has, if that is less, but by 3 dB at least. So it is silent
as soon as the station has stopped, and not only when the scan goes on. A signal that is
weaker than the noise in its channel can be found, and then nothing is heard of it. In channels and bookmarks the frequency is
theirs. In a search it is worked out from the middle of the signal, which for a sideband is
a guess: speech there can sound too high or too low.

With a simulated radio on one machine a page heard a station between 0.6 and 1.2 seconds
after it had begun to send, by the number of tunings in a round. The first moment of a
transmission is lost.

`settle_s` is a wait after every tuning, on top of what the driver waits. `measure_s` is how
long a place is listened to before it counts as empty.

## 5. States

| State | Meaning |
| --- | --- |
| `idle` | Started, and not begun yet |
| `loading_profile` | The places to tune to are worked out |
| `acquiring_receiver` | It waits for the radio, and `reason` says why |
| `tuning`, `settling`, `measuring` | At work |
| `signal_detected`, `holding` | There is a signal, and the scan stays with it: `event_id` and `channel` |
| `resuming` | It leaves the signal, or goes on after a break |
| `completed` | Over: one round without `repeat`, or `stopped` |
| `failed` | It cannot go on, and `reason` says why |

A pause is `holding` with the reason `paused`. The radio stays reserved for it. Reasons are
the [error codes](DATA_SCHEMAS.md#6-error-codes) and these:

| `reason` | Meaning |
| --- | --- |
| `taken_by_person` | A person has the radio. The scan goes on when it is free again |
| `taken_by_decoder` | A decoder has the radio. The scan goes on when it is free again |
| `paused` | Somebody has paused the scan |
| `stopped` | Somebody has stopped the scan |
| `priority` | A priority channel is looked at |
| `no_scanner` | The scanner does not run. The scan goes on when it does |

## 6. Who comes first

A person always comes before a scan. Whoever reserves the radio has it at once, within
milliseconds on one machine, and what the scan still wanted from it is not done any more.
The scan says `taken_by_person` and touches nothing. Two seconds after the radio was given
back it goes on where it was. A scan never takes a radio from a person or a decoder.

| What stops | What happens to the scan |
| --- | --- |
| The page or the browser | nothing |
| `scanner` | It waits with the reason `no_scanner`, and goes on by itself |
| `controller` | It goes on when the controller is back. How it stood is stored once a minute, so it can begin up to a minute behind. A pause, a stop and a lockout are on the disk before they are confirmed |
| The radio is pulled out or switched off | It waits: `radio_lost`, `not_enabled` and others |
| The radio is forgotten | It ends with `not_found` |

If the radio fails, it is asked for again after one second, then after two, four and at most
thirty. If the radio cannot do what the profile wants, the scan ends with `failed`.

## 7. What is noted

A [signal event](DATA_SCHEMAS.md#2-records) has the first and the last moment, frequency and
width, the highest and the mean level and the noise in the same band. A signal that began
before the scan came has `cut_start`, and one that goes on when the scan leaves `cut_end`: it
lasted for longer than is written there. `heard_s` is the time for which somebody listened
to it.

Between two visits of the same place a signal can have been away. The scan cannot know that,
and counts it as one signal if it is there again at the next visit. If there is none, the
signal ends with `cut_end`: after a minute, or after two rounds if they take longer, and
after ten seconds when the scan has no radio or is paused. Nothing goes on that nobody
listens to.

Signals are written once a second into a database of their own, `history.db`. They are kept
for `history_days`, 30 days at the start, and 250,000 at the most. What is older is removed
once an hour, by the time when the platform noted it, and overwritten in the file and in its
log. They are **not in a backup**, because a busy band would make every backup large. If
that file is damaged, the controller does not start and says so in its log. Move the file
away, and a new one is made; accounts, profiles and the list of scans are in the other file
and stay.

`GET /events` reads them, by radio, scan, time and frequency.

A scan that was started with `record` also records the sound of each signal that it stays with,
one recording for one signal. That needs what every [recording](OPERATIONS.md#1-recordings)
needs, for the person who has started the scan: if they may not use radios any more, the scan
goes on and records nothing. `recording_id` of the event leads to the file.

## 8. How well it finds

Measured with made signals, by a test that runs with the others:

| What was asked | Result |
| --- | --- |
| Signals 3 dB or more above the bar are found | at least 99 of 100 |
| False signals in 10,000 lines of noise alone | none |
| Frequency | within one point of the spectrum |
| Begin and end | within one line of the spectrum |

Known limits:

- Two equally strong stations at the same distance on both sides of one that is much
  stronger are taken for its traces.
- A radio that cannot be tuned aside, because the place is at the end of its range, is not
  believed about its middle.
- The shorter the time for a place, the higher the bar must be, because there is more
  chance in the noise.
- A signal that fills more than three quarters of all that the radio hears is taken for
  noise in the end. It is noted, and said to be over after about `noise_time_s`.
- Where channels overlap, two stations that are nearer to each other than about half the
  width of a channel are noted as one. Where they lie side by side, a station that fills a
  good part of two is noted in both.
- The times of a signal are those of the machine with the radio. If somebody sets its clock,
  all signals end there with `cut_end`, and the round begins anew. If the clock of the
  platform itself is set back by more than a day, start the platform again: until then
  signals are not stored, because their ids would be from the future.
