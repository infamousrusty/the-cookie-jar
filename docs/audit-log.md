# The audit log

What was asked of a Biscuit or another board, by whom, and what came of it. The app and the Home
Assistant integration each keep one, in the same format, one JSON object a line.

| Which | Where |
|---|---|
| The app | `/data/biscuit-audit.log` in the app (`attacks.audit_log` for a standalone bridge) |
| The integration | `biscuit-audit.log` in Home Assistant's configuration folder |

The same lines are in the log of the app and in Home Assistant's own, an attack as
a warning, everything else for information (Home Assistant shows those only when
its logger is set to).

A command is in the log of the half that has the Biscuit. The app notes one for a
Biscuit behind Home Assistant only when it did not get there, or when it is not
known whether it did.

## What is on record

Every command that attacks, transmits, captures handshakes or packets, or manages
the Biscuit, whether it was sent or refused; what is done with a
[capture window](unified-ui.md); who switches the app's debug log on or off or saves it;
and the acceptance of the terms. A scan that only
listens is not, and neither is stopping one, nor the stop that the app or the integration
sends by itself before it closes a connection
([ADR-0047](architecture/decisions/0047-stop-what-was-started-before-letting-go.md)).

- **Before it is sent.** A command leaves an `attempt` before it goes out, and
  `sent` or `failed` after, with the same `id`. An attempt without either means
  that the app or Home Assistant ended in between.
- **An attack that cannot be put on record is not sent.** It waits until its attempt
  is on disk, for two seconds at most, and is refused with `audit_unavailable`
  otherwise: the disk may be full. Nothing else waits for the disk, a stop least of
  all. When one of those records cannot be written, that is in the log of the app or
  of Home Assistant, and so is the record.
- **Another board** follows the same rules. All that the app asks of one today only
  listens, so nothing of it is here. Without a log to write to, the app would send a
  board nothing else.
- **No password.** The Wi-Fi password that two of the portal commands take is
  `(hidden)` here, in a capture window, and in what the app and the integration log
  and answer. It goes to the Biscuit only. Home Assistant itself, though, may keep
  what an action was called with in its recorder, and shows every message and every
  write over Bluetooth in its debug log when that is on: run those two from the app's
  page instead.
- **An active scan that is repeated is counted.** Scans that take turns start every
  few minutes for as long as somebody leaves them on. One that ends as the same scan
  did within the last hour is not written, and neither is a refusal over and over; the
  next record has their number in `repeats`. The number is lost when the app or Home
  Assistant ends before there is a next one. Attacks, captures and what manages the
  Biscuit are never counted, but written each time.

An empty line means nothing; it can come about when two programs write at the same
moment.

## The fields

| Field | |
|---|---|
| `v` | The version of this format, `2`. Lines without it are from before, and stay as they are: `ok` and `attack` are `event` and `class` now, `ble` is `frame`, and `connected` or `address` is `device` |
| `id` | The same in all records of one command |
| `ts` | When, in UTC |
| `event` | What became of it, below |
| `node` | The app's node id. Empty when the Biscuit is one that Home Assistant is connected to |
| `device` | The Bluetooth address of the Biscuit. For a command that did not reach Home Assistant, the id that the device has there. For another board, and for `board.open` and `board.send`, its address or serial port |
| `command` | The key in the [command catalogue](command-catalogue.md), or `capture.start`, `capture.read`, `capture.stop`, `capture.clear`, `board.open`, `board.send`, `debug_log.on`, `debug_log.off`, `debug_log.download`, `keep.on`, `keep.off`. For another board the name of what it was asked for, such as `net.port.scan` |
| `class` | `active`, `managing`, `attack`, `passive` (a scan that captures), `capture`, `debug` or `receiver` |
| `source` | Who asked, below |
| `user` | The id that Home Assistant gives the user, or `null` |
| `frame` | What the Biscuit was sent. For another board what it was asked for, with the settings: each firmware has its own words |
| `detail` | Why it was refused or failed, or more about a capture window |
| `repeats` | How many like this one came before it and were not written. Only when there were any |

The acceptance of the terms adds what the [ledger](legal-interlock.md) holds:
`region`, `terms_version`, `terms_sha256`, `accepted_by` and `record_hash`.

## What became of it

| Event | |
|---|---|
| `refused` | It was not sent. `detail` says why |
| `attempt` | It is sent next |
| `sent` | The Biscuit was given it. Whether it did it is not known here |
| `failed` | It was not sent after all, or it is not known whether it arrived |
| `done` | The app or the integration did something itself: a debug log, a capture window |
| `terms_accepted` | Somebody accepted the terms |

## Why it was not sent

Most of what stands in `detail` is the error that the command was answered with
([MQTT](mqtt-topics.md), [the interlocks](legal-interlock.md)). These say more:

| Detail | |
|---|---|
| `stopped_meanwhile` | Somebody pressed Stop, or released the Biscuit, before the command went out: while an attack waited for the terms, for its record or for the connection, or while a command from the app was still waiting its turn |
| `loaded_anew` | The Biscuit was loaded anew in Home Assistant while the attack was waiting, which saving its options does |
| `not_loaded` | It was not loaded there |
| `cancelled` | The action was called off, by an automation that was started again for one. Whether the command arrived is not known |
| `withdrawn` | The app's page had stopped waiting for its turn |
| `confirmation_required` | The app's page asked for a command that changes the Biscuit for good, without its confirmation, or a confirmed one without the Biscuit it was for |
| `other_biscuit` | It was meant for a Biscuit that the app's own Bluetooth was no longer connected to |
| `admin_required` | The action was called by somebody who is not an administrator |
| `send_failed` | The Biscuit could not be reached, or the link failed |
| `not_allowed` | The app wanted to send a board a line that is not on the [list of what receives](devices/transit.md#the-relay-in-home-assistant). That should never happen: please report it |
| `not_seen` | No link to a board: no Bluetooth adapter or proxy hears it |
| `passive_only` | The same: only proxies that make no connections hear it |
| `connect_failed` | The same: it did not answer |
| `home_assistant_too_old` | The same: serial ports of ESPHome devices need Home Assistant 2026.5 |

## Who asked

| Source | | Is the user known? |
|---|---|---|
| `interface` | The app's page, for the Biscuit on the app's own Bluetooth | Yes, except on a standalone bridge |
| `proxied` | The app's page, for a Biscuit behind Home Assistant | Yes, as the app says it, since Home Assistant knows the app only. Not for reading, stopping and clearing a capture window, which the app also does by itself, nor for a stop that is sent before the app has asked Home Assistant for its Biscuits |
| `action` | An action of the integration | Yes; `null` is an automation |
| `button` | A button of the integration | No |
| `mqtt` | A message on the command topic | No: whoever could publish there |

For the terms it is where they were accepted: `ha_integration` or `bridge_cli`.

## It is personal data

A user id is a pseudonym, and Home Assistant can tell whose it is. A command can name
somebody's network or device. Treat the file as confidential: a new one can be read
by its owner only. What is kept how long is in
[data protection](legal-compliance.md#what-is-stored-where-and-for-how-long).
