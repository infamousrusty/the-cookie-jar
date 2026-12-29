# Signal processing

The service `dsp` makes spectra and sound out of samples. It runs on the machine that has the
radio, because [samples never leave that machine](ARCHITECTURE.md#6-raw-samples-stay-beside-the-radio).

!!! info "Status: spectrum, noise floor, strongest signals, channels and sound"
    These work and are tested with made signals. Levels are relative to full scale and
    not calibrated, and no real stick has been measured or heard.

## 1. The way of a sample

1. **The agent** passes on each block of samples with its time, and says what was lost
   before it. When the radio is set differently, it says so in between.
2. **Conversion.** Each pair of numbers becomes one complex number. The largest number of
   the format is 1.0, which is 0 dBFS. The formats are `cu8`, `cs8`, `cs16` and `cf32`.
3. **Level.** Once a second: the mean power of everything heard. It begins anew when the
   radio is set differently.
4. **Spectrum**, for each view that somebody wants to see. Section 2.
5. **Noise floor and signals** in each line. Section 4.
6. **Channels**, for whatever needs one frequency and not the whole band. Section 5.
7. **Sound**, for each channel that somebody listens to. Section 6.

Each open radio has a thread of its own. It never waits for whoever watches.

A change of frequency, rate or correction begins everything anew. So no line mixes samples
from before and after it, and each frame carries the number of the settings that hold for
all of it.

## 2. The spectrum

A view is chosen by the page, and changes nothing for another page or at the radio:

| Setting | Choice | At the start |
| --- | --- | --- |
| `size` | 256 to 65,536 points, doubling | 4,096 |
| `window` | five, see below | `blackman_harris` |
| `averaging_s` | 0 to 30 seconds | 0, none |
| `settle_s` | 0 to 5 seconds that are left out after each change of the radio | 0 |
| `frames_per_s` | 1 to 50 lines a second | 25 |
| `peaks` | the place of up to 20 signals | 0, none |

**Every sample counts.** The stream is cut into pieces of `size` samples, and a line is the
mean power of all pieces since the line before. At 2.4 million samples a second and 1,024
points that is the mean of 94 pieces. Many programs show only one piece for each line, and
miss 98 percent of the time. If a line is shorter than one piece, the pieces overlap.

**Short signals.** A signal that lasts as long as a piece is in a line whenever it comes,
and at worst 3 dB weaker than at the best moment. The shorter it is, the weaker it can be:
where two pieces meet, a window lets little through. So choose a small size for short
bursts. At 2.4 million samples a second a piece of 1,024 points lasts 0.4 milliseconds,
and one of 65,536 points 27.

**On a slow machine** pieces are left out. If the thread is busy for more than three
quarters of the time, it does less, first of all for the view that takes the most: every
second piece, then three of four, and so on, up to 63 of 64. A view that takes little goes
on as it is. If that is less than one piece for each line, there are fewer lines. The
thread takes up more again when it is idle for more than 70 percent. `analysed` in the
frame says which share of the samples went into the line. Sound cannot leave out anything. If
the channels alone are more than the machine can do, samples are lost, and the frames of all
of them say how many.

**Samples that were lost** are never bridged. No piece reaches over a hole, `lost_samples`
counts them, and the flag `gap` is set. That is so for losses that somebody has noticed:
the agent, or a library that reports them. A stick that is too slow for the wanted rate
says nothing. Then the only sign is `missing_samples`, which the agent works out from the
clock for the [status of the radio](API_REFERENCE.md#4-using-a-radio).

**Correction.** The crystal of a stick is off by some parts in a million (ppm).
What the driver can correct is corrected in the radio. For the rest the frame says where
the spectrum really is, so a correction works with every radio, and to a fraction of
1 ppm. The width of the spectrum is corrected as well, because the clock that is off
is the one that samples.

## 3. Windows

A window decides what a carrier looks like. Without one, a strong station leaves traces
over the whole band that hide the weak ones.

| Window | Level too low by, at most | Noise in one point | Traces of a carrier | From |
| --- | --- | --- | --- | --- |
| `blackman_harris` | 0.8 dB | 2.0 points | 92 dB below | 4 points |
| `hann` | 1.4 dB | 1.5 points | 31 dB below | 2 points |
| `hamming` | 1.8 dB | 1.4 points | 43 dB below | 2 points |
| `flat_top` | 0.0 dB | 3.8 points | 93 dB below | 5 points |
| `rectangular` | 3.9 dB | 1.0 points | 13 dB below | 1 point |

- *Level too low*: a carrier exactly between two points is lower in the picture than it is.
  The levels in the list of signals do not have this error.
- *Noise in one point*: how many points wide the noise is that one point collects. The
  level of noise in the picture depends on it and on the size. With twice as many points
  the noise is 3 dB lower and a carrier stays where it is. `point_width_hz` in the frame is
  this width in hertz.

Use `blackman_harris` to find signals, and `flat_top` to read the level of one.

## 4. Noise floor and signals

**The noise floor** is the mean power of the noise in one point. It is worked out from the
lowest quarter of the points, so it holds in a band with many signals. How far the lowest
quarter lies below the mean depends on how much was averaged, and that is taken into
account. The level is the same with one line a second and with fifty.

**A signal** is what stands so far above the noise that noise alone gets there once in 3.5
million points. For each one there is:

- `frequency_hz`: the middle of its power, more exact than one point.
- `level_dbfs`: its whole power without the noise, and not only that of the highest point.
- `width_hz`: the band that holds 99 percent of its power, as in Recommendation ITU-R
  SM.328.
- `at_centre`: it lies exactly where the radio is tuned to. Many radios make a signal of
  their own there. To know, tune the radio a little aside: a real signal stays.

What could be the trace of a stronger signal, by the table above, is left out. So a weak
signal close to a strong one may be missing from the list, and is still in the picture.

## 5. Channels

Whoever wants to hear, decode or judge one frequency gets a channel cut out of the band.
The band is transformed once, 67 times in a second, however many channels there are.
A channel is the part of that round its frequency, times its filter, and transformed back
(overlap-save).

| | |
| --- | --- |
| Width | passes without loss, by choice |
| Edge | about 1 kHz on either side, then nothing passes |
| What is beside it | at least 80 dB down |
| Level and frequency of what passes | within 0.01 dB; the frequency is exact |
| Rate | a multiple of 200 samples a second, 48,000 for sound. Nothing is resampled |
| Delay | 20 ms |

A hole of up to a second is silence, so that sound keeps its time. Nothing is worked out for
it, or a machine that is too slow would become slower with everything that it loses. A filter
rings for 5 ms after the last sample before the hole, and of a strong station that is heard in
every channel. That is taken out as well, and so are the first 5 ms of all.

The filter of a channel is worked out at four times the rate of the channel and not at that
of the radio. The difference is more than 95 dB down, and turning the knob takes less than a
millisecond at any rate.

## 6. Sound

Whoever listens has a channel, a mode and a squelch of their own. Several can listen to
different channels of one radio at the same time, as long as those lie in what it hears.
[Who may listen to what](API_REFERENCE.md#listening) is decided before.

| Mode | For | Sound | Clear of noise and distortion by | Later by |
| --- | --- | --- | --- | --- |
| `am` | aircraft, medium and short wave | 60 Hz to half the width | 35 dB | 37 ms |
| `nfm` | two-way radio | 300 to 3,400 Hz | 36 to 55 dB | 14 ms |
| `wfm` | broadcasting | up to 15 kHz, one channel | 53 to 77 dB | 0.7 ms |
| `usb`, `lsb` | speech on one sideband | from 150 Hz to the width | 40 dB | 29 ms |
| `cw` | Morse | a tone of 700 Hz | 40 dB | 29 ms |

- *Clear of noise and distortion* (SINAD) was measured with one tone, 40 dB above the noise
  in the channel. The carrier of `am` was modulated with 60 percent. In `nfm` and `wfm` the
  lowest figure is that of the highest tones.
- *Later by* is what the mode adds to the 20 ms of the channel.
- The other sideband is at least 60 dB down, and at least 78 dB in the measurements.
- **Loudness.** `am`, `usb`, `lsb` and `cw` make weak and strong stations about equally
  loud. The gain falls before something loud is heard, and not after it. Whoever goes to
  another station gets a new gain, so a weak one is heard at once after a strong one. The
  loudness of `nfm` and `wfm` is in the signal itself: their deviation. For `nfm` the width
  says how much of that is full: half of it less 3 kHz, and 2.5 kHz at least.
- **Noise** alone would be three times as loud in `nfm` as speech, and is lowered to about
  as loud. It is told from a carrier by its strength, which is never steady. A station that
  is 12 dB above the noise in its channel is not lowered.
- **High tones** are lifted by the sender of `nfm` and `wfm`, and taken back here: by 6 dB
  for each octave in two-way radio, and with 50 µs for broadcasting, as in Europe. In
  America it is 75 µs, so high tones are a little too loud there.
- Stereo, the text of a station (RDS) and digital speech are not decoded.

**The width** can be up to about 46 kHz for `am`, `nfm` and `cw`, 21 kHz for a sideband and
238 kHz for `wfm`. For `am` and a sideband 500 Hz is the least. A radio has to be at least as fast as the channel
needs: 240,000 samples a second for a broadcasting station of 200 kHz.

**The squelch** compares the power of everything in the channel, noise included, with
`squelch_dbfs`. It opens with the first piece of 15 ms that is stronger, and closes when the
channel is 2 dB below that: after 60 ms, or after one second for a sideband and Morse,
where every pause between two words is silent. In the 60 ms in which nobody can know whether
the station has gone, what is heard is lowered to a quarter. A narrow channel is averaged for longer,
because its noise moves more. The piece in which it opens is faded in and the one in which it
closes faded out, so there is no crack. Silence is sent as well, with the flag `squelched`
and the level, so that everybody sees how far the channel is from opening.

**Frames.** Four pieces of 15 ms go into one [frame](DATA_SCHEMAS.md#4-stream-frame): 16-bit
samples, 12,000 a second for `nfm`, and 12,000, 24,000 or 48,000 for the others, by the width.
That is between 25 and 98 KB a second for each listener. A frame says what was lost, so
nobody takes a hole for silence.

**How late it is.** The beginning of a frame is between 70 and 110 ms old when it comes to a
page on the same machine, 60 ms of that being the frame itself. The console keeps 0.2
seconds ahead, so that a piece that comes late does not interrupt the sound. Together that
is about 0.3 seconds, and what the loudspeaker takes. The clock of a radio and that of a
sound card are never quite the same, so the console plays a trace faster or slower, by half
a percent at the most.

If the radio is tuned so that the channel lies outside of what it hears, there is no sound,
and the listener is told why. When the channel is back, the sound goes on by itself.

## 7. How it gets to the page

Spectrum and sound go from `dsp` to the controller, and from there to each page over
[`/stream`](API_REFERENCE.md#6-the-stream). If two pages want the same view or the same
channel of a radio, it is worked out and sent once.

Nothing waits for a slow reader. On each part of the way only the newest frame of a view is
kept, and only the newest list of signals. Of the sound half a second is kept on the way
from a machine, and one second on the way to a page: what is older is thrown away, and the
numbers of the frames say so. A page says when it has drawn a frame. If half a
second of frames, and at least two, are not drawn yet, it gets no more until it has caught
up, and then goes on with the present.

| Who is slow | What happens | Where it is seen |
| --- | --- | --- |
| The machine with the radio | Pieces of the spectrum are left out, and at last samples are lost | `analysed` and `lost_samples` in the frame, `load` of the radio |
| The line from another machine | Frames are left out | `skipped_frames` of the radio |
| The page | Frames are left out for this page only | the numbers of its frames |

## 8. What it takes

Measured by `python -m cookie_jar_sdr.dsp.measure` with 2.4 million samples a second, on an
Intel Xeon with 2.1 GHz and four cores. The figures are shares of one core.

| | The rest of the machine is idle | Four other programs transform as well |
| --- | --- | --- |
| Conversion | 0.2 % | 0.3 % |
| Spectrum, 1,024 points, 25 lines a second | 3.7 % | 3.8 % |
| Spectrum, 4,096 points, 25 lines a second | 3.9 % | 4.0 % |
| Spectrum, 65,536 points, 25 lines a second | 6.4 % | 6.4 % |
| The band for all channels | 5.3 % | 5.4 % |
| Each channel of 12.5 kHz | 0.3 % | 0.3 % |
| Each one who listens to two-way radio, a sideband or `am` | 0.5 to 0.6 % | 0.5 to 0.6 % |
| Each one who listens to a broadcasting station | 1.6 % | 1.6 % |
| **One radio in one console**, all of it: reading, 4,096 points, noise, signals and frames | **7.4 %** | **8.1 %** |
| The same, and somebody listens to a broadcasting station | 15.2 % | 16.1 % |

On a server that is shared with others the same work has taken almost twice as long at
times. CI fails if the line in bold is above 15 percent. Views of the same size, window and
rate of lines share the work, and each other one costs about as much as the first. The first
listener costs the most, because the band is transformed for all of them together. The
figures for ARM64 are outstanding: CI measures them on a server with that kind of
processor, and nobody has measured a Raspberry Pi yet.

Memory: the container takes 35 MB, and up to 15 MB more for each open radio with many large
views. Its limit is 256 MB.

NumPy does the work. Two settings matter: `OPENBLAS_NUM_THREADS=1`, because the threads that
it starts otherwise are never used, and the one in `dsp/memory.py`, without which a long
transform takes up to three times as long.
