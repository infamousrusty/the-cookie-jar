# Wardrive receiver

The `wardrive_receiver` package is the central ingest-and-index service for
wardriving uploads produced by Biscuit nodes. It is being folded into this
repository's single Home Assistant **add-on**, The Cookie Jar, alongside the
bridge (ingress admin UI, a separate bearer-token ingest port for nodes,
entities via MQTT discovery), under one engineering, CI and release standard.
See ADR-0006 and ADR-0007 under `docs/architecture/decisions/`.

## Provenance and licence

The core modules here were imported from the maintainer's earlier
`wardrive-manager_haos` project at commit `9fd9604` (integration v2.6.1) and
are maintained here going forward. That repository is private, so it is named
here for provenance and not linked. It shipped without a `LICENSE`; as part of
this repository the code is licensed under this repo's root **Apache-2.0**
licence (`../LICENSE`), resolving the review's licensing finding.

## The pure-logic core

Home-Assistant-independent and importable with no network or event loop:

| Module | Responsibility |
| --- | --- |
| `parser.py` | Strict, resource-bounded parsing of CSV / JSON / recordings of a Biscuit's lines |
| `device_lines.py` | The lines that a Biscuit prints: which hold an observation, and what it says |
| `fields.py` | The names under which sources give an address, a name, a position or a cell |
| `cells.py` | The cells of mobile networks in WiGLE's CSV, read and written |
| `detection/` | What stands out in an upload: modules with rules, the findings in the index, and what people decide about them (ADR-0095) |
| `devices.py`, `categories.py` | One record for each device, and the ten kinds that everything is sorted into (ADR-0094) |
| `schema.py` | The tables and database indexes, and how the index of an earlier release gets them |
| `database.py` | Normalisation, queries, making the index agree with the archive |
| `notes.py` | What people wrote on an upload: the file beside it, and finding its observations again |
| `security.py` | Hashed per-node token registry, token generation, rolling-hour quotas |
| `classification.py` | Explainable, offline rule-based classification |
| `enrichment.py` | Offline IEEE OUI / Bluetooth SIG lookups |
| `lookup_lists.py` | Validation of administrator-managed enrichment lists |
| `exchange.py` | Every column of an export: how it is read again, and what a share-safe file has of it |
| `exports.py` | The files: CSV, JSON, GeoJSON, KML and WiGLE's CSV |
| `events.py` | Pseudonymous first-seen device-event payloads (HMAC-keyed) |
| `map_layers.py` | What the map is made of: the names left off it, the counting grid, drives as lines |
| `models.py`, `saved_searches.py` | Canonical records and bounded saved-search filters |

Review findings fixed in this layer:

