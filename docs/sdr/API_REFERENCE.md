# API reference

!!! info "Status: accounts, machines, using a radio, its spectrum and sound, bookmarks, scans"
    These work and are tested, with radios that do not exist, and so do decoders and
    recordings. The [roadmap](DEVELOPMENT_ROADMAP.md) says what follows.

All paths are below `/api/v1`. The machine-readable form is
[openapi.v1.json](schemas/openapi.v1.json). It, the routes, the checks of the rights
and the table on this page all come from one table in
`sdr/cookie_jar_sdr/interface/operations.py`, or are compared with it by a test.

## 1. Who is asking

**A person** signs in with `POST /login` and gets a cookie. It ends after a day
without use, or after 30 days, or with the password. A request that changes something
must come from a page of the console itself: the browser's `Sec-Fetch-Site` has to
be `same-origin`, or, where a browser does not send it, `Origin` has to name the host.

**A program** uses a token in a header:

```bash
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8460/api/v1/me
```

An administrator makes tokens. A token has a role and a last day, a year away at most,
and never has more rights than the person who made it has today. Its secret is shown
once.

**Password again** means that the password must have been given within the last five
minutes: at the sign-in, or with `POST /me/proof`. No token can do these things.

| Role | May |
| --- | --- |
| viewer | look |
| operator | also use the radios |
| administrator | also manage accounts, tokens and settings, and read the audit log |

