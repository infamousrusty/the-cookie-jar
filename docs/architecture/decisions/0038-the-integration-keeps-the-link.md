---
status: accepted
date: 2026-12-26
deciders: infamousrusty
---

# 0038. The integration keeps the link to a Biscuit

## Context and problem statement

A Biscuit that is set up in Home Assistant is reached through a Bluetooth adapter or
an active proxy. The integration connected once, when it was set up. When the Biscuit
was away at that moment, or its link was lost later, nothing connected again until
somebody sent a command. For a device that is carried about and switched off, that is
the normal case.

A Biscuit accepts one connection at a time, and is silent while it has one. So
whoever connects locks the others out: the phone app, another Home Assistant, and The
Cookie Jar app where it uses the Bluetooth of the same machine. An integration that
connects by itself must not take the Biscuit away from somebody who is using it.

## Decision drivers

- A Biscuit that is back in range is connected again without anybody doing anything.
- Nothing but a command starts a scan or an attack.
- Somebody who wants to use the phone app gets the Biscuit without switching anything
  off in Home Assistant, and need not remember to switch it on again.
- A proxy has few connection slots, and an attempt that fails holds one for more than a
  minute.
- What Home Assistant shows is so.

## Considered options

1. **The integration keeps the link**: it looks for the Biscuit while there is none,
   and connects when it hears it.
2. **Set-up fails while the Biscuit is away** (`ConfigEntryNotReady`), and Home
   Assistant tries it again.
3. **Connect for each command, and let go afterwards.**
4. **Leave it as it is**, and let an automation send a command.

## Decision outcome

Chosen option: 1 (`custom_components/the_cookie_jar/link.py`).

**Only the link is restored.** A scan that ran before may still run, and what it hears
arrives again. Nothing is sent to start one. Live results goes on with its turns by
its own rules ([ADR-0035](0035-listen-for-several-things-in-turns.md)).

**Set-up does not wait for the Biscuit.** Its device and its entities are there from
the start and say that there is no connection.

**When there is an attempt.** While there is no link, the integration looks every two
seconds at when the Biscuit was last heard by something that can connect to it. It
tries when the Biscuit has been heard since the last attempt, and is still heard three
seconds later. Whoever else wants it back has it by then, and it is silent. When an
adapter does not pass on that it heard the same thing again, there is still an attempt
once a minute for as long as Home Assistant lists the Biscuit.

Home Assistant can call an integration when a device is heard. In the oldest release
that is supported it does not when the device says the same as before, and a Biscuit
always says the same. Newer ones have `async_register_advertisement_callback`, which
does. The time at which a Biscuit was last heard is kept up to date in all of them,
which is why this looks at it.

**Pauses.** After a loss or a failed attempt there is a pause of one second, then two,
four and so on up to a minute, each a little shortened at random, so that two programs
that lost the same Biscuit do not keep on asking for it at the same moment. A link that
held for a minute starts that over.

**Whoever has it keeps it.** No connection of somebody else is ended, and none has
priority. Between the integration and the app on the same machine that holds only when
they use different adapters. On one adapter the host gives both the same connection,
and whichever lets go first ends it for both. The integration does not stay away from
a connection that the host already has. After a crash of Home Assistant its own is
still there and belongs to nobody, and it has to take that one up again.

**Release for 10 minutes** is a button on the device. It ends the connection and
leaves the Biscuit alone for that time, so that the phone app can have it. One that has
been silent for half a minute was taken, and one that is then heard for ten seconds is back:
it is connected again without waiting for the rest. *Link* is `pending` until then. When the
phone still has it after ten minutes the Biscuit is silent, and nothing happens until
it is let go. A command that is sent to it meanwhile takes it back, one from the app
included: whoever acts last decides. One that was still connecting when the release was
asked for goes out, and then the Biscuit is let go. A release also ends the turns of Live results,
since the next turn would take it back. What the Biscuit is doing goes on. It is not
stored: a restart of Home Assistant, and saving the Biscuit's options, end it.