- **S1** — `parser.py` limits what one file may ask for (`ParserLimits`,
  [below](#limits-on-a-file)). `parse_upload` reads a file to its end and says
  whether anything is wrong with it. `database.ingest_upload_sync` then makes a row of
  one record after the other. The records of a CSV file or a recording never all
  exist at once; those of a JSON file do.
- **S2** (the device half) — telling whether a device has been seen before
  used to read every device in the index on each upload. It is now one probe
  of an index per device in the upload (`idx_obs_key`), and the
  statement is bound to that index, so it fails instead of reading the table
  if the index is ever missing. A device is the technology plus the address
  with surrounding white space removed and letters lowered. Nothing about a
  device is kept apart from its observations: once retention has deleted
  them all, the device is new again.
- **S4** — device-event keys are HMAC-SHA256 under a per-install secret
  (`events.derive_device_key`), not a reversible plain digest.
- **S6** — the registry refuses trivially weak tokens (`token_is_strong`) and
  generates its own (`generate_token`, 256 bits).
- **S8** — every observation records which lookup data labelled it
  (`lookup_set_id`, into `lookup_sets`: a SHA-256 over the vendor, company,
  service and rule data in effect, and how many entries of each). A changed
  list is a new set, so a label can be traced to the data that produced it,
  and rows labelled before this was recorded say so with an empty value. A
  list fetched from somebody else's repository is loaded from the cache only
  if it is pinned to its content and the cached content matches the pin
  (`lookup_lists.require_pin`); loading one without a pin needs an explicit
  per-list `allow_unpinned`. The receiver service still loads the packaged
  lists only and fetches nothing.
- **S9** — what may be handed on has a profile of its own (`exchange.share_safe`,
  [below](#exports)): each column has a rule, and one without is not in the file.

## The service (`wardrive_receiver/service/`)

The runtime adapter: a process of its own (ADR-0006, ADR-0007) that serves the
upload endpoint for nodes and a local-only administration socket.

```bash
pip install -r receiver/requirements.txt
PYTHONPATH=receiver python -m wardrive_receiver serve --config receiver.toml
PYTHONPATH=receiver python -m wardrive_receiver add "Node North"   # prints the token once
PYTHONPATH=receiver python -m wardrive_receiver list
PYTHONPATH=receiver python -m wardrive_receiver status              # includes the last retention run
PYTHONPATH=receiver python -m wardrive_receiver purge               # run retention now
PYTHONPATH=receiver python -m wardrive_receiver rebuild             # make the index anew from the archive
PYTHONPATH=receiver python -m wardrive_receiver backup-begin        # write nothing, so that the files can be copied
PYTHONPATH=receiver python -m wardrive_receiver backup-end          # take uploads again
PYTHONPATH=receiver python -m wardrive_receiver diagnostics         # support diagnostics, for a bug report
```

In the add-on image it runs as an optional second service beside the bridge
(`../addon/README.md`).

| Module | Responsibility |
| --- | --- |
| `settings.py` | TOML configuration with strict validation: unknown keys, wrong types and unsafe combinations stop the start |
| `ingest.py` | The upload endpoint and the order of its checks |
| `limits.py` | Per-peer lock-out and the receiver-wide request ceiling |
| `receiver.py` | Credentials, quotas, check, archive, index, recovery at start and retention, on worker threads: one pool for what changes something, one for what only reads |
| `archive.py` | The raw archive: staged, flushed, renamed into place; removal; quarantine |
| `rebuild.py` | The index made anew from the archive, beside the one in use, and put in its place |
| `hold.py` | Nothing is written while the files are copied for a backup |
| `room.py` | How much of the disk is free, how much an upload needs, and what a full disk looks like |
| `state.py` | Atomic, owner-only JSON state |
| `admin.py` | Node administration over a Unix socket |
| `data_api.py` | The data routes on the same socket: read, review, download, delete, re-index, the map |
| `searches.py` | Saved searches for the data views, in an owner-only JSON file |
| `first_seen.py` | Opt-in first-seen device events: the install's HMAC key, the bounded queue the bridge takes them from |
| `home.py` | Opt-in: how each sender is and which findings are new, in words that name nothing heard |
| `detector.py` | Has every stored upload looked at by the detection modules, in the background |
| `lookups.py` | Administrator-added lookup lists: fixed hosts, SHA-256 pinned, bounded fetch, owner-only JSON file |
| `errors.py` | Why the receiver takes nothing now (`Refusal`: status, code and when to come back), and `AdminError`, the refusal shared by the socket's routes |
| `diagnostics.py` | The support diagnostics document: every value in it is named there |
| `live.py`, `live_port.py` | Lines that arrive while a device listens: sessions, numbered batches, repeats, and the link itself |
| `server.py` | TLS, the two listeners, certificate reload, the retention timer, shutdown |
| `confine.py` | Before the upload port opens, the process gives up every socket but those to the network (a seccomp filter, on 64-bit x86 and Arm Linux) |
| `cli.py` | `serve`, and the client commands for the admin socket |

### Upload endpoint

`POST /api/biscuit_wardrive/v1/ingest` with `Authorization: Bearer <token>`.
The body is one capture ([what it may be](#what-a-file-may-be)). `GET` on the same path
is an authenticated reachability check that spends none of the node's budget.

The path is the one the imported integration served. The response bodies below
are this implementation's; the upstream handlers were not available to copy, so
**a node or app that parses the response needs checking against it**.

A request is refused as early and as cheaply as possible, in this order:

| Step | Check | Refusal |
| --- | --- | --- |
| 1 | Arrived over TLS (directly, or vouched for by a configured proxy) | `403 https_required`, before any credential is read |
| 2 | Peer not locked out: 20 failed attempts a minute, counted per IPv4 address or IPv6 /64 | `429 too_many_failed_attempts` + `Retry-After`. A correct token is refused too (S6) |
| 3 | Bearer token matches a stored digest, compared in constant time | `401 unauthorized` |
| 4 | The receiver can store something now ([below](#when-nothing-can-be-stored)); node's hourly budget has room; receiver-wide ceiling; a free upload slot | `503 data_from_newer_release`, `503 index_damaged`, `503 index_being_rebuilt`, `503 backup_running`, `507 not_enough_disk_space`, `429 source_quota_exceeded`, `429 receiver_rate_limited`, `503 busy`, each with `Retry-After` |
| 5 | Budget spent and written to disk | `503 quota_state_unavailable` if the write fails (fail closed) |
| 6 | `Idempotency-Key` syntax; no `Content-Encoding`; declared length; body streamed against the cap and a deadline | `400`, `415`, `413 payload_too_large`, `408 body_timeout` |
| 7 | The whole file checked, in a worker thread ([limits](#limits-on-a-file)); room on the disk; the limit on what is held; archive; index | `400 <parser code>`, `415`, `409 idempotency_key_reused`, `507 not_enough_disk_space`, `507 archive_quota_exceeded`, `500 storage_error` |

Success is `200` with `{"status": "accepted" | "duplicate", "upload_id",
"records", "skipped", "format", "sha256"}`. `skipped` is how many lines of a recording
held no observation, and 0 for the other formats and for a duplicate of an upload that was
stored before there was a count.

Properties worth knowing:

- **`Expect: 100-continue` is answered only after step 5.** An unauthenticated
  client is never invited to send its body.
- **Idempotency is transactional.** With an `Idempotency-Key`, the upload id is
  derived from the node and the key, so replay detection is the index's own
  primary key. A replay returns `duplicate`; the same key with different bytes
  is `409`. There is no separate idempotency table to fall out of step, and a
  key is remembered for as long as its upload is retained. Without a key,
  identical uploads are stored twice: nodes should send one.
- **A `5xx` means nothing was stored.** If indexing fails the archived upload is
  removed again, so a retry cannot duplicate it. An upload archived just before
  a crash is indexed at the next start, before the listener opens.
- **The archive is not walked per upload (S2).** Its size is measured at the start, and
  again after a fault, and kept as a running total.
- **A token rotated or revoked while a body is arriving stores nothing.** The
  credential is re-checked after the body, immediately before the upload is
  stored.
- **Bodies are not decompressed.** A `Content-Encoding` other than `identity`
  is `415`, so the size cap always applies to the bytes the parser will see.
- **Logs carry no token, no digest and no captured data.** Accepted uploads log
  ids and counts; a guessing run logs one line per lock-out, not one per
  attempt. There is no access log.

### What a file may be

| Format | Known by |
| --- | --- |
| `csv` | A first line that names a column known here, such as `MAC`, `SSID` or `CurrentLatitude`, or WiGLE's own line before it (`WigleWifi-…`). Also [an export of this receiver](#a-file-that-is-uploaded-again) |
| `biscuit_stream` | A record, `DATA:…`, at the start of a line, with at most 100 lines before it that a Biscuit does not say of itself |
| `cookie_jar_lines` | A first line that names the schema `cookiejar.lines`: [device lines](../docs/ingest/device-lines.md), from a file or a [live link](../docs/ingest/live-data.md) |
| `json` | `{` or `[` at the start: a `biscuit-observations` file, a list of records, an object with such a list, or one record; an export of this receiver; or [findings of the phone app](#findings-of-the-phone-app) |

A file sent as `application/json` is read as JSON and as nothing else. With any other
`Content-Type`, or none, the file says which it is, so a recording or a JSON document that
is sent as `text/csv` is read as what it is. Only a file that does not say it goes by its
type.

**A file has to say who was heard, or where.** That is an address, a name, a cell or a
position, in one of its columns or in one of its records. Another table or document, such
as an error page that a node saved in place of its capture, is refused with
`400 no_supported_records`. A table with these columns and no rows is a drive that heard
nobody, and is stored, as is a JSON document whose list of records is empty.

**A recording may hold everything that the Biscuit printed**, such as its answers, its
errors, its telemetry, a line that was cut off, or a kind of record that a later firmware
brings. Such a line has no observation, takes nothing from the others, and is counted in
`skipped`. A recording without any observation is refused, and the code says what was
wrong with the first line that could have had one. The records and their fields are in
[the protocol](../docs/biscuit-ble-protocol.md). Kept are `AP`, `BEACON`, `BT`, `FLOCK`,
`FLOCKSIG`, `META`, `NODEAP` and `NODEBT`. `STA`, `PROBE` and `DEAUTH` are about people's
devices rather than networks and beacons, and are left out on purpose; `PWN`, `PINE`,
`NYANBOX`, `BISCUIT`, `FINDMY` and `IBEACON` are not read here yet, only by the app itself.
A device whose signal is outside −120 to 20 dBm is kept without the signal: 127 is how
Bluetooth says that it is not known.

What a value is read as:

- **Names.** A comma in a name does not shift the fields behind it, although a Biscuit
  quotes nothing. In a table without quotation marks the time says where the name ends, if
  there is one behind it in WiGLE's form (`2026-10-12 13:47:21`). A network's name is any 32
  bytes: what is no text in one becomes `�`, and so does half of a character that JSON writes
  in two (`\ud83c`), as a name has that was cut inside an emoji.
- **Addresses.** 48 bits are stored with colons, also where a file has hyphens, three groups
  or no separators (`02-00-5E-00-53-01`, `0200.5E00.5301`, `02005E005301`). So a device is
  one device, and a network that asks not to be mapped is left out, whoever wrote it down.
- **Times** are read as seconds, milliseconds or smaller parts since 1970, as ISO 8601,
  and in the forms that CSV exports have. A time before 1990 or after 2099 is that of a
  clock that was never set. That, a time in a form that is not known here
  (`26/12/2026 10:15`), and a text of more than 64 characters are no time: the next column
  with one counts, or the observation has none.
- **Mobile networks.** WiGLE writes a cell as `<MCC and MNC>_<area>_<cell>` in the column
  for the address. The index has the parts, each in its own column, and no manufacturer. A
  number larger than a network can send is a phone's way of saying that it does not know,
  and is left out. The key of a CDMA cell has other parts and stays whole.
- **An event**, `{"type": "DATA:AP", "data": …}`, is the record in it. The time and the
  position that stand beside the record belong to it.
- **`NaN`, `Infinity`** and numbers too large to hold, such as `1e999`, are read as no
  value.
- **The name of a radio or a category**, also one of your own rules, is kept in capital
  letters from A to Z, digits, `_`, `+` and `-`, at most 40 of them. Accents are dropped,
  and anything else becomes `_`. The list of signatures shows a rule's category as it is
  kept.

The original record is kept with each observation, so that what was not read is there.

### Findings of the phone app

[The phone app](../phone/README.md) sends what another detector on the phone, Flock You, says it
found. Each finding is one observation:

```json
{"format": "cookie-jar-phone", "version": 1, "detector": "com.flockyou", "findings": [
  {"event": "device", "time": 1798480000123, "radio": "BLUETOOTH_LE", "level": "MEDIUM",
   "kind": "AIRTAG", "address": "02:00:5E:00:53:01", "rssi": -61}
]}
```

`event`, `time` (milliseconds since 1970), `radio`, `level` and `kind` are needed. `method`, `id`,
`score`, `address`, `name`, `network`, `maker`, `rssi`, and `latitude` with `longitude` may be
there. A file with any other field, or with something else in one of these, is refused as a whole:
`invalid_phone_finding`, `invalid_phone_file`, `unknown_detector` or `unsupported_phone_version`.

A finding is a claim and not an observation of ours. Its rule is `builtin.another-detector`, its
confidence is 0.3, and the level that the detector gave it stands in the evidence. A kind that the
receiver does not know has the category `OTHER`, and its name is in the original record.

### Limits on a file

A file of a few kilobytes can ask for a great deal of memory once it is taken apart,
so its size is not the only limit:

| | At most | Refusal |
| --- | --- | --- |
| Size of the body | `max_payload_mib`, 10 MiB unless set otherwise | `413 payload_too_large` |
| Records | 100,000 | `400 too_many_records` |
| Columns of a table, or fields of any object in a JSON document | 256 | `400 too_many_columns` |
| Cells of a table, its names included, or values of a JSON document, where a list counts as two and an object as four | 2,000,000 | `400 too_many_cells` |
| The names of a table's columns, counted once for each row, because each row is kept with them | 64 Mi characters | `400 column_names_too_long` |
| One record of a table, on however many lines it is | 65,536 characters; 262,144 in an export of this project | `400 csv_record_too_long` |
| One line of a recording | 65,536 characters | `400 stream_line_too_long_<line>` |
| Lines of a recording, with or without an observation | 500,000 | `400 too_many_lines` |
| Nesting of a JSON document | 64 levels | `400 json_nesting_too_deep` |

WiGLE's CSV has 14 columns, so a drive reaches the size or the number of records
before anything else. Split a longer one, for example with one file for each day. What an
earlier release accepted under wider limits stays: when the index is made anew from the
archive, the limits of that time apply (250,000 records, and none on columns, cells, names or
lines).

Of the services in one record, the first 64 are named. The `drive` and `includes` of a
`biscuit-observations` file are kept in `metadata.json` and shown with the upload if each
is up to 64 KiB long. A longer one is in the original file only, and
`too_long_to_keep_here` names it.

### Tokens

Tokens are generated by the service (`secrets.token_urlsafe(32)`), returned
once by the command that creates or rotates them, and stored only as SHA-256
digests in `sources.json` (S6, S7). There is no way to choose a token and no
way to read one back.

Node administration goes through the admin socket, a Unix socket (mode 0600 in
a directory the service requires to be 0700 and its own). The service offers
no network path to it. The bridge's admin UI is a client of it
(`docs/unified-ui.md`, "Upload nodes"): it exposes node management, and only
that, to a user Home Assistant has authenticated. The service is the only writer of the credential state: a change is
made on a copy, written to disk, and only then put into effect, so memory and
disk never disagree about which tokens work.

### Retention

An upload is kept for `retention_days` (default 14), counted from when it was
received. After that its raw archive and every observation indexed from it are
deleted. A run starts one minute after the service does and then every hour;
`purge` on the command line runs one on demand. `status` shows the last run,
and a run that could not finish says `"complete": false` and is logged as a
warning.

- **Archive first, then the index row.** A crash in between leaves a row whose
  archive is gone, which the next run removes. The other order would leave an
  archive with no row, and recovery at the next start would index it again.
- **Deleted means overwritten.** The database runs with `secure_delete`, so a
  purged observation is zeroed in the file and not left readable in free
  pages. A test reads the database file to check. SQLite cannot do that while
  somebody reads what was there before, so a deletion waits up to five seconds for
  them. If that is not enough, the deletion counts, a warning is logged, and the
  service tries again until it is done, at the latest when it stops.
- **Receipt times are stored in one form** (UTC, `+00:00`). Retention compares
  them as text against an index, so a time written as `Z`, with another
  offset, or not readable as a time at all, could otherwise outlive its
  period. Values an older version stored are rewritten at start; one that
  cannot be read becomes "now", never "never".
- **A device can be remembered.** With `remember_devices_days` above 0, what the upload
  said of its devices is kept when its time is up: a count, and when and how strongly they
  were heard. It goes so many days after a device was last heard. An upload that somebody
  deletes is not remembered (ADR-0094).
- **Oldest first, and a failure stops the run.** Retention does not step over
  an upload it could not delete; it reports the failure and tries again an
  hour later.
- **In small steps.** A step deletes 250 observations and gives the lock back, so a large
  deletion holds up an upload for a moment only. It also needs little room: on a disk that is
  full, the steps get smaller, down to one observation. While many rows are deleted, the index is
  not looked over in the background, because the write-ahead log grows as long as somebody reads.
- **Without an index too.** If the index [cannot be used](#when-nothing-can-be-stored),
  retention goes by when each upload in the archive says that it was received. The run says
  `"complete": false`, because the rows are deleted when there is an index again. While the index is
  being made anew, no run begins.
- Each deletion writes an audit row (`retention_purge`) holding the upload id,
  its hash and its record count, and nothing from the capture. For one without an index, the
  row is written when there is one again.
- The same run deletes the entries of the audit trail that are older than 365 days.
- An `Idempotency-Key` is remembered exactly as long as its upload. Once the
  upload is purged, the same key stores a new upload.

The index names the archive path of each upload. Retention only ever deletes
`archive/incoming/<day>/<upload>`; a row naming anything else is removed
without touching a file.

### Quarantine

At start, anything under `archive/incoming/` that could not be indexed is
dealt with by kind:

| Found | What happens |
| --- | --- |
| An intact upload that was archived just before a crash | Indexed, before the listener opens |
| A damaged entry: unreadable or oversized `metadata.json`, an id that does not match its directory, no payload or more than one, a stray file, a symbolic link | Moved to `archive/quarantine/`, with the reason |
| An intact entry the indexer rejects | Moved to `archive/quarantine/` (`index_failed`) |
| An entry that failed only because the disk or the database did | Left where it is, tried again at the next start |
| A second copy of an upload that the index has | Moved to `archive/quarantine/` (`duplicate`) |

An index that was [made anew](#making-the-index-anew) sets the old one aside there as well,
as `index_replaced`.

Quarantine moves and never deletes: the entry may be the only copy of an
upload a node was told had been accepted. It is kept for `quarantine_days`
(default 14) and then deleted by the retention run, because it may hold
capture data and must not be kept indefinitely. The longest any upload can
exist is therefore `retention_days` + `quarantine_days`. `status` shows how
many entries are quarantined and their size. Quarantined bytes do not count
against `max_archive_mib`. A symbolic link is moved as a link and never
followed.

### When nothing can be stored

The receiver runs without an index too, so that it can say what is wrong and retention
goes on. A node gets the code and is asked to come back. Nothing of its upload is read, except
for `archive_quota_exceeded` and if the node did not say how large it is:

| Code | When | Until | Finding |
| --- | --- | --- | --- |
| `507 not_enough_disk_space` | The upload would leave less than `min_free_mib` of the disk free, counted with 24 bytes for each of its own: the index of a file is about twelve times as large as the file, and is written twice | There is room again | `STO-04` |
| `507 archive_quota_exceeded` | The archive and the index hold `max_archive_mib` together | Retention or somebody deletes uploads | `STO-04` |
| `503 index_damaged` | SQLite found the index damaged: at the start, when all of it is read once in the background, or whenever something in it cannot be read | An administrator has it made anew | `STO-06` |
| `503 index_being_rebuilt` | That is being done | It is done | |
| `503 backup_running` | The app's files are being copied | The copy is done, or half an hour later | |
| `503 data_from_newer_release` | [A newer release wrote the data](#data-from-a-newer-release) | The app is updated | `STO-05` |

The admin socket answers what needs the index with the same codes. The nodes are shown all
the same, and `status` and the diagnostics say which it is (`refusing_uploads`). For the two
reasons that are about room, they say so from the first upload that was refused until one
like the largest of these would fit. For the disk that takes 256 MiB more than the reserve,
because what is free goes up and down by itself.

**A full disk** can keep the index from being opened at all, because SQLite needs small files
beside it. The receiver then deletes what is past its period, tries again, and after that
once a minute. Once the index is open, these files stay, so a disk that fills up later stops
uploads only. The reserve is 2 GiB, because the Supervisor makes no backup and installs no
update with less than 2 GB.

**A damaged index is not repaired in place** and not touched any more. If it was the disk that
could not be read, and not what is on it that makes no sense, it is also tried again once a
minute. How the receiver deals with all of this, and why, is in
[ADR-0041](../docs/architecture/decisions/0041-a-full-disk-a-damaged-index-and-a-backup.md).

### Making the index anew

**Make the index anew** on the app's Dashboard page, `rebuild` on the command line and
`POST /v1/data/rebuild` with `{"confirm": "rebuild"}` do the same: every upload in the archive is
indexed into a new file beside the old one, while uploads are refused and nothing can be
looked at. That takes about as long as storing all of them did, and about twelve times the size
of the archive on the disk; if that would not leave the reserve, it is refused (`507`). Some
files take more, up to 17 times their size for a recording and 30 times for a table with two
columns. If the reserve is reached on the way, the new index is given up and the old one stays.

What is due by its period is deleted before that. Retention waits meanwhile, and goes on right
after it. What had begun is finished first, such as the deletion of a large upload.

Review states, notes and what was taken off the map are
[in the archive as well](#what-people-wrote), and go into the new index with their upload. The
audit trail is only in the old one, and is taken over as far as that can be read. So is what
people wrote on an upload without such a file. An observation is known again by its upload, its
address and its line, whatever its number and its place among the others are now, and the audit
trail names it by its new number. What is missing is counted against what the old index says it
had, because a damaged page can look like a page with fewer rows. `GET /v1/data/rebuild` says how
far it is, and then what came of it:

| Field | Meaning |
| --- | --- |
| `state` | `none`, `running`, `done` or `failed` (with `error`) |
| `needed_bytes`, `free_bytes` | How much of the disk has to be free to begin, with the reserve, and how much is |
| `uploads`, `done` | While it runs: how many there are, and how many are indexed |
| `finished_at` | When it was done or failed |
| `uploads`, `failed` | Afterwards: how many are in the new index, and how many could not be indexed; those are in the quarantine |
| `unreadable` | Uploads whose file the disk could not read. They stay in the archive, the log names them, and each start tries them again |
| `annotations`, `audit_rows` | Observations in the new index with something that people wrote, and entries of the audit trail that were taken over |
| `not_taken_over` | What people wrote on an observation that is not there any more (it stays in its file), and entries of the audit trail that are known to be lost |
| `observations_unread` | Observations that could not be read, so nobody can say whether somebody had written on them. 0 if the old index says that all of that is in the archive |
| `parts_unread` | Tables of the old index of which nobody can say how much is missing |
| `uploads_lost` | Uploads that the old index had, that were not due, and that are not in the new one |

The new index takes the place of the old one when it is whole and on the disk, and not
before: if anything fails, the old one stays as it was. A power cut in the middle of the
exchange is finished at the next start. The old index is kept in the quarantine for
`quarantine_days`. **It holds observations too, also of uploads that somebody deletes in that
time**, and it is in the app's backups. The entry in the audit trail is `index_rebuilt`.

`POST /v1/data/reindex` is the smaller tool: it makes a sound index agree with the archive.

### What people wrote

Review states, notes and what was taken off the map lie in `annotations.json`, in the folder
of the upload (`archive/incoming/<day>/<upload>/`), and in the index. The file is written first,
and the request is answered when both have it. It names each observation by its place in the
upload (`row`), its line (`line`, the number that the parser gave it; JSON has none) and its
address (`mac`), and goes with the upload when that is deleted. It counts against
`max_archive_mib`.

At each start the two are compared: what only one has goes to the other, and where they differ
the file counts. The index counts where it was written to alone: by a release that does not know
the files (up to 1.0.0-alpha.10), or while the folder of the upload was away. The log says for
how many observations something was put back into the index, and the audit trail has it as
`annotations_put_back`. A file that cannot be read is renamed to `annotations.unreadable.json`
(with a random part in the name if there is one already), and the log names the upload. The
index then writes a new one. The renamed file goes with the upload, and not before. How and why
is in [ADR-0043](../docs/architecture/decisions/0043-what-people-wrote-lies-beside-the-upload.md).

### Backups

The app is backed up while it runs. The Supervisor runs `backup-begin` in it before it copies
the files and `backup-end` after that (`addon/backup.sh`, which `backup_pre` and `backup_post` in
`addon/config.yaml` name).
In between the receiver writes nothing, so the index in the backup is whole, and the archive
and the list of nodes are of the same moment. An upload that is being stored is finished
first, for up to a minute. Reading goes on, and everything that would change something gets
`503 backup_running`, an export that was still being made too, because its line in the audit
trail cannot be written. A backup that begins while the receiver starts waits for it, for up to
a minute as well.

Both commands succeed whatever happens, because the Supervisor gives up the backup of the app
if one does not. If nobody says that the backup is done, uploads are taken again after half an
hour. If something was still being written after the minute, the log says so: the index in
that backup may have to be made anew. The same is true if the receiver is started again while
the files are being copied, because it does not know of the backup then.

After a restore the receiver starts as always. Uploads that were received since the backup are
gone, with the tokens of nodes that were added since.

**Copying `/data/receiver` in another way** while the receiver runs needs the same two commands
around it.

### Data from a newer release

These name the version of their format: the index (`wardrive.sqlite3`), the
upload nodes (`sources.json`), the saved searches (`saved_searches.json`), the
lookup lists (`lookup_lists.json`) and what was decided about findings
(`finding_decisions.json`). The archive has no version of its own and is
covered by the index's. An older format is brought up to date at the start. For the index that is
one transaction, so an app that is stopped meanwhile begins again. An index from before the
first release is treated like a damaged one. A higher version than this release
knows means that a newer release wrote the file, and the app was then replaced
by an older one. **This release leaves such a file exactly as it is.** Writing
it would drop, without a word, what only the newer release knows.

The receiver still starts, so that it can say what is wrong:

| Written by a newer release | What still works | What is refused |
| --- | --- | --- |
| The index | The upload nodes and saved searches are shown. The archive beside the index is not touched: nothing is indexed, quarantined or deleted from it, **so uploads past their period stay until the index can be used again** | Every upload, everything that shows or changes uploads, and changes to nodes and lookup lists, whose audit trail is in the index |
| The upload nodes | The nodes are shown as far as this release can read them. Uploads are shown, exported and deleted after their period | Every upload, because each one is counted in that file, and changes to nodes |
| The saved searches | They are shown and used | Changes to them |
| The lookup lists | They are shown and used | Changes to them |

An upload gets `503 data_from_newer_release` with `Retry-After: 3600`, so a node
keeps the file and sends it again. With a newer index only a node that gives a valid
token is told; with newer upload nodes every token is answered so, because this
release may not find all of them. The admin
socket answers what needs the data with the same code. `status` lists the parts
under `newer`, with the version found and the newest one known; the app shows
them as the set-up finding `STO-05` and in the support diagnostics.

There are two ways out. Installing that newer release, or a later one, keeps
everything. Restoring a backup of the app that was made before the newer release was
installed also removes every upload received since that backup. The version is read
again at the next start.

### Support diagnostics

`diagnostics` on the command line, `GET /v1/diagnostics` on the admin socket
and **Download support diagnostics** in the add-on's interface all give the
same JSON document. It is meant to be attached to a bug report, so it is built
on the assumption that it will be published.

| Section | What it holds |
| --- | --- |
| `versions` | Python, aiohttp, SQLite, the index schema, the processor type |
| `listener` | Port, whether TLS is configured, request limits, how many proxies are trusted, and the *kind* of bind address (`loopback`, `all_interfaces`, `one_address`, `named_host`) |
| `storage` | The limit on what is held, the reserve on the disk and the two retention periods |
| `events` | Whether first-seen events are on, and the per-upload cap |
| `process` | Uptime, uploads accepted and replayed since start, archive size, how much of the disk is free, and why uploads are refused, if they are |
| `nodes` | How many are registered and how many may upload |
| `newer_data` | For the index, the nodes, the saved searches and the lookup lists: the version found if a newer release wrote it, otherwise 0 |
| `retention` | The last run: when, its cut-off, whether it finished, what it removed |
| `index`, `quarantine`, `files` | Totals, and the size of the index file and its write-ahead log |

What it never holds: anything read from an upload (no device address, network
name, position, radio type or note), anything that names a node (no name, id
or token), and no path, host name or address of the machine.

- **Allow-listed, twice.** Every value is named in `diagnostics.py`; nothing
  is copied across from a larger structure. The add-on's interface applies its
  own list of names and kinds to what it receives before it hands the file
  over, so a field added here later does not reach a download unnoticed.
  Tests upload a capture with marked values, register a marked node, and
  check that none of the marks is in the document.
- **Never stored.** The document is built in memory for the request that
  asked for it. There is no bundle on disk for retention to forget or for a
  backup to pick up.
- **Recorded.** Each document made writes an audit row (`diagnostics_created`).
  The document says whether that row was written (`audited`).
- **Works when the service is unwell.** The index, the quarantine and the
  file sizes are read separately. One that cannot be read is `null` and named
  in `unavailable`; the rest of the document is still produced. The error
  itself is not put in the document or the log, only its class.

A copy of the captured data itself (an evidence export) is a different
operation with a different purpose. It is asked for separately, through
`POST data/export` with the `evidence` profile, confirmed and audited, never
folded into this one (review finding S3).

### Data API

The add-on's data views (`../docs/unified-ui.md`) read the index through the
same administration socket, under `/v1/data/*` (`data_api.py`). The socket is
owner-only and has no other authentication; the bridge is its only client.

| Route | Does |
| --- | --- |
| `GET stats`, `GET health` | Totals and counts; `PRAGMA quick_check` and the schema version |
| `POST reindex` | Recovery as at start (an archived upload missing from the index is indexed, a damaged one quarantined), then the archive size measured again; audited. Afterwards every file is compared with the digest that it arrived with, in the background |
| `GET rebuild`, `POST rebuild` | [The index made anew](#making-the-index-anew): body `{"confirm": "rebuild"}`, answered `202` at once; how far it is, and what came of it; audited |
| `GET uploads`, `GET uploads/<id>` | Upload rows (never the archive path) |
| `POST uploads/<id>/original` | The archived payload, as it arrived; the audit row (`upload_downloaded`) is written first and the download refused (500 `audit_not_written`) if it cannot be; 410 `archive_missing` when the index names a file that is gone |
| `DELETE uploads/<id>` | Body `{"confirm": "<id>"}`. Archive first, then the index rows, under the same lock as an upload; if the archive cannot be removed nothing is deleted (500 `archive_not_removed`); audited with the hash and record count |
| `GET observations`, `GET observations/<id>`, `PATCH observations/<id>` | Search and filters; one record with its original row; review state, note (2000 characters) and map exclusion, all three required, audited. With `upload_id` and `source_row`, both or neither, it is refused with 409 `observation_changed` if the number is that of another observation now: an index that is made anew numbers them afresh |
| `GET devices`, `GET devices/profile` | One row per address; every sighting of one address |
| `GET findings`, `GET findings/<key>`, `PATCH findings/<key>` | What the detection modules found, the latest first, filtered by `status` (one of them, `open` or `all`), `module` and `severity`; one with its reasons, other explanations, what is missing and its notes; and a `status`, a `note` or both. Kept in `finding_decisions.json` (mode 0600, atomic); audited without the text of the note. A file that cannot be read is answered 503 `decisions_unreadable` and never overwritten |
| `GET detection` | The modules, their rules, how each did since the start, and how many uploads wait |
| `GET sessions`, `GET audit` | Upload sessions; the audit trail, paged |
| `GET map/summary` | How many observations the filters leave on the map, and the rectangle they lie in. The observation filters apply to all three map routes, less paging and `has_gps` |
| `GET map/view` | One view: `south`, `west`, `north`, `east` (degrees; `west` above `east` crosses the 180th meridian) and `zoom` (1 to 19), all required. `items` (id, time, radio, detection, address, name, signal, position, review state) if at most `limit` (2,000) are in it, else `cells`: counts by area and technology. `in_view` is always everything that matches |
| `GET map/tracks` | The newest drives (10, at most 20) with a match in the same rectangle, each as line segments with its upload, time and length in metres; `more` if there are others. An upload that stays within about 100 m is not a drive. One such question is answered at a time |
| `GET searches`, `POST searches`, `PUT searches/<id>`, `DELETE searches/<id>` | Saved searches (`searches.py`): a name of 1 to 64 printable characters, unique ignoring case, and the observation filters (text values, checked as a live request), at most 50. Kept in `saved_searches.json` (mode 0600, atomic writes); entries are checked again when read and skipped if they fail; a file that cannot be read is answered 500 `searches_unreadable` and never overwritten |
| `POST export` | Body `{"format": "csv"\|"json"\|"geojson"\|"kml"\|"wigle", "profile": "share_safe"\|"evidence", "coordinate_decimals": 0-2 (share-safe only, default 2), "filters": {…}, "confirm": "evidence" (evidence only)}`. The matching observations, newest first, at most 10,000: [what is in them](#exports). `wigle` as share-safe is 400 `evidence_only`. Headers `X-Export-Sha256`, `X-Export-Rows` and `X-Export-Matched`: with fewer rows than matched, the others did not fit or have no place in the format. The audit row (`data_exported` / `evidence_exported`, with the SHA-256, filters and actor) is written first; if it cannot be, nothing is returned (500 `audit_not_written`) |
| `GET lookups`, `POST lookups`, `PUT lookups/<id>`, `DELETE lookups/<id>` | Lookup lists (`lookups.py`): the built-in ones and those added. Add takes a name, a kind, an HTTPS address on `raw.githubusercontent.com`, `gist.githubusercontent.com` or `github.com`, and the file's SHA-256 (`expected_sha256`, required). The file is fetched once with no redirects, at most 4 MiB after decompression, 30 s, no environment proxy; a digest that differs is 409 `lookup_pin_mismatch` and nothing changes. Update takes a new SHA-256 for the same address; remove needs `{"confirm": "<id>"}`. At most 16, kept in `lookup_lists.json` (mode 0600, atomic) and applied under the upload lock; each change audited |
| `GET signatures` | The classification rules in the order they are tried (at most 500 shown) with where each came from, the fingerprint of the lookup data in use and its counts, and the lookup data sets that have labelled observations |

- **Checked here too.** Unknown or repeated query keys, out-of-range numbers,
  malformed dates and labels are refused with `invalid_<name>`, whatever the
  bridge already checked. Pages hold at most 100 rows.
- **Who.** `X-Cookie-Jar-Actor`, when present, must be 32 hexadecimal digits
  (a Home Assistant user id); it is put into each audit row the request
  writes.
- **No searched text in the audit trail.** An export says which filters it used. For a
  searched text, which can be an address or a network name, that is a keyed digest
  (`query_hmac`: the first 32 hexadecimal digits of HMAC-SHA256 under the key in
  `audit_key.json`, over `wardrive-audit-search-v1`, a zero byte and the text in lower case
  without white space around it).
- **Payload path.** The original is found inside the archive root only: a
  symbolic link, at the entry or the payload, or anything other than exactly
  one `payload.*` regular file, is refused.
- **An upload that is being stored holds up no question.** Whoever reads takes no
  lock and sees the index as it was before that upload
  ([ADR-0040](../docs/architecture/decisions/0040-reading-the-index-takes-no-lock.md)).
  A change, such as a note, waits while finished rows are stored, and so does an export,
  an original or the diagnostics, for their entry in the audit trail. A deletion, for the
  removal of the file, a change to a lookup list and `POST reindex` wait until the upload is done.
- **Database errors** are answered 500 `index_error`; the log names the error
  class only.

### Exports

An export says what it is: the format `cookie-jar-observations`, its version (2) and the
profile. JSON says so beside the list, GeoJSON in the member `cookie_jar`, KML in the
`ExtendedData` of the document, and CSV in the columns `export_version` and `export_profile`
at the end of every row. The reasons are in
[ADR-0044](../docs/architecture/decisions/0044-an-export-says-what-it-is-and-can-be-read-again.md).

| Format | Observations | What is in it |
| --- | --- | --- |
| `csv` | All | Every column below. UTF-8 with a mark at the beginning, RFC 4180. An apostrophe stands before whatever a spreadsheet would run as a formula, also behind a semicolon, a tab, a line break or a space in a name. A number with three decimals has a fourth, a zero: where a point separates the thousands, a spreadsheet takes 54.512 for 54512 |
| `json` | All | `{"format", "version", "profile", "observations": […]}`, one observation on each line, with the columns that have something in them |
| `geojson` | With a position | RFC 7946. Every column that has something in it is a property; position and altitude are the point |
| `kml` | With a position | OGC KML 2.2: the name, the time, the kind, the maker and the signal |
| `wigle` | With a position, an address or the key of a cell, and a time | WiGLE's CSV 1.6 with its 14 columns. As evidence only. It is for a public map, so it has what the app's own map shows: no networks whose name asks not to be mapped, and nothing that is marked "Leave off the map". Names that a spreadsheet would run as a formula are left out too: the format has no mark for them. Nothing here sends a file to WiGLE |

A position of exactly 0, 0 is none: a receiver without a fix writes it. What an earlier
release stored and this one would not is in the original file only: a time that is none, a
company's number of more than 16 bits, and more than 64 services of one device.

A share-safe file leaves out networks whose name asks not to be mapped (`_nomap`,
`_optout`), with every record of their address, and has this of each column:

| Column | What it says | In a share-safe file |
| --- | --- | --- |
| `id`, `upload_id`, `source_row` | The numbers of the observation and its upload here, and its place in the upload | Nothing |
| `timestamp` | When it was heard | Rounded down to the hour |
| `technology`, `radio_type`, `record_type`, `source_collection` | The kind of radio, as it is taken here and as the source had it | As it is |
| `detection_category`, `classification_rule_id`, `classification_evidence` | What it was taken for, by which rule, and which fields that rule looked at | As it is, by a rule that comes with the receiver. `REDACTED` by any other: a rule of your own can be about one device, and have its owner's name |
| `classification_confidence` | How sure that rule is | As it is |
| `method`, `signature_code`, `signature_profile`, `sf_flags`, `spam_hint` | What the source said about its own detection | As it is |
| `vendor_name`, `vendor_registry`, `bluetooth_company_id`, `bluetooth_company_name` | The maker, by the lookup lists | As it is |
| `address_type`, `address_flags` | Whether the address is one that a device made up, or a group's | As it is |
| `auth_mode`, `channel`, `frequency`, `band`, `network_generation`, `mcc`, `mnc` | The network: its security, its frequency, the operator | As it is |
| `rssi`, `rsrp`, `rsrq`, `sinr`, `accuracy` | The signal, and how exact the position is | As it is |
| `latitude`, `longitude` | Where the receiver was | Rounded to 0, 1 or 2 decimal places |
| `mac`, `node_mac`, `vendor_prefix` | The address, that of the node, and the part of it that is the maker's | `REDACTED` |
| `ssid`, `rcois`, `serial` | The name, the roaming consortia, the serial number | `REDACTED` |
| `lac`, `tac`, `cell_id`, `enodeb_id`, `nci`, `pci` | The mobile cell. Public lists have the place of each | `REDACTED` |
| `manufacturer_id`, `manufacturer_data`, `service_uuids`, `service_data`, `advertising_data` | What a device says of itself, as the source had it | `REDACTED` |
| `service_uuid_names` | The Bluetooth services, by the lookup lists | Those with a name there |
| `altitude` | The height | Nothing |
| `note`, `review_status`, `map_excluded` | What somebody wrote or set in the app | Nothing |

Its rows are in the order of what they say then, and not in the one in which things were
heard. That lowers the risk that somebody is recognised and does not end it: a share-safe
file is still personal data. An export has at most 10,000 rows, and ends earlier when their text
reaches 32 Mi characters or the file 60 MiB. Two things of the index are in no file: the
record as the source had it, which is in the original upload, and the number of the set of
lookup lists that named the maker.

#### A file that is uploaded again

A CSV or JSON export can be uploaded like any other file, to this receiver or another. What
was heard is then the same in every column, the apostrophes are gone again, and what the
observation was taken for stands, also where this receiver has no such rule. The names of
makers and services are looked up in the lists of this receiver. Notes, review states, map
settings and the numbers in the file stay behind. What a share-safe file hides is nothing;
of the maker it says the name, which stands as it is there.

A file with another version is refused with `400 unsupported_export_version`. A spreadsheet
that saves a table can write times and numbers in the way of its country, take the number of
a company (`00E0`) for one of its own, or leave columns out: such a file is refused with
`400 export_was_changed`, instead of being read without them. It can also take the zeros off
the front of `mcc` and `mnc`, which nothing shows. A file
from before there was a version (up to 1.0.0-alpha.10) is read by the names of its columns,
like the file of any other program.

Ten thousand ordinary observations are about 5 MB as CSV and 9 MB as JSON; with much
advertising data a file can be larger than an upload may be (`max_payload_mib`).

### Configuration

```toml
[ingest]
host = "127.0.0.1"            # default; an IP address to bind
port = 8443
tls_cert = "/ssl/fullchain.pem"   # serve TLS directly (both or neither)
tls_key = "/ssl/privkey.pem"
certificate = ""              # for the status: own, ssl or ssl_missing (addon/receiver.sh)
require_https = true          # default
trusted_proxies = []          # CIDR ranges whose X-Forwarded-* are believed
max_payload_mib = 10          # 1 to 100
max_concurrent = 2            # 1 to 8 uploads in memory at once
aggregate_per_minute = 120    # 10 to 600
body_timeout = 120            # seconds, 5 to 900

[storage]
data_dir = "/data/receiver"
max_archive_mib = 8192        # 64 to 102400; the archive and its index together
min_free_mib = 2048           # 0 to 102400; left free on the disk
retention_days = 14           # 1 to 365; uploads older than this are deleted
remember_devices_days = 0     # 0 to 3650; devices outlive their uploads, without where
quarantine_days = 14          # 1 to 365; unreadable archives are deleted after this

[admin]
socket = "/run/wardrive-receiver/admin.sock"

[events]
first_seen = false            # default; first-seen device events for Home Assistant
max_per_upload = 20           # 1 to 100; the rest are counted, not kept
home_assistant_details = false # default; senders by name, and new findings
```

`[events] first_seen` makes each accepted upload ask the index which of its
devices are new (`first_seen.py`) and keep a pseudonymous event for each, in
memory, for the bridge to take (`POST /v1/events/first-seen/take`, at most 50
at a time; taking removes them). An event names the device by an HMAC of its
address under a key the receiver creates once in `first_seen_key.json`
(mode 0600); it never holds the address, network name, position or node. A
key file that cannot be read turns the events off and is never replaced. At
most 500 events wait; more are counted and reported as omitted. The status
answer's `first_seen_events` (1 or 0) says whether they are produced.
Published, they sit in Home Assistant's recorder outside this retention
(`../docs/mqtt-topics.md`), which is why the switch is off by default.

`[events] home_assistant_details` lets the bridge ask how each sender is and which findings
are new (`home.py`, `POST /v1/home-assistant/take`; taking removes the findings). The answer
has the senders' names, a state, a time and counts, and of a finding the rule and its ratings:
nothing that was heard. The status answer's `home_assistant_details` says whether it is on.

With `require_https` on, the service will not start unless it has a
certificate or a trusted proxy: a listener that could never accept an upload is
a misconfiguration, not a secure default. A renewed certificate is picked up
within five minutes without a restart.

Behind a reverse proxy, list the proxy in `trusted_proxies`. Only then are
`X-Forwarded-For` (right-most address that is not itself a proxy) and
`X-Forwarded-Proto` (last value) used; from anyone else they are ignored. A
range that would trust every address is refused. RFC 7239 `Forwarded` is not
read.

### Known limits

- Taking a file apart is CPU-bound and runs in a worker thread of this process. Uploads
  are stored one after the other, so a large one makes the next one wait. That is why
  the receiver is not in the bridge's process: it cannot stall node control.
- Memory: the service takes about 50 MiB. While it stores an ordinary export of 10 MiB it
  takes about 30 MiB more for CSV and 60 for JSON. Files made to take as much as they can
  took up to 160 MiB more, and two at once 165 (measured on 64-bit x86). A body waits in
  memory for its turn, so add `max_concurrent` × `max_payload_mib` when you raise either.
- Idle and half-sent connections are closed after 15 seconds, which needs
  aiohttp 3.14.4 or newer (`requirements.txt`, and a test pins it). There is no
  cap on the number of simultaneous connections; for exposure to the internet,
  put a reverse proxy in front.
- An upload that says nothing about who or where, and was accepted by an earlier release,
  stays like any other. What a release reads better than the one before shows in the
  observations of new uploads. To have a file that is there already read anew, delete the
  upload and send it again.
- Retention frees space inside the database file for reuse but does not shrink
  the file. [Making the index anew](#making-the-index-anew) does.
- The numbers of observations are others after the index was made anew. A page of the app that
  was open meanwhile has to be loaded again.
- SQLite can leave a copy of a single entry, such as an address or a network name, in the
  unused part of a page of the index file. It has no time or position beside it, and goes
  when that page is used again.
- On flash storage or a copy-on-write filesystem the
  medium itself may keep old blocks. Disk encryption is the control for that,
  and is outside this service.
- A purge that keeps failing on the same upload holds up the uploads behind
  it. It is visible in `status` and the log, and in Home Assistant as the
  "Retention problem" entity (`../docs/mqtt-topics.md`), which is what an
  alert should be built on. Let it cover "unavailable" too: without an index there are no
  counters, so the entity has nothing to say, and while
  [a newer release's index](#data-from-a-newer-release) is there nothing is
  deleted. The service raises no alert of its own.

## Still to come

The service runs in the add-on image as an optional second service, with node
management in the add-on's own interface (`addon/README.md`), and its counters
are Home Assistant entities, published by the bridge over MQTT discovery
(`../docs/mqtt-topics.md`). Support diagnostics are done (above), and so is the data API the add-on's
data views use (above), with the evidence export that diagnostics were split
from (S3) and the pinned lookup-list fetcher (S8). The indexed first-seen
lookup (S2) is done in the core (above), and first-seen events are published to Home
Assistant through the bridge when the owner switches them on (off by default,
`[events]` above), because such events sit in the recorder outside this
service's retention.

## Coverage

The receiver tests run under this repo's CI with a dedicated coverage gate
(`--cov=wardrive_receiver --cov-fail-under=83`). The floor sits below the
bridge's 85% and ratchets up as `database.py` and `enrichment.py` gain unit
tests. See `../docs/testing.md`.