**In The Cookie Jar app** Home Assistant has signed people in already, and the app passes on
who they are ([how](IN_THE_APP.md#8-how-it-is-built)). There everybody who gets through is an
administrator. The operations for sign-in, passwords, accounts and tokens do
not exist there, machines can join only while [the port for them](IN_THE_APP.md#3-radios-on-other-machines) is open, and `POST /me/confirmation` takes the place of the password: whoever sends it
says that they mean it, for the next five minutes.

## 2. Requests and answers

- Bodies are JSON with `Content-Type: application/json`, 64 KiB at most. A band plan may
  have 1 MiB and a file to import 8 MiB. Both are read only for whoever may send them, and
  each person sends one of them at a time. A field that is not known is refused, because it
  is a mistake of the program that sent it.
- An operation without a result answers with status 204 and no body.
- A refusal of an operation always has the same form. `code` never changes its meaning;
  the [list](DATA_SCHEMAS.md#6-error-codes) says what each one means. `detail` is for
  the person who writes the program. It names fields and never repeats what was sent.
  Only refusals have it: a status of 400 or more. In a record, `error` is a field.

```json
{"error": {"code": "weak_password", "detail": "shorter than 15 characters"}}
```

- `Retry-After` says after how many seconds another try makes sense.
- One address may send 60 requests at once and 20 a second after that. With IPv6 all
  addresses of one customer (a /64) count as one, here and for passwords.
- A body has to arrive within ten seconds.
- What is no HTTP at all is answered by the HTTP library in plain text.
- Ten failed passwords from one address within a quarter of an hour close the way for
  this address until the first of them is a quarter of an hour old.

## 3. Operations

| Request | What it does | Least role | Also |
| --- | --- | --- | --- |
| `GET /health` | Whether the platform works | everyone |  |
| `GET /metrics` | How the platform does, as numbers for Prometheus | viewer |  |
| `POST /login` | Sign in with name and password | everyone |  |
| `POST /logout` | End this sign-in | viewer | no token |
| `GET /me` | Who I am | viewer |  |
| `POST /me/proof` | Give the password again, for the next five minutes | viewer | no token |
| `POST /me/password` | Change my password. All my other sign-ins end | viewer | no token |
| `GET /users` | All accounts | administrator |  |
| `POST /users` | Add an account | administrator | password again, no token |
| `PATCH /users/{user_id}` | Change role or password of an account, or shut it out. Its sign-ins end | administrator | password again, no token |
| `DELETE /users/{user_id}` | Remove an account with its tokens | administrator | password again, no token |
| `GET /tokens` | All tokens | administrator |  |
| `POST /tokens` | Add a token for a program. The secret is in this answer only | administrator | password again, no token |
| `DELETE /tokens/{token_id}` | Remove a token | administrator | password again, no token |
| `GET /audit` | The audit log, newest first | administrator |  |
| `GET /settings` | All settings | administrator |  |
| `PATCH /settings` | Change settings | administrator |  |
| `GET /nodes` | All machines with radios | viewer |  |
| `GET /drivers` | The drivers of the connected machines, and whether they work there | viewer |  |
| `PATCH /nodes/{node_id}` | Rename a machine, let it in or shut it out | administrator | password again, no token |
| `DELETE /nodes/{node_id}` | Forget a machine with its radios | administrator | password again, no token |
| `POST /enrolments` | Make the text by which a new machine joins, once and within 15 minutes | administrator | password again, no token |
| `POST /node/join` | For a new machine: give the code and get a key | everyone |  |
| `GET /devices` | All radios | viewer |  |
| `GET /devices/{device_id}` | One radio | viewer |  |
| `PATCH /devices/{device_id}` | Name a radio, choose its driver, put it into service or take it out | administrator |  |
| `DELETE /devices/{device_id}` | Forget a radio that is not connected | administrator |  |
| `POST /devices/{device_id}/lease` | Reserve a radio for 30 seconds, or renew that | operator |  |
| `DELETE /devices/{device_id}/lease` | Give a radio back. It is closed | operator |  |
| `POST /devices/{device_id}/session` | Open a radio with these settings | operator |  |
| `DELETE /devices/{device_id}/session` | Close a radio and keep the reservation | operator |  |
| `PATCH /devices/{device_id}/configuration` | Change the settings of an open radio | operator |  |
| `GET /sessions` | Which radio was open and when, newest first | viewer |  |
| `GET /bookmarks` | All saved frequencies, the lowest first | viewer |  |
| `POST /bookmarks` | Save a frequency with the settings to hear it | operator |  |
| `PUT /bookmarks/{bookmark_id}` | Write a bookmark anew | operator |  |
| `DELETE /bookmarks/{bookmark_id}` | Forget a bookmark that no scan profile needs | operator |  |
| `GET /scan-profiles` | All scan profiles, by name | viewer |  |
| `POST /scan-profiles` | Save what to scan and how | operator |  |
| `PUT /scan-profiles/{profile_id}` | Write a scan profile anew | operator |  |
| `DELETE /scan-profiles/{profile_id}` | Forget a scan profile | operator |  |
| `GET /band-plans` | All band plans without their bands, and which one is in use | viewer |  |
| `GET /band-plans/{plan_id}` | One band plan with its bands | viewer |  |
| `POST /band-plans` | Add a band plan | administrator |  |
| `PUT /band-plans/{plan_id}` | Write a band plan anew | administrator |  |
| `DELETE /band-plans/{plan_id}` | Forget a band plan that is not in use | administrator |  |
| `POST /catalogue/import` | Take bookmarks, band plans and scan profiles from a file, all of it or nothing | operator |  |
| `GET /notices` | What has to be accepted before some things can be used, and by whom it was | administrator |  |
| `PUT /notices/{notice}` | Accept a notice for the whole platform | administrator | password again, no token |
| `DELETE /notices/{notice}` | Take back that a notice was accepted. What needs it ends at once | administrator |  |
| `GET /scan-jobs` | All scans, the newest first | viewer |  |
| `POST /scan-jobs` | Begin to scan as a scan profile says | operator |  |
| `GET /scan-jobs/{job_id}` | One scan | viewer |  |
| `POST /scan-jobs/{job_id}/action` | Pause a scan, let it go on, pass over something, or stop it | operator |  |
| `GET /events` | Which signals were heard, the newest first | viewer |  |
| `GET /recordings` | All recordings, the newest first, and how much room they take | viewer |  |
| `POST /recordings` | Record a channel of an open radio, where that is allowed | operator |  |
| `POST /recordings/{recording_id}/stop` | End a recording, and keep it | operator |  |
| `GET /recordings/{recording_id}/file` | The file of a recording that has ended: WAV, or a SigMF archive | operator |  |
| `DELETE /recordings/{recording_id}` | Delete a recording. An operator can delete their own | operator |  |
| `GET /decoder-kinds` | The decoders that this platform has, and what each of them may tell | viewer |  |
| `GET /decoders` | The decoders that were set up, and how they are | viewer |  |
| `POST /decoders` | Let a decoder work with a radio, whenever no person has it | administrator |  |
| `PATCH /decoders/{decoder_id}` | Change a decoder, stop it, or start it again | administrator |  |
| `DELETE /decoders/{decoder_id}` | Forget a decoder. What it has understood stays until it is too old | administrator |  |
| `GET /decoder-results` | What the decoders have understood, the newest first | viewer |  |

`GET /audit`, `GET /sessions`, `GET /scan-jobs`, `GET /recordings`, `GET /events` and
`GET /decoder-results` take `limit` (up to 500, for the last two 1,000) and `before`, the id
that the answer before gave as `next`. All but the first also take `device_id`.

`GET /metrics` answers with text and not with JSON, for
[Prometheus](OPERATIONS.md#2-numbers-for-prometheus).

Four connections are not in the table, because they are WebSockets. `GET /stream` is for
pages and programs, and has [a section of its own](#6-the-stream). `GET /node`,
`GET /node/media` and `GET /node/serial` are for another machine, and open with the key of that
machine only. The last one is for a [gateway with serial devices](../gateway/serial-messages.md).
Inside the app of Home Assistant it goes on to the app, which works with these devices. A
platform that runs by itself refuses it with `not_offered`.

## 4. Using a radio

1. **Put it into service.** A radio that was found does nothing until an administrator
   has sent `{"enabled": true}` for it. `{"driver": "soapy"}` chooses
   [another driver](DRIVER_ADAPTERS.md#3-choosing-a-driver) for the next time it is
   opened. A machine has 64 radios at most. When there is no more room, those that are
   gone and were never put into service are forgotten, the oldest first.
2. **Reserve it** with `POST …/lease`. The reservation lasts 30 seconds. Send the same
   again every ten seconds for as long as the radio is wanted; otherwise it is closed.
   With `{"renew": "l_…"}` and the `lease_id` of the answer it is only prolonged: if that
   reservation has ended, the answer is `no_lease`, and no new one is made.
3. **Open it** with `POST …/session` and its settings. The answer comes when the radio
   delivers, or says why it does not.
4. **Change it** with `PATCH …/configuration`. Send `run` and `revision` as they were
   in the settings that were read. If somebody has changed them since, the answer is
   `changed_meanwhile` and nothing happens.

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"centre_hz": 100000000, "sample_rate_sps": 1000000}' \
  http://127.0.0.1:8460/api/v1/devices/$RADIO/session
```

One radio has one holder. Another person gets `in_use`, with the name of the holder.
An administrator can take a radio away with `{"take_over": true}`. The radio goes on
running, and commands of the one before do nothing any more, also those that were on
their way. With the same request everybody can take their own radio from one page or
program to another. It gets another `lease_id`, so the first one notices.

A radio that is lost while it is open is `recovering`. The platform tries it again
after half a second, then less often, and every five seconds at the longest. It has the
same settings afterwards and another `run`. `reconnects` counts how often. Settings
that are sent in the meantime are refused, and the radio waits with those it had. If the
agent itself starts again, the session is `failed` with `interrupted`; open the radio
again then. A
radio that has said nothing for three seconds is `recovering` as well.

`dropped_samples` were thrown away and counted. `missing_samples` is an estimate: so
many came less than the clock says. A loss of less than a tenth of a second is not seen.

## 5. Machines with radios

The machine of the platform is there from the start. Another one joins like this:

1. An administrator sends `POST /enrolments` with a name and the address of the
   platform, as the other machine reaches it, and gets a text. It works once and for 15 minutes. It holds a secret, so it
   goes to the other machine on a safe way.
2. On the other machine, `sdrctl join` asks for the text. It checks the certificate of
   the platform before it sends the code (`POST /node/join`), and keeps a key in a file.
3. The administrator lets the machine in: `{"admitted": true}`.

On that machine `uplink` has the key and the network. It passes the connections of `dsp` on
and knows nothing of what is in them. [`sdr/compose.node.yaml`](https://github.com/infamousrusty/the-cookie-jar/blob/main/sdr/compose.node.yaml)
starts the three services that such a machine needs. On a gateway with serial devices the guard
of these calls `uplink` too, at a socket of its own (`SDR_SERIAL_SOCKET`), and reaches
`/node/serial` there and nothing else.

`{"admitted": false}` shuts a machine out at once and for good. Its radios are closed
and its key is worth nothing any more. To come back it joins again: remove the old
entry, move the old key file on that machine away, run `sdrctl join` with a new text,
and start `uplink` there again, because it reads the key at its start.

If the line breaks, the machine calls again by itself. Its radios play on for as long
as their reservation holds, half a minute at most. A line that carries nothing any more
without being closed is noticed after five to eight seconds.

## 6. The stream

`GET /stream` opens a WebSocket for everybody who may look, with the cookie of a page of
the console or with a token. It carries everything that changes by itself, so nobody has
to ask again and again. The messages are JSON, with the kind in `type`; their schema is
[stream-messages.v1.schema.json](schemas/stream-messages.v1.schema.json). Spectra and sound
come as [binary frames](DATA_SCHEMAS.md#4-stream-frame).

| `type` | From | Meaning |
| --- | --- | --- |
| `watch` | you | Show me the spectrum of this radio, in this [view](DSP_PIPELINE.md#2-the-spectrum). `subscription` is a number of yours, and each frame carries it. With a number that is in use, it takes the place of the one before. Better take a new number for each view: then a frame of the old one that is still on its way cannot be mistaken for the new one |
| `listen` | you | Let me [hear](#listening) this channel. With the number of a channel that you hear already, this one takes its place |
| `unwatch` | you | No more of it, spectra or sound |
| `drawn` | you | This frame, and all before it, are done with |
| `radio` | platform | Everything about a radio: first of all, and whenever the radio or the state of its session has changed |
| `status` | platform | Level, load and reservation of a radio: at every change, and every two seconds |
| `removed` | platform | A radio was forgotten |
| `scan` | platform | How a scan is: first of all for each that has not ended, then at every change, at most four times a second. One that has ended comes once more |
| `signals` | platform | Up to 200 signals that a scan has found, or that have changed or ended since. `missed` says that there were more: read `/events` |
| `decoder` | platform | How a decoder is: first of all for each, then at every change of its state, and every other second if only its counts have changed |
| `decoder_removed` | platform | A decoder was forgotten |
| `results` | platform | What decoders have understood, also what is not stored. `missed` says that there was more |
| `recording` | platform | How a recording is: first of all for each that has not ended, then at every change of its state, and every other second while its file grows. One that has ended comes once more |
| `all_told` | platform | You know every radio, every scan and every decoder now. It comes after the first ones, and then every two seconds, also when there is none |
| `peaks` | platform | The strongest signals of a view, once a second, if the view asks for `peaks` |
| `silent` | platform | Why there is no sound of what you listen to, although the radio is open. Without a code there is sound again |
| `refused` | platform | This cannot be watched or listened to, or not any more, with a [code](DATA_SCHEMAS.md#6-error-codes) |
| `ended` | platform | The last message, with the reason |

```json
{"type": "watch", "subscription": 1, "device_id": "d_…", "view": {"size": 1024, "peaks": 5}}
{"type": "drawn", "subscription": 1, "sequence": 4711}
{"type": "listen", "subscription": 2, "device_id": "d_…",
 "channel": {"frequency_hz": 145500000, "mode": "nfm", "bandwidth_hz": 12500, "squelch_dbfs": -60}}
```

- **Say what you have drawn.** Without that, frames stop after half a second, but not
  before the second one. That is how a slow page gets fewer frames and stays in the
  present.
- A watch may come before the radio is open. It stays when the radio is closed, tuned or
  opened again, and changes nothing at the radio.
- The numbers of the frames of a watch begin at 0 and count up by one. A gap is a frame
  that did not get through.
- If nothing comes for five seconds, the line is dead. Connect again, and send what you
  want to watch again. A radio that you know from before, and that has not come when
  `all_told` does, was forgotten in between.
- The stream ends as soon as the sign-in or the token ends, or its owner is shut out. A
  page that draws keeps its sign-in alive. One that is only open does not.
- When the platform is stopped, the stream ends with the code `unavailable`. Try again after
  a moment.

What is beyond these limits is refused with `too_many`, and the detail says which one:

| What | Limit |
| --- | --- |
| Connections | 8 for each person, 64 altogether |
| Views on one connection | 8 |
| Different views of one radio | 8 for each person, 16 altogether. Whoever has none of this radio yet always gets a first one |
| Different channels of one radio that are listened to | 4 for each person, 16 altogether, and always a first one |
| Points in a second, from one radio | 4,000,000 for each person: the number of points times the lines in a second, added up. The largest view takes 3,276,800 |
| Messages | 1,000 a second, and a `watch` or `listen` counts as 20. Beyond that you are not refused, but read more slowly |

### Listening

`listen` needs the role *operator*, and no reservation: it changes nothing at the radio.
There is sound only

- after an administrator has accepted the notice about the law, which `GET /notices` gives and
  `PUT /notices/listening` accepts with its `version`. Without that the answer is
  `notice_needed`;
- if the band plan in use calls all bands under the whole width of the channel `general`.
  Otherwise, and as long as no plan is in use, it is `not_for_everyone`;
- if that also holds for where the channel would lie without the `correction_ppm` of the radio.
  Otherwise `detail` is `correction_ppm`. Nobody can check a correction, and with a wrong one
  a radio hears another band than it says. A shift of less than a twentieth of the width does
  not count. So a stick with a good crystal can use every channel, and one that is off by
  50 ppm loses the last one or two at the edge of a band.

The channel lies around its frequency, but above it for `usb` and below it for `lsb`. It
cannot begin below 0 Hz. The rule counts its width. The filter of `am`, `nfm` and `wfm` fades
out over 1 kHz more, and a station that itself sends across the edge of a band can be heard on
this side of it. Whoever writes a plan lets a general band end between two channels. Without
`squelch_dbfs` everything is heard. [Signal processing](DSP_PIPELINE.md#6-sound) says what
the modes do, and [ADR-0058](../architecture/decisions/0058-let-people-hear-and-keep-only-what-is-meant-for-everyone.md)
why it is so.

- Before the first sound comes `silent`, with or without a code, and again whenever that
  changes. The `detail` names what does not fit: `frequency_hz` if the radio is tuned to
  another place, `sample_rate_sps` if it is too slow for the channel, `bandwidth_hz` if the
  mode cannot have it.
- A listener who moves the channel sends `listen` with the same number. The sound goes on
  without a break if only the squelch is another one, or the frequency by up to half the
  width, and nobody else listens to the same channel. After a longer way it begins anew,
  within a tenth of a second.
- If a notice, a plan, the correction of the radio, or the role of the person whose token a
  program uses changes so that something may not be heard any more, `refused` comes within a
  second. A sign-in ends when the role of its person changes, and the whole stream ends with
  it. One that runs out is noticed within ten seconds. If the platform cannot find out what
  has changed, all sound ends after two seconds with `unavailable`.
- A `refused` names only the number. If you have sent `listen` twice under one number, it can
  be about the first of them while the second one is carried out. Send `unwatch`, and the
  channel again under a new number.
- About 17 frames come in a second. Without `drawn` they stop after half a second. Nothing is
  repeated: a gap in the numbers is sound that is gone.
- While a scan stays with a signal, its `channel` says what to listen to.

## 7. Bookmarks, band plans and scan profiles

They belong to the platform, not to one person: everybody sees them, and every operator
can change bookmarks and scan profiles. Only administrators change band plans, because
the plan in use decides [where there is sound](#listening). `PATCH /settings` with
`{"band_plan": "bp_…"}` chooses it, and `""` means none. Choosing another plan, and changing
the one in use, by a file as well, needs the password within the last five minutes, like
the other powerful actions. A token cannot do it.

- `POST` makes a new one and gives the whole record, with its id and times.
- `PUT` writes it anew. What is not in the body is not in the record afterwards.
- With `?seen=` and the `changed_at` that was read, `PUT` and `DELETE` do nothing to a
  record that somebody else has changed in between. The answer is then `changed_meanwhile`.
- A bookmark that a scan profile needs cannot be removed, nor the band plan in use. The
  answer is `still_used`.
- There is room for 2,000 bookmarks, 100 scan profiles and 16 band plans with 2,000 bands
  each.

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "Beacon", "frequency_hz": 144430000, "mode": "cw", "bandwidth_hz": 500}' \
  http://127.0.0.1:8460/api/v1/bookmarks
```

`POST /catalogue/import` takes many at once, from another platform or written by hand:

```json
{"bookmarks": [{"name": "Beacon", "frequency_hz": 144430000, "mode": "cw", "bandwidth_hz": 500}],
 "band_plans": [], "scan_profiles": [], "replace": false}
```

- The entries are records as the other operations give them, with their ids and times.
  By hand, `v`, the id and the times can be left out.
- An entry with the id of one that is there is that one. Without an id it is the one with
  the same name, for a bookmark also with the same frequency and mode, unless the file
  names that one by its id.
- What is there stays, unless `replace` is true. The answer counts what was `added`,
  `replaced` and `left`. An entry that says what is there already is left, too.
- `changed_at` is not taken from the file: what is added or replaced has changed now.
- All of it is taken or nothing. If one entry is wrong, `detail` says which one, such as
  `$.bookmarks[7]`, counted from 0. Two entries for one record that differ are such a case.
- A file can have 600,000 values. While one is on its way, a second one from the same
  person is refused with `too_many_requests`.

There is no operation for the way out, because the lists hold everything. The console
makes the file from them.

## 8. Scans and signals

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"profile_id": "p_…", "device_id": "d_…", "sample_rate_sps": 2400000, "gain": 28.0}' \
  http://127.0.0.1:8460/api/v1/scan-jobs
```

A radio has one scan at a time. It needs no reservation: the scan makes its own as soon as
the radio is free, and gives way to every person ([who comes first](SCANNER_ENGINE.md#6-who-comes-first)).
So the answer comes at once, with the state `idle`, and says nothing yet about how it goes.
That comes with the messages `scan` of [the stream](#6-the-stream).

| `action` | What it does |
| --- | --- |
| `pause` | Stop listening, and keep the radio |
| `resume` | Go on after a pause. If the scan stays with a signal, leave it |
| `skip` | Leave this signal |
| `lock_out` | Pass over `lockout`, such as `{"low_hz": 100290000, "high_hz": 100310000}`, until the scan ends |
| `stop` | End the scan. Its radio is closed |

Everybody with the role *operator* can do that with every scan. A scan that has ended
answers `not_running`. Up to 500 pieces can be locked out while it runs.

`GET /events` also takes `job_id`, `low_hz` and `high_hz`, and `since` and `until`: those
that were heard at or after the one, and began before the other. A signal without
`ended_at` goes on. [What is noted](SCANNER_ENGINE.md#7-what-is-noted) has the rest.

### Decoders

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "rtl433", "name": "Garden", "device_id": "d_…", "frequency_hz": 433920000}' \
  http://127.0.0.1:8460/api/v1/decoders
```

The frequency is that of one of the `places` of the kind, in `GET /decoder-kinds`. Without the
notice `decoding` the answer is `notice_needed`. How a decoder gets its radio, what its states
and reasons mean and what it keeps is under [Decoders](DECODER_PLUGINS.md#3-set-one-up).
`GET /decoder-results` also takes `decoder_id`, `subject_kind`, `subject`, `since` and `until`.

### Recordings

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"device_id": "d_…", "frequency_hz": 145500000, "bandwidth_hz": 12500, "mode": "nfm", "longest_s": 60}' \
  http://127.0.0.1:8460/api/v1/recordings
curl -H "Authorization: Bearer $TOKEN" --remote-name --remote-header-name \
  http://127.0.0.1:8460/api/v1/recordings/r_…/file
```

The radio has to be open, by whomever. For the samples of the channel instead of its sound,
say `"kind": "iq"` and no `mode`. `POST /scan-jobs` with `"record": true` records what the scan
stays with. What has to be so before, the limits, and how a recording ends are under
[Operations](OPERATIONS.md#1-recordings).

`GET /recordings/{recording_id}/file` understands `Range`, so a download goes on after a
break. As long as a recording goes on, and when its file is deleted, the answer is
`not_found`. `GET /recordings` with `deleted=true` also names those that are gone.

## 9. What is written down

Every change has one line in the audit log: when, who, what and from which address.
The line and the change are one. If the line cannot be written, the change does not
happen. Refused sign-ins and refused rights are written down as well, the same one
again only after a minute, and at most 20 in a minute of whoever is not signed in.
The log never holds a password, a token, or the name that somebody typed at a sign-in
that failed, because now and then that is a password. Lines are deleted after the
number of days in `audit_days`, a year at the start.

Reserving, opening, closing and giving back a radio have a line. It is written before
the radio is told. If that then fails, a second line says so, with the outcome `failed`
and the reason. A radio that was taken from somebody else is `lease.take_over`, and the
line before that about the same radio says from whom. Renewing a reservation and tuning
have no line, because there would be nothing else in the log.
A bookmark, band plan or scan profile that is changed has a line with its id, and an
import has one line for all of it. What is in them is not written there.
Whoever listens to a radio has a line, `stream.listen`, for each radio and connection to the
stream. It names the radio and not the frequency, and is written before there is any sound.
Accepting a notice and taking that back have a line, too.
Starting, stopping, fetching and deleting a recording have a line with its id. One that a scan
makes, and one that is deleted because its time is over, have none.
Setting up, changing and removing a decoder has a line; that it takes a radio has none.
Starting a scan has a line, and so has everything that a person does with it. That it takes
the radio and tunes it has none.
Sessions, scans, signals and what decoders have understood are kept for the number of days in `history_days`, 30 at the
start.

## 10. On the machine itself

`sdrctl` talks to the controller over a socket that only its user and root can open.

| Command | What it does |
| --- | --- |
| `sdrctl status` | Says whether the controller answers |
| `sdrctl administrator NAME` | Adds an administrator, or lets one in again with a new password |
| `sdrctl backup` | Writes a backup now, without sign-ins, and says where. With `--keep N`, for something that asks again and again, only the newest N of these backups stay |
| `sdrctl restore FILE` | Puts a backup in place. Stop the controller first. What was there is kept beside it as `replaced-….db`. |
| `sdrctl settle --mark MARK` | Before each start where something else makes the backups, as Home Assistant does. `MARK` is 32 digits from 0 to 9 and a to f, and another one in each copy of the data. If it is new, the database is treated as after `restore`. With `--copy FILE`, that backup takes the place of a missing or damaged database. If this fails, do not start the controller |
| `sdrctl join` | On another machine: joins a platform with the text from there. `--file` says where the key is kept. It ends with 0 if the machine has joined, with 75 if the platform is not reachable or too busy and it is worth another try with the same text, and with anything else if it is not |
| `sdrctl invitation` | Prints the host and the port that such a text is for, and asks nobody |
| `sdrctl probe` | Where the agent runs: [tests a radio](DRIVER_ADAPTERS.md#5-test-a-radio-of-yours) and writes a report |

The first administrator is made this way. There is no first password.

After a restore everybody has to sign in again and every program needs a new token.
Other machines wait until an administrator lets them in again, and nothing can be heard
until one has accepted the notice about listening again. Accounts, passwords, roles and the
band plan in use are those of the day of the backup: **shut out again whoever was shut out
since.** As root, the restored files are given to the owner of
the folder, so make the folder for the user of the controller first.

In containers it is `docker compose -f sdr/compose.yaml exec controller sdrctl …`, and
`exec agent` for the probe.

## 11. Start it with Docker

For a machine with a stick, with Docker Engine 25 or newer and its Compose plugin. The
images are built from the checkout; none is published yet.

```bash
sudo sdr/host/install.sh
docker compose -f sdr/compose.yaml up --build --detach --wait
docker compose -f sdr/compose.yaml exec controller sdrctl administrator alex
```

Then the [console](README.md#the-console) is at `http://localhost:8460`, and
`curl http://localhost:8460/api/v1/health` says whether the platform is ready.

`install.sh` makes a group `sdr-usb`, gives RTL-SDR sticks to it, keeps the television
driver of Linux away from them, and writes the number of the group to `sdr/.env`. If
another program on the machine uses such a stick by way of the group `plugdev`, its user
has to join `sdr-usb`. `install.sh --remove` takes everything back. A stick that is
plugged in then keeps its rights until it is pulled out. A machine without USB needs none
of this: the platform starts there as well, for radios in the network.

The port is open to the machine itself only, because passwords would cross a network
without encryption. From another computer, use a tunnel:
`ssh -L 8460:localhost:8460 NAME@MACHINE`. HTTPS comes with PR12.

| In `sdr/.env` | Meaning | Without it |
| --- | --- | --- |
| `SDR_USB_GROUP` | Number of the group that owns the sticks. Written by `install.sh` | no stick can be opened |
| `SDR_PORT` | Port on this machine | 8460 |
| `SDR_DRIVERS` | Drivers for sticks and boards, the first choice first | `rtlsdr,soapy`, and `espsdr` with `compose.serial.yaml` |
| `SDR_USB_SOAPY` | What `soapy` looks for besides sticks at this machine, such as `driver=espsdr,usb=1` | sticks only |
| `SDR_SERIAL_DEVICE` | With `compose.serial.yaml`: the port of an [ESP32 board](ESP32_INTEGRATION.md), such as `/dev/serial/by-id/…` | Compose says that it is missing |
| `SDR_SERIAL_GROUP` | Number of the group that this port belongs to | 20, which is `dialout` in Debian |
| `COMPOSE_PROFILES` | `network` starts `agent-net`, for radios in the network | it does not start |
| `SDR_AGENTS` | `agent,agent-net` if both run | `agent` |
| `SDR_NET_DRIVERS` | Drivers for radios in the network | `rtltcp,soapy` |
| `SDR_RTLTCP`, `SDR_SOAPY` | Their addresses, as in the table below | none |

Accounts and settings are in the volume `state`, and new containers keep them.
`docker compose down --volumes` deletes them.

## 12. Try it without Docker and without a radio

```bash
pip install -r sdr/requirements.txt
export PYTHONPATH=sdr SDR_STATE_DIR="$HOME/sdr/state" SDR_RUN_DIR="$HOME/sdr/run"
mkdir -p "$SDR_RUN_DIR"/{controller,local,api,node,scanner,agent}
chmod 700 "$SDR_RUN_DIR"

# A radio that does not exist, with one signal.
export SDR_DRIVERS=simulated SDR_SIMULATED="$HOME/sdr/radios"
mkdir -p "$SDR_SIMULATED"
echo '{"signals": [{"hz": 100100000, "dbfs": -30}]}' > "$SDR_SIMULATED/one.json"

python -m cookie_jar_sdr.controller &
python -m cookie_jar_sdr.sdrctl administrator alex
python -m cookie_jar_sdr.agent &
python -m cookie_jar_sdr.dsp &
python -m cookie_jar_sdr.scanner &
export SDR_CONSOLE="$PWD/sdr/console:$PWD/bridge/biscuit_bridge/webui_app/static"
SDR_API_LISTEN=127.0.0.1:8460 python -m cookie_jar_sdr.api
```

`SDR_API_LISTEN` takes addresses of the machine itself only. For anything else the
service `web` stands in front.

| Setting | Meaning | Without it |
| --- | --- | --- |
| `SDR_STATE_DIR` | Folder of the database and its backups, on a local disk | `/var/lib/sdr` |
| `SDR_RUN_DIR` | Folder of the sockets | `/run/sdr` |
| `SDR_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR` | `INFO` |
| `SDR_API_LISTEN` | Address and port of `api`, without `web` | the socket for `web` |
| `SDR_CONSOLE` | For `api`: the folders with the files of the console, with colons between them. It shares two files with the app | no console, only the interface |
| `SDR_CA_FILE` | For `controller`: the certificate of your own authority, if `web` has one from it. New machines get it with the text and then trust no other. In the app: the certificate of `gate` itself | public authorities count. In the app no machine can join |
| `SDR_DRIVERS` | For `agent`: the [drivers](DRIVER_ADAPTERS.md), with commas between them, the first choice first | the agent does not start |
| `SDR_RTLTCP` | For the driver `rtltcp`: addresses with a port, such as `192.0.2.5:1234`, with semicolons between them | no such radio |
| `SDR_SOAPY` | For the driver `soapy`: radios besides sticks, as SoapySDR writes them, such as `driver=remote,remote=tcp://192.0.2.5:55132`, with semicolons between them | sticks only |
| `SDR_SERIAL` | For the driver `espsdr`: the serial ports with a board, such as `/dev/ttyACM0`, with semicolons between them | no such radio |
| `SDR_NATIVE_DIR` | For `agent`: the folder with the libraries that `sdr/native/build.sh` has built | those of the system |
| `SDR_SYSFS_DIR` | For `agent`: where Linux describes its devices. For tests | `/sys` |
| `SDR_SIGN_IN` | For `api` and `controller`: `home-assistant` where the app stands in front and says who somebody is. `api` then has no port and takes nobody but root at its socket | accounts with passwords |
| `SDR_USB_PLACE` | For `agent`: the one stick that it uses, by its USB socket (`1-1.4`), by its folder (`/sys/devices/…/1-1.4`) or by its node (`/dev/bus/usb/001/007`). For a container that may open one stick only | every stick of the machine |
| `SDR_AGENT` | For `agent`: `agent` or `agent-net`, which of the two it is. `agent-net` leaves the sticks of the machine alone | `agent` |
| `SDR_AGENTS` | For `dsp`: the agents of this machine | `agent` |
| `SDR_DECODERS` | For `dsp`: the kinds of [decoders](DECODER_PLUGINS.md) that run on this machine, with commas between them | none |
| `SDR_DECODER` | For `decoders`: which kind it is. One process for each | it does not start |
| `SDR_VERSIONS` | For `decoders`: the list by which its program was built, to say its version | the version is not known |
| `SDR_NODE_FILE` | For `uplink`, on another machine: the file that `sdrctl join` has written | `uplink` does not start |
| `SDR_SERIAL_SOCKET` | For `uplink`, on a gateway: the whole path of the socket where the guard of the serial devices calls, with the user number 7109 | no such socket |
| `SDR_GATE_LISTEN` | For `gate`, in the app: the IPv4 address and the port where other machines call | `gate` does not start |
| `SDR_GATE_CERTIFICATE` | For `gate`: the file with its certificate | `gate` does not start |
| `SDR_GATE_KEY` | For `gate`: the file with the key of that certificate | `gate` does not start |
| `SDR_MQTT` | For `controller`: `on` if there is a service `mqtt` that shall hear [what may be told](OPERATIONS.md#3-tell-a-broker-for-mqtt) | no socket for it |
| `SDR_MQTT_HOST` | For `mqtt`: the name or the address of the broker | `mqtt` does not start |
| `SDR_MQTT_PORT` | For `mqtt`: its port | 8883, or 1883 without encryption |
| `SDR_MQTT_TLS` | For `mqtt`: `off` to speak to the broker without encryption | `on` |
| `SDR_MQTT_USER` | For `mqtt`: the name at the broker | no name and no password |
| `SDR_MQTT_DIR` | For `mqtt`: the folder with `password`, and `ca.pem` for an authority of your own | `/etc/sdr-mqtt` |
| `SDR_MQTT_PREFIX` | For `mqtt`: how the topics begin | `cookie-jar-sdr` |
| `SDR_SIMULATED` | For the driver `simulated`: a folder in which each file is a radio | the driver does not load |
