# Data schemas

The classes in `sdr/cookie_jar_sdr/contracts/` are the single source. The files in
`docs/sdr/schemas/` are made from them by `scripts/export_sdr_schemas.py`, and CI
fails when they differ
([ADR-0052](../architecture/decisions/0052-define-the-records-of-the-radio-platform-once.md)).

```bash
python scripts/export_sdr_schemas.py            # write the files
python scripts/export_sdr_schemas.py --check    # compare only
```

!!! info "These are drafts until the first release that contains a program"
    Nothing reads them yet. The stream frame in particular may change after the
    first run with a real stick.

## 1. Rules

- Every record has its version in `v`. A reader refuses a newer version with
  `newer_schema`.
- Within a version, fields are only added, and always with a default. A record inside
  a record has its own version.
- Between services an unknown field is ignored, so the server can be updated before
  the nodes. The public interface refuses unknown fields.
- A set of values that will grow, such as drivers and decoders, is a plain word and
  not a closed list.
- Frequencies are whole hertz (`_hz`) and sample rates samples a second (`_sps`).
  Whole numbers are written without a decimal point: `100000000.0` is refused,
  although JSON Schema alone would take it.
- Times are UTC and are written with a `Z`, so that texts sort as times do.
- Levels are decibels below full scale (`_dbfs`) and are **not** dBm: they are
  never compared with the signal strength in the app.
- Rules between two fields are in the classes only, because the schema cannot say
  them: a session has an end exactly when it has ended, and a job cannot hold a radio
  with the rights of a person.
- A refusal names the field and never repeats the value.

## 2. Records

| Schema | What it is |
| --- | --- |
| `sdr-node` | A machine that has radios |
| `sdr-device` | One physical radio, with the drivers that can open it |
| `device-capabilities` | What the radio offers on the connection it has now |
| `device-status` | How the radio is at this moment; the status message of a stream |
| `receiver-configuration` | Frequency, rate, gain and correction. How a spectrum is computed is not in it, because each watcher chooses that |
| `receiver-session` | One period of work, from open to close |
| `receiver-lease` | Who holds the radio, why, and until when |
| `scan-profile` | What to scan and how |
| `scan-job` | One run of a profile, with its state and the reason for it |
| `frequency-bookmark` | A frequency with the settings to hear it |
| `band-plan` | Who uses which band, with source and licence of the data |
| `signal-event` | A signal, from its first to its last moment |
| `decoder-instance` | One decoder at work on one radio |
| `decoder-result` | One thing that a decoder understood |
| `recording` | A recording, where it came from and when it is deleted |
| `audit-event` | Who did what to what, and how it ended |

The seventeenth format is the [stream frame](#4-stream-frame), which is binary.

An id is a prefix that names the kind and 26 characters. Ids of things that stay are
random; ids of things that happen sort by time.

## 3. Capabilities

A radio can deliver in three ways, and some radios have more than one:

| `delivery` | What arrives |
| --- | --- |
| `stream` | Samples without gaps, for as long as wanted |
| `burst` | Separate blocks of samples, with nothing between them |
| `spectrum` | Finished spectra. There is nothing to listen to or decode |

Two more facts are kept apart, because they are easily mixed up:

- `continuous_capture`: the radio **listens** without a break.
- `complete`: everything it hears **goes into** what it delivers.

An ESP32-C6 on native USB listens without a break and puts a few percent of what it
hears into spectra. So it has the first and not the second.

A delivery can be there more than once, with other rates or sizes. The platform takes
the one that has the wanted rate without loss.

`retune_boundary` says how sure it is which sample is the first one after a change of
frequency. `lock_report` is `unknown` for every radio known so far.

[HARDWARE_SUPPORT.md](HARDWARE_SUPPORT.md) has the known radios, and
`docs/sdr/schemas/examples/` a record of each.

## 4. Stream frame

Version 1. One header of 96 bytes, little-endian, and the data. The same table for
programs is `docs/sdr/schemas/stream-frame.v1.json`.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 0 | ascii | `magic` | `CJSF` |
| 4 | uint8 | `version` | 1 |
| 5 | uint8 | `kind` | 1 spectrum, 2 audio |
| 6 | uint16 | `header_bytes` | Where the data begins. A reader skips what a later release adds |
| 8 | uint32 | `subscription` | Which of the reader's subscriptions this belongs to |
| 12 | uint32 | `sequence` | Counts up by one for each subscription. A missing number is a missing frame |
| 16 | uint64 | `time_us` | Time of the first sample, microseconds since 1970, UTC |
| 24 | uint64 | `frequency_hz` | Middle of the spectrum, or the frequency listened to |
| 32 | uint32 | `run` | Changes each time the radio is opened |
| 36 | uint32 | `revision` | The configuration in force for every sample of the frame |
| 40 | uint32 | `interval_us` | The time that the frame stands for |
| 44 | uint32 | `lost_samples` | Samples of that time known to be missing |
| 48 | uint32 | `flags` | 1 gap, 2 overload, 4 uncalibrated, 8 simulated, 16 squelched |
| 52 | float32 | `analysed` | Share of the samples that went into the frame, 0 to 1 |

A spectrum goes on with these, and its data is one byte for each point:
level in dBFS = `floor_dbfs` + `step_db` × byte.

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 56 | uint32 | `span_hz` | Width of the whole spectrum |
| 60 | uint32 | `points` | Number of points, at most 65,536 are used |
| 64 | float32 | `floor_dbfs` | Level of byte value 0 |
| 68 | float32 | `step_db` | Decibels for each step |
| 72 | float32 | `noise_dbfs` | Estimated noise floor |
| 76 | float32 | `point_width_hz` | Bandwidth of noise that one point collects |
| 80 | uint8 | `encoding` | 0 |

Audio goes on with these, and its data is signed 16-bit samples:

| Offset | Type | Field | Meaning |
| --- | --- | --- | --- |
| 56 | uint32 | `rate_sps` | Sample rate |
| 60 | uint32 | `samples` | Samples of each channel |
| 64 | float32 | `level_dbfs` | Level of the radio signal, not of the sound |
| 68 | uint8 | `channels` | 1 or 2 |
| 69 | uint8 | `encoding` | 1 |

What the tables cannot say:

- **Points** go from the lowest frequency to the highest. Point `i` is at
  `frequency_hz + (i - points / 2) * span_hz / points`. Many libraries and the ESP32
  give the middle first; whoever fills a frame puts them in order.
- **Two channels** are interleaved, the left one first.
- After `sequence` 4294967295 follows 0.
- `header_bytes` is a multiple of 8, so that a browser can read the samples in place.
- `time_us` and `frequency_hz` stay below 2 to the power of 53, so they are exact as
  a number in JavaScript.
- The rest of the header is zero.

There is no frame for raw samples, on purpose.

## 5. Error codes

A code is a short word of `a` to `z` and `_`. It is never renamed, removed or given
another meaning. The list is `docs/sdr/schemas/error-codes.v1.txt`.

| Code | Meaning |
| --- | --- |
| `bad_frame` | A stream frame is damaged or not of this protocol |
| `bad_record` | A record does not match its schema |
| `newer_schema` | The record was written by a newer version and is not read |
| `not_offered` | This radio does not offer the operation |
| `out_of_range` | The value is outside what this radio offers |
