# Uploading to the receiver

For whoever builds or configures something that records a drive and sends it afterwards: a
board, a phone, a script. The first half is how to do it; the second half is
[the interface](#the-interface), with every answer. How the receiver stores, keeps and
deletes what it gets is in
[its own description](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md).

A device that is on the network while it listens can send at once instead, with the same token:
[live data](ingest/live-data.md).

## Before the first upload

In the app, by an administrator:

1. **Switch the receiver on** under **Upload nodes**
   ([how](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md#the-upload-receiver)).
   It speaks HTTPS and nothing else.
2. **Add the node** under **Upload nodes**. Its token is shown once. Each node gets its own,
   so that one can be withdrawn without the others.

The node needs three things: the address `https://<host>:<port>/api/biscuit_wardrive/v1/ingest`,
its token, and a way to check the receiver's certificate. **Upload nodes** shows all three.

The receiver makes its own certificate, unless the administrator gave it one. No list has it,
so the node is told which one it is, and then trusts that one and no other. That is a stricter
check than a website gets, and it works with a number for an address. Most programs can do it:

| Program | How |
| --- | --- |
| `curl` | `--insecure --pinnedpubkey "sha256//…"`, with the fingerprint from the page. `--insecure` leaves out the public list and the name; the fingerprint is still checked, and with another key `curl` stops before it sends anything |
| Python | `ssl.create_default_context(cafile="cookie-jar-receiver.pem")`, and `check_hostname = False` on it: the file is the whole list |
| ESP-IDF (from its documentation, not tried here) | `cert_pem` with the file, and `common_name` `the-cookie-jar.internal` |
| Cookie Jar Phone | The file, in its settings |

A certificate that the host got for its public name (Let's Encrypt) is checked like any
website's, without any of this. Never switch the check off and leave it at that: the token
would go to whoever answers.

A program that can do neither is no node. Save its file, and add it in the app under
**Uploads**.

## Send one file

```bash
curl --fail-with-body \
  --insecure --pinnedpubkey "$FINGERPRINT" \
  --header "Authorization: Bearer $TOKEN" \
  --header "Idempotency-Key: $(sha256sum drive.csv | cut -c1-64)" \
  --header "Content-Type: text/csv" \
  --data-binary @drive.csv \
  "https://homeassistant.example:8443/api/biscuit_wardrive/v1/ingest"
```

```json
{"status": "accepted", "upload_id": "9f0c…", "records": 2, "skipped": 0, "format": "csv",
 "sha256": "5d41…"}
```

The receiver has the file on its disk and in its index when it says so. Under **Data** in
the app it is there at once.

A node can ask first whether it is welcome, with `GET` and the same `Authorization`
header. The answer says how large a file may be and how many the node may send in an hour.
It uses up none of them.

## What a file may be

One request is one file. The receiver looks at the file to see which it is:

| Format | What it is | `Content-Type` to send |
| --- | --- | --- |
| WiGLE's CSV, or another table with a line of column names | `MAC`, `SSID`, `CurrentLatitude` and so on. WiGLE's own first line (`WigleWifi-1.6,…`) may stand before it | `text/csv` |
| A recording of a Biscuit | Its lines as it printed them: `DATA:AP:…`, one to a line | `text/plain` |
| JSON | A `biscuit-observations` file, a list of records, an export of this receiver, or [findings of the phone app](https://github.com/infamousrusty/the-cookie-jar/blob/main/phone/README.md) | `application/json` |
| [Device lines](ingest/device-lines.md) | One JSON object a line, for own boards and scripts | `application/x-ndjson` |

A file has to say who was heard, or where. Send the bytes as they are: a compressed body
(`Content-Encoding`) and a form upload (`multipart/form-data`) are refused.
[Every detail of the formats](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#what-a-file-may-be).

**How much.** 10 MiB and 100,000 records in a file; split a longer drive, for example by the
day. 60 files an hour for a node, unless the administrator set another number.
[All the limits](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#limits-on-a-file).

## Send every file once, however often you try

A connection can break after the receiver has stored the file and before the node has read
the answer. So send an **`Idempotency-Key`** with each file, and the same one when you try
that file again: the receiver then answers `duplicate` instead of storing it twice. A digest
of the file is a good key. It is up to 200 visible ASCII characters. The same key with
another file is refused (`409`), so a counter that starts again at a reboot is a bad key.

Without a key, the same file sent twice is two uploads.

## When it does not work

What to do depends on the first digit, and on `Retry-After`:

| Answer | It means | What the node does |
| --- | --- | --- |
| `200` | Stored, or stored before (`duplicate`) | Marks the file as sent |
| `400`, `409`, `413`, `415`, `417` | This file, or this request, will never be taken | Keeps the file, stops trying it, and tells somebody. The code says what was wrong |
| `401` | The token is not one of this receiver's | Stops. After 20 failures in a minute the address is locked out, and then a good token is refused as well (`429 too_many_failed_attempts`) |
| `403 https_required` | The request did not come over HTTPS | Stops. The address is wrong, or a proxy in between is not on the receiver's list |
| `408`, `429`, `500`, `503`, `507` | Not now | Tries again, the same file with the same key, **not before `Retry-After`** seconds have passed. Nothing was stored |
| No answer | Unknown | Tries again later, with the same key |

Wait longer after each failure without a `Retry-After`: a minute, then two, four, up to an
hour. A node that tries every second is locked out or runs into its hourly number.

The file stays on the node until the answer is `200`. The receiver deletes uploads by age
(14 days unless set otherwise), so it is no place to keep the only copy.

## What the node must not do

- Keep the token where others can read it, or put it into an address, a file name or a log.
- Accept any certificate. `curl --insecure` without `--pinnedpubkey` does that.
- Send to an address that it was given over the air.

A token that may have been seen is replaced under **Upload nodes** (**Rotate**). The old one
stops working at that moment, also for a file that is on its way.

## The interface

One path on one port. There is nothing else to find there: every other path and method is
`404` or `405`.

### `POST /api/biscuit_wardrive/v1/ingest`

| Header | |
| --- | --- |
| `Authorization: Bearer <token>` | Needed. Exactly one such header |
| `Content-Type` | `application/json` makes the receiver read JSON and nothing else. With any other, or none, the file says what it is |
| `Content-Length` | Send it. A file that is too large is then refused without being read |
| `Idempotency-Key` | Recommended. 1 to 200 characters from `!` to `~` |
| `Expect: 100-continue` | Answered once the node is let in, so a node that waits for it never sends a file in vain |
| `Content-Encoding` | Must be absent or `identity` |

The body is the file. It has to arrive within 120 seconds.

**`200`**, as JSON:

| Field | |
| --- | --- |
| `status` | `accepted`, or `duplicate` for a key that was used before with the same file |
| `upload_id` | The name of the upload here. With a key it is the same each time for the same node and key |
| `records` | Observations that were read from it |
| `skipped` | Lines of a recording that held no observation. 0 for the other formats |
| `format` | `csv`, `json` or `biscuit_stream` |
| `sha256` | Digest of the bytes that were stored. Compare it with your own |

**Every other answer** is JSON as well: `{"error": "<code>"}`. The connection is closed after
it. The codes, in the order in which the receiver checks:

| Status | Code | When | `Retry-After` |
| --- | --- | --- | --- |
| 403 | `https_required` | Not over HTTPS. Nothing else is looked at | |
| 429 | `too_many_failed_attempts` | 20 failures in a minute from this address (for IPv6, from its /64) | Yes |
| 401 | `unauthorized` | No token, more than one, or not a token of this receiver | |
| 503 | `data_from_newer_release` | A newer release of the app wrote the receiver's data | 3600 |
| 503 | `index_damaged` | The index has to be made anew by an administrator | 3600 |
| 503 | `index_being_rebuilt` | That is being done | 120 |
| 503 | `backup_running` | The app's files are being copied for a backup | 60 |
| 507 | `not_enough_disk_space` | The file would leave too little of the disk free | 600 |
| 429 | `source_quota_exceeded` | This node's number for the hour is used up | Yes |
| 429 | `receiver_rate_limited` | More than 120 requests a minute to the receiver as a whole | Yes |
| 503 | `busy` | Two uploads are being stored already | 5 |
| 503 | `quota_state_unavailable` | The receiver could not write down that the node sent something | 5 |
| 400 | `invalid_idempotency_key` | The key is empty, too long, or has a space or another character outside `!` to `~` | |
| 415 | `content_encoding_not_supported` | A `Content-Encoding` other than `identity` | |
| 413 | `payload_too_large` | Larger than the receiver takes | |
| 417 | `expectation_failed` | An `Expect` header that is not `100-continue` | |
| 408 | `body_timeout` | The file did not arrive in time | |
| 400 | `incomplete_body`, `empty_payload` | The connection broke, or there was no file | |
| 401 | `unauthorized` | The token was rotated or revoked while the file was on its way | |
| 409 | `idempotency_key_reused` | This key came with another file before | |
| 415 | `unsupported_content_type`, `multipart_not_supported_by_single_payload_parser` | A form upload, or a file that is no text and does not say what it is | |
| 400 | Any other code | What was wrong with the file: `no_supported_records`, `too_many_records`, `invalid_json`, `stream_line_too_long_<line>` and others. The name says it, and [the limits](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#limits-on-a-file) list those about size | |
| 507 | `archive_quota_exceeded` | The receiver holds as much as it may | 3600 |
| 500 | `storage_error` | The file could not be written. Nothing of it is kept | |

A code is letters, digits and `_`. New ones can come with a release; go by the status for what
to do, and show the code to a person.

### `GET /api/biscuit_wardrive/v1/ingest`

The same headers and the same refusals up to `receiver_rate_limited`, without the node's
hourly number. **`200`**:

```json
{"status": "ok", "max_payload_bytes": 10485760, "quota_per_hour": 60, "phone_versions": [1],
 "lines_versions": [1]}
```

`phone_versions` has the versions of [the phone app's](https://github.com/infamousrusty/the-cookie-jar/blob/main/phone/README.md)
format that this receiver reads. One without it stores such a file as a record that says nothing,
so the app sends only to a receiver that names its version. `lines_versions` says the same of
[device lines](ingest/device-lines.md), and that there is a [live link](ingest/live-data.md).

### What every answer has

`Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and `Server: wardrive-receiver`.
No answer names a file, a path, the version of the software or another node.

### What changes, and what does not

The path has a version in it. Within `v1`, fields and codes are added and none is renamed or
taken away: a node reads the fields it knows and ignores the rest. Something that cannot be
done that way gets a `v2` beside it for at least one release.
