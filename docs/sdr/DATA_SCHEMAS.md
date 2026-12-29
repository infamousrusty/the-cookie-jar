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
| `decoder-kind` | A decoder that the platform has, and what it may tell |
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
frequency. `lock_report` says whether it can be known that the tuner holds the frequency.
It is `reported` for a stick with an R820T or R828D tuner under the driver `rtlsdr`, and
`unknown` for every other radio so far.

`chip` is the tuner as the driver read it. `full_scale` of a delivery is the number that
means 0 dBFS, if that is not the largest one of the format: a converter with 12 bits may
deliver its numbers in 16.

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
| 56 | uint32 | `rate_sps` | Sample rate, 8,000 to 50,000 |
| 60 | uint32 | `samples` | Samples of each channel |
| 64 | float32 | `level_dbfs` | Level of the radio signal, not of the sound |
| 68 | uint8 | `channels` | 1 or 2 |
| 69 | uint8 | `encoding` | 1 |

What the tables cannot say:

- **Points** go from the lowest frequency to the highest. Point `i` is at
  `frequency_hz + (i - points / 2) * span_hz / points`. Many libraries and the ESP32
  give the middle first; whoever fills a frame puts them in order.
- **Two channels** are interleaved, the left one first. The platform sends one so far, and
  the console plays one.
- **A frame of sound** lasts a quarter of a second at most.
- **Sound that is squelched** is sent as silence with the flag `squelched`, and its level is
  that of the channel.
- After `sequence` 4294967295 follows 0.
- `header_bytes` is a multiple of 8, so that a browser can read the samples in place.
- `time_us` and `frequency_hz` stay below 2 to the power of 53, so they are exact as
  a number in JavaScript.
- The rest of the header is zero.

There is no frame for raw samples, on purpose.

## 5. Requests and answers

The records that go through the public interface alone, such as an account or a
token, have no version of their own. The version of the interface is in its path.
They are in [openapi.v1.json](schemas/openapi.v1.json), and the
[API reference](API_REFERENCE.md) explains them. The messages of a stream, besides its
frames, are in [stream-messages.v1.schema.json](schemas/stream-messages.v1.schema.json), and
what a broker is told is in
[mqtt-messages.v1.schema.json](schemas/mqtt-messages.v1.schema.json).

## 6. Error codes

A code is a short word of `a` to `z` and `_`. It is never renamed, removed or given
another meaning. The list is `docs/sdr/schemas/error-codes.v1.txt`.

| Code | Meaning |
| --- | --- |
| `bad_frame` | A stream frame is damaged or not of this protocol |
| `bad_record` | A record does not match its schema |
| `newer_schema` | The record was written by a newer version and is not read |
| `not_offered` | This radio does not offer the operation |
| `out_of_range` | The value is outside what this radio offers |
| `not_signed_in` | There is no valid sign-in or token |
| `sign_in_failed` | The name or the password is wrong |
| `too_many_attempts` | Too many attempts. Try again later |
| `not_allowed` | The role does not allow this |
| `password_needed` | The password must be given again before this |
| `foreign_request` | The request came from a page of another site |
| `weak_password` | The password is too short or too easy to guess |
| `not_found` | There is no such object |
| `name_taken` | Another object has this name |
| `last_administrator` | At least one administrator must remain |
| `too_many` | The limit for this kind of object is reached |
| `too_large` | The request is too large |
| `too_many_requests` | Too many requests. Try again later |
| `unavailable` | The service is not ready |
| `internal_error` | The service failed. Its log says why |
| `in_use` | Somebody else has this radio |
| `no_lease` | The radio must be reserved before this |
| `not_enabled` | The radio is not in service |
| `not_running` | The radio is not open |
| `changed_meanwhile` | This has been changed since it was read. Read it again |
| `node_offline` | The machine with this radio is not connected |
| `node_not_admitted` | An administrator has not let this machine in |
| `join_refused` | The code to join is wrong, used or too old |
| `no_answer` | The radio did not answer in time |
| `radio_lost` | The radio is gone |
| `radio_busy` | Another program has the radio open |
| `held_by_system` | A driver of the system has the radio, such as the one for television |
| `no_permission` | The service may not open the radio |
| `radio_failed` | The radio does not work. The log of the agent says why |
| `driver_missing` | A library of the driver is missing. The log of the agent says which |
| `driver_failed` | The driver has stopped, and is started again |
| `wrong_setting` | A setting of the driver is not understood |
| `interrupted` | The service was started again in the meantime |
| `not_renewed` | Nobody has renewed the reservation |
| `still_used` | Something else needs this. Remove it there first |
| `built_in` | This comes with the platform and stays as it is. A copy can be changed |
| `nothing_to_scan` | There is nothing to scan: no channel is left, or all are locked out |
| `notice_needed` | An administrator has to accept the notice about this first |
| `not_for_everyone` | The band plan does not say that this is meant for everyone |
| `storage_full` | There is no room for more recordings |
| `storage_failed` | The disk does not take or give the file. The log says why |
