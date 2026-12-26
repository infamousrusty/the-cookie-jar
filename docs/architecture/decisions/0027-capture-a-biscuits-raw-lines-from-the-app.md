---
status: accepted
date: 2026-12-24
deciders: infamousrusty
---

# 0027. Capture a Biscuit's raw lines from the app, redacted before anyone sees them

## Context and problem statement

A decoder is only as good as the lines it was written against. The adapters'
test samples are written from documentation, and some firmwares (ESP32
Marauder's scan output) have no documented format at all. Real lines are
needed, and only the operator has the hardware.

Those lines are personal data: the names and addresses of every network and
device in range, sometimes positions. The owner's rule (2026-12-24) is that
personal data is always pseudonymised, and that they are asked when there is
doubt. The owner also wants the tool on the Home Assistant host, reached
through the app, and not as a script on a computer.

The first source is a Biscuit that Home Assistant is connected to, because
that is the common set-up. The Biscuit takes one Bluetooth central at a time
and the `biscuit_recon` integration is it, so only the integration sees the
lines. [ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)
deliberately keeps what a Biscuit observed out of its commands. This record
adds one narrow, bounded exception to that.

## Decision drivers

- Nothing leaves the host unless the operator has looked at it and chosen it.
- A mistake in recognising a line must hide too much, never too little.
- No raw line on disk, in a log, in the browser or in a download.
- Off by default, administrator only, audited, bounded in time and size.
- Other sources (a serial board) can be added without new redaction or review
  code.

## Considered options

1. **A tap in the integration, redaction and review in the app.**
2. **Mark what looks personal and let the operator reveal the rest.** The same
   route, with a redaction that searches for addresses and names.
3. **Home Assistant's diagnostics download.** It exists and is redacted, but it
   is one observation of each kind, already parsed.
4. **Debug logging.** Raw lines in `home-assistant.log`, on disk and in
   backups.

## Decision outcome

Chosen option: 1.

**The tap** (`custom_components/biscuit_recon/capture.py`). Five WebSocket
commands, `biscuit_recon/capture/start`, `status`, `fetch`, `stop` and `clear`,
each for administrators only. One window at a time for each Biscuit, holding
whole lines before they are parsed, and the commands sent. The integration
enforces its own ceilings whatever it is asked for: 5 minutes, 5,000 lines,
512 KiB, and the lines dropped 3 minutes after the window ends or when the
integration unloads. Start, stop, clear and the first read of each window are
written to the audit log, without content. The start is on record before the
window opens, and a refused one is on record too.

**The app** (`bridge/biscuit_bridge/capture/`). Off unless the app option
`capture_enabled` is on; without it every route but the one that says so
answers 404. The app's own time is shorter: 2 minutes. It takes as many lines
as the integration gives (2,000 lines and 256 KiB until 2026-12-26, which cut a
one-minute Bluetooth capture short), and forgets them after 15 minutes. A
capture that was cut short says so on the page and in the file. Each line is redacted as it arrives, so the app
never holds a raw capture, and Home Assistant's copy is cleared when the
window ends. A capture may run one of two passive scans. The app's server starts
it and sends `stopscan` at the end, so a closed browser does not leave a scan
running. Since 2026-12-26 it does so 5 seconds before it closes the window, so
that a capture shows whether the Biscuit stops. If Home Assistant does not confirm that, the page says so.

**Redaction is an allow-list** (`capture/redact.py`). A word survives only when
it belongs to the protocol's own vocabulary, which comes from the parser and
the command catalogue. Everything else is replaced: an address by a synthetic
one, a name in a known field by a keyed hash, any other word by `X`, `x` and
`0`. A number survives only where the format of the line says what it is: the
channel and signal strength of a record, a status code, the telemetry version.
Short numbers were kept anywhere at first, and a row of them turned out to be
enough for an address, a telephone number or a name in hex. The same address gets the same stand-in throughout one capture, so a
device can still be followed from line to line. The key is random, is held in
memory and is gone with the capture, so two captures cannot be matched and a
stand-in cannot be reversed by trying every address.

**Review.** A line in which something had to be masked without knowing what it
was is marked and starts unticked. The operator sees exactly what the file
would hold, and picks. There is no way to reveal the original, for anyone.

### Why not the others

- **Search and reveal** fails open. The first draft of this feature was built
  that way and showed why: an address straight after a prefix was missed, and
  opting a line in published the name on it.
- **Diagnostics** stays the right thing to attach to a bug report. One parsed
  observation does not show a decoder what it will meet.
- **Debug logging** writes personal data to disk and into backups.

### Consequences

- Good: real transcripts for the adapters' tests, from the operator's own
  hardware, without a computer or a cable.
- Good: a source is one small class (`CaptureSource`). A serial board brings
  its own and inherits the limits, the redaction and the review.
- Trade-off: a decoder author sees the shape of an unknown word and not the
  word. When a new firmware prints a useful keyword, it is added to the
  vocabulary in a reviewed change.
- Residual risk: structure survives by design. Signal strengths, channels,
  timing and the length of an unknown word or number are kept, as is a name outside a known field when it happens to be a protocol
  word such as `flipper`. They identify nobody on their own; the review step is
  there for what they might say together.
- Residual risk: while a window is open and for 3 minutes after it, raw lines
  are in Home Assistant's memory and any Home Assistant administrator can
  fetch them. An administrator can already read the last observation of each
  kind from the entities.
- Residual risk: `capture_enabled` turns the app's side on and off, and not the
  integration's five commands. Those answer any Home Assistant administrator,
  and any app that Home Assistant gives administrator access to its API, with
  the raw lines. An option in the integration would add a second switch to
  forget and no protection, since the same administrators could turn it on.
  The audit log is the control: it shows every window and that it was read.

## More information

- Amends [ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md):
  its state commands still carry nothing a Biscuit observed.
- Tests: `tests/ha_integration/test_capture_buffer.py`,
  `test_websocket.py` and `test_capture_in_app.py`;
  `bridge/tests/test_capture_redact.py`, `test_capture_service.py` and
  `test_capture_routes.py`.
