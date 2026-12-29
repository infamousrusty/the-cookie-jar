# Live data: sending while a device listens

A device that is on the network can hand over what it hears at once, instead of saving a file
and [uploading it afterwards](../receiver-upload.md). Both use the same port, the same token
and the same archive, and a device may do both.

The lines are [device lines](device-lines.md).

## With the sender

`receiver/tools/cookie_jar_send.py` takes lines from a program or a board and does everything
described below. It is one file and needs Python 3.9 or later and nothing else. Copy it to the
machine that listens, together with the certificate from **Upload nodes**:

```bash
export COOKIE_JAR_TOKEN=…
my-scanner | python3 cookie_jar_send.py https://192.0.2.10:8443 \
  --certificate cookie-jar-receiver.pem --program my-scanner
```

- What is not confirmed stays in memory, up to 200,000 lines, and is sent when the link is
  back. A line that has no time gets the time at which it was read, so it is right afterwards.
- What a board prints between its lines is left out and counted.
- Leave `--certificate` out if the receiver has a certificate for a public name.
- It ends with 0 when all was confirmed, with 1 when lines were lost or are still to send, and
  with 2 when the receiver will not have it: a wrong token, another certificate.

## With a board

The project's own [listener](../devices/listener.md) for the ESP32-C5, C6 and S3 does it by
itself, over Wi-Fi.

## Without either

### Opening the link

A WebSocket ([RFC 6455](https://www.rfc-editor.org/rfc/rfc6455)) at
`wss://<host>:<port>/api/biscuit_wardrive/v1/live`, with the header
`Authorization: Bearer <token>`. Until it is open, the answers are those of
[an upload](../receiver-upload.md#when-it-does-not-work), and one more: `426
websocket_expected` for a request that asks for no WebSocket.

Before that, a `GET` at the upload path says in `lines_versions` which versions of the lines
the receiver reads. A receiver without that name has no live link.

### What is said

Every message is one JSON object, as text. The device begins:

```json
{"schema":"cookiejar.lines","v":1,"t":"hello","session":"Yk3v9sQ0bT7uXw2e","fw":"my-scanner","ver":"1.0"}
```

`session` is a random text of 16 to 64 letters, digits, `-` and `_`, which the device makes
when it starts and keeps until it is done. The receiver answers:

```json
{"t":"welcome","next":null,"max_lines":500,"max_bytes":262144,"kinds":["wifi","ble","…"]}
```

Then the device sends one batch after the other and waits for each answer:

```json
{"t":"lines","n":0,"lines":[{"t":"wifi","ts":1790000000000,"mac":"02:00:00:00:00:01","rssi":-61}]}
```

```json
{"t":"stored","n":0,"kept":1,"thinned":0,"skipped":0}
```

`stored` is said when the batch is on the disk. From then on the device can forget it: what
was confirmed is still there after a power cut. `kept` lines were written, `thinned` were
[repeats](#what-is-kept), `skipped` were not understood.

With `{"t":"end"}` the device says that it is done, and the receiver answers `{"t":"ended"}`
and closes. Without it, nothing is lost either; the last lines only take up to five minutes
longer to appear under **Data**.

### After a lost link

The device opens another link with the **same** `session`. `next` in the welcome is the number
that the receiver waits for:

- It is the number of the batch that was not confirmed: send it again.
- It is one more: the batch had arrived, and only the answer was lost. Go on with the next.
- It is `null`: the receiver does not know the session, because nothing came for 24 hours or
  nothing had arrived. Send what is not confirmed, with any number.

A batch with a number that was confirmed before is answered with `stored` and three zeros, and
not written again. So a device that ignores `next` and simply repeats is right as well.

### When something is refused

```json
{"t":"refused","code":"backup_running","after":60,"next":7}
```

With `after`, the same batch can be sent again after so many seconds, on the same link or a
new one. Nothing of it was stored. Without it, sending the same again is of no use, and the
receiver closes the link, except after `not_the_next_batch`, where `next` says which to send.

| Code | |
| --- | --- |
| `backup_running`, `storage_error`, `archive_quota_exceeded`, `insufficient_disk_space`, `too_many_sessions` | Later |
| `not_the_next_batch` | A number was left out |
| `no_hello`, `unsupported_lines_version`, `invalid_session`, `invalid_line` | The first message was not a first line |
| `invalid_json`, `text_expected`, `unknown_message`, `invalid_batch`, `too_many_lines` | The message was none of these |

The receiver closes with one of two numbers of its own: `4401` when the token was withdrawn,
exchanged or paused, and `4409` when another link was opened with the same token. After
either, do not simply try again.

### Limits

500 lines and 256 KiB in a message, 1,024 bytes in a line, ten batches a second for long, one
link for a token and 32 for the receiver. A batch every two seconds is a good measure. A
device that is faster is not refused but read more slowly. The receiver sends a WebSocket
ping every 30 seconds, and closes when nothing answers.

## What is kept

A radio reports the same device many times a minute. Of each, **one line a minute** is kept,
with how often it was heard in `n`. A line is kept sooner when the signal is at least 10 dB
stronger, or the sender has moved by at least 25 metres. For aircraft it is one line in
15 seconds, for ships and sensors one in 30.

The lines of a session are put into the archive every five minutes, or every 2 MiB, as one
upload from that device. From then on they are like any other: under **Data** and on the map,
in exports, deleted by age.

A device that listens all day would fill the archive. When archive and index reach 90 % of
their limit, the **oldest live data** goes to make room. A file that somebody uploaded stays
until its time is up. The audit log has each one that went (`live_made_room`).

A device can be [remembered](../architecture/decisions/0094-one-record-for-each-device-and-ten-kinds.md)
for longer than that, without where it was: set `receiver_remember_devices_days` in the app.

## What is not

- Whatever the format does not name is not stored.
- Lines about people's devices that look for a network (`STA`, `PROBE`) have no kind here, as
  in a [recording](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#what-a-file-may-be).
- The receiver sends no commands over this link. It only confirms.