**The option "Stay connected to the Biscuit"** is on. When it is off, the integration
connects to send a command and keeps that connection for as long as it lasts, as it
did before.

**What is shown.** *Link* and the app show a loss at once. *Connectivity*, and whether
the other entities are available, wait 45 seconds: most links are back by then, and an
automation that tells somebody about a Biscuit that has gone should not fire for those
that are. A connection that was ended on purpose is shown at once everywhere. While
there is a link the Biscuit counts as there, however long it has said nothing: an idle
one has nothing to say, and the radio notices a loss within seconds. A link that takes
no command is given up and made anew, also when nobody reports its end, as when the
host's Bluetooth service has crashed. *Last seen* has the time. Until now a Biscuit that left a command unanswered and had been silent for
two minutes was shown as gone, which was a guess.

*Scan state* is what the Biscuit was told last over the present connection. Without
one, and before the first command over a new one, it is `unknown`: what ran before may
still run. It used to say `idle`, on which an automation could take a scan for ended.

**A command that may have arrived is not called failed.** The app waits 30 seconds for
Home Assistant, which can take longer while it connects. After that, or when the
connection to Home Assistant ends in between, the app says that it does not know
whether the command arrived (`outcome_unknown`). It used to say that it had failed.

**Stop waits for nothing.** The app gives a Stop to Home Assistant at once, while the
command before it is still on its way. The integration carries out both in the order in
which they came, so the Stop is last. Under its earlier name (`biscuit_recon`, up to
1.0.0-alpha.9) it does not keep that order, so there the app gives the Stop once the
command before it was answered, as before. What was asked for in the app before the Stop
and is not on its way yet is not sent any more. In Home Assistant a Stop and a release
also call off an attack that waits for the connection.

### Why not the others

- **A set-up that fails** hides the device and every entity while the Biscuit is away,
  so nothing can say that it is. Home Assistant tries again after up to ten minutes,
  or when it hears something new, which a Biscuit never says. It would also do nothing
  for a link that is lost later.
- **A connection for each command** gets no results: what a scan hears arrives over
  the open connection.
- **An automation that sends commands** has to choose one that does no harm, and to
  know when.

### Consequences

- Good: a Biscuit that comes back is connected again within a few seconds of being
  heard, and Home Assistant needs no attention after a power cut.
- Trade-off: the phone app finds a Biscuit in range of Home Assistant taken. The
  message people see there is the vendor's and cannot say by whom. The quick start and
  the option's text name the button.
- Trade-off: a Biscuit that is kept connected holds one slot of its proxy all the
  time. An ESPHome proxy has three by default.
- Trade-off: for 45 seconds after a loss the entities show the last values as if the
  link were there. *Link* and *Scan state* do not.
- Trade-off: when the vendor's app has the Biscuit and loses it for longer than three
  seconds, Home Assistant may have it before the phone does. The button is for that.
- Residual risk: how often a Biscuit announces itself, and how fast each way of
  reaching it notices a loss, was not measured on a device. The
  [hardware checklist](../../testing-hardware.md) has the step, once for each way. Nor
  was the connection that the app and Home Assistant share on one adapter.

## More information

- Refines [ADR-0011](0011-integration-as-proxy-transport.md) and amends
  [ADR-0035](0035-listen-for-several-things-in-turns.md): a Stop no longer waits
  behind a command to the same Biscuit.
- The app's own Bluetooth has rules of its own, which are not decided here.
- Tests: `tests/ha_integration/test_link.py`, `test_connection.py`,
  `test_quality.py`, `test_audit.py`; `bridge/tests/test_ha_devices.py`,
  `test_scan_rota.py`, `test_webui_control.py`, `test_live_page.py`.
- Home Assistant's `bluetooth.async_last_service_info`, and its `ConfigEntryNotReady`
  with the growing pauses (`homeassistant/config_entries.py`).
