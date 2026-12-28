---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0070. Boards say who they are, and each kind of radio has its own record

## Context and problem statement

The platform layer (ADR-0018, ADR-0021, ADR-0024) was written with the Biscuit and
the ESP32 Marauder in view. Four boards come next: GhostESP, an nRF52840 with
Nordic's 802.15.4 sniffer, Evil-M5, and an ESP32-C6, C5 or H2 with a sniffer of this
project. Their [designs](../../devices/README.md) and their sources show five things
that the layer cannot express:

- An 802.15.4 frame (Zigbee, Thread) has a network identifier, a link quality and an
  address that may mean something only within its network. A mesh radio will have a
  hop count and a node number. None of the four kinds of observation has room for them.
- A serial port says nothing about the firmware behind it. A command meant for one
  firmware may start something else on another.
- GhostESP has the command that its adapter needs only from v2.2.2 on.
- The sniffer hears one of sixteen channels at a time and has to be moved on. Evil-M5
  scans, and then has to be asked for each network. One command, one answer is not
  enough.
- A board that was unplugged, or whose app was restarted, may still be scanning.

## Decision drivers

- Additions only, as [ADR-0024](0024-contract-versioning.md) asks.
- Nothing is sent to a board that has not said what it is, except the question.
- An adapter stays a translator without a port, a clock or a task of its own, so that
  a test can go through all it does.
- The published schema cannot differ from the code.

## Considered options

For what only one kind has:

1. **A typed record, `detail`, one for each kind that needs one.**
2. More optional fields on every observation.
3. A free dictionary.

For commands with several steps:

1. **The session asks the adapter, ten times a second, whether something is due.**
2. The adapter runs a task and writes to the port itself.
3. A script of commands and waits, returned by `encode`.

## Decision outcome

**`detail`.** `LiveObservation` keeps what nearly every radio reports. What only one
kind has is in a small record of its own (`platform/details/`), which checks itself
and gives its own JSON Schema. A kind that is registered there always carries its
record; the others never do. The first is `ieee802154`: whether the address is
one device's everywhere or only within its network, the type of the frame, the
network identifier, the link quality, and whether the frame is encrypted. It has no
field for the content, and the adapter does not read it.

**Capability `ieee802154.scan`**, passive, with an optional `channel` from 11 to 26.

**Who is there.** The session goes through phases. It asks which firmware answers
(three times, four seconds each), then what this version can do, then ends a scan
that may have been left running, and only then is the device ready. Before that no
line becomes an observation and no command is taken: `device_not_ready`. A device
that answers with another name, or not at all, stays `unknown_device`, and is sent
nothing but the question. One that said nothing at all is asked again every minute,
because it may have no power yet behind a link that stays open. When the port was closed and opened again, the session
starts from the beginning, since another board may be in it.

**Steps.** An adapter may have `due(now, ctx)`, which returns what to write next and
what to report. The session calls it, writes for it, and holds the same lock as for a
command, so that a step can never follow a stop and start again what was stopped.

**Stop.** An adapter says how to end what it can start (`encode_stop`). A stop needs
no capability and no interlock, and is never refused while the device has a session.

**Lines or frames.** Some radios send binary frames and not lines of text. They have
a `FrameTransport` and a `FrameAdapter`, which differ from the ones for lines only in
what is received, and the same session serves both. One thing is different: a radio
hands over the messages that it kept as soon as it has said who it is, and only once.
So its frames from then on are kept, 256 at most, and read when the device is ready.

**Finding out.** Before a device is added, all adapters look at one port together. The
app listens first, then sends each different question once, and accepts an answer that
exactly one adapter recognises. Two that claim the same board are both wrong. The
operator starts this for one port at a time; ports are never searched on their own.

**Several devices.** What to listen for is chosen for a group, and shared out: first what
the fewest devices can hear, each time to where it costs the fewest turns. The division
is computed once, before the start, and is the same for the same choice, so that a
person can see and predict it. A command from elsewhere ends a device's part in the group.
The [list of commands](../../devices/commands.md) shows both.

**Every way in.** How bytes get to a device is one small interface, `ByteLink`: read,
write, close. A cable, a network connection, Home Assistant's Bluetooth proxies and its
ESPHome serial ports each have an opener for it. Everything above exists once: opening
again, giving way to somebody else, never sending half a command.

A Bluetooth proxy can be used only from inside Home Assistant, so the integration passes
lines on for the app. It looks at each and sends only those on a shared list of what
receives. The app checks as well, but the integration must not depend on that: until now
nothing of the app's could start an attack in Home Assistant without passing the
interlocks there, and that stays so. The [ways in](../../devices/transit.md) have a page.

**Boards beside the Biscuit.** The boards run on the platform layer now. The Biscuit keeps
the code that it had, and moves later: what works for everybody should not have to change
for something new. Until then the dispatcher keeps the rules of the Biscuit's path for the
boards. Over MQTT it takes only what listens. What does more goes into the app's own audit
log before it is sent and after, and an attack that cannot be put there is not sent. No
board is offered anything but listening.

**A pace.** A device takes four commands at once and then one a second. A stop is not
counted. What was chosen last is kept and sent when its moment comes, so that somebody who
changes their mind quickly gets what they asked for last, and not an error.

**An entry without a Biscuit.** Home Assistant loads the integration only when it has an
entry. When the app is told to ask a board behind Home Assistant who it is and there is no
entry, it adds one that has no device and no settings.

### Why not the others

- **More optional fields** would make every new radio change what all kinds look
  like, and nothing would say which fields belong together.
- **A free dictionary** has no schema, and lets text from a radio reach a page or a
  topic unchecked.
- **An adapter with its own task** brings a clock and a port into the part that has
  to be tested line by line.
- **Raw Bluetooth writes for the app**, instead of lines from a list, would be shorter
  and serve any device. They would also make the app's token the only thing between a
  fault in the app and the attack commands of these boards.
- **A Bluetooth stack of the app's own** reaches the host's adapter and no proxy, and the
  proxies are what most people have.
- **A script of commands** cannot depend on the answers, and Evil-M5's next question
  does.

### Consequences

- Good: a new kind of radio is one module, one entry in the register and one word in
  the list of kinds. The mesh radios use the same way.
- Good: choosing the wrong port in the options does no harm to a board on it.
- Trade-off: a board that prints something else for longer than twelve seconds when it
  starts is not recognised until it is plugged in again or the app is restarted.
- Trade-off: opening a port that belongs to a Zigbee or Thread stick still disturbs
  that stick. The question alone can do so. The page has to warn before a port is
  chosen, and the port is opened for this app alone.
- Residual risk: the consoles that Bruce and GhostESP offer over Bluetooth know no pairing.
  Whoever is near can use them, whatever this app does. The page says so.
- Residual risk: a firmware can give another's name. The adapter then sends it its
  few receiving commands, and what comes back passes the same checks as ever.
- Trade-off: there are two paths for commands until the Biscuit has moved. A test that
  goes through the same cases for both has to come with that move.

## More information

- Extends [ADR-0021](0021-adapter-architecture-and-offensive-policy.md) and
  [ADR-0024](0024-contract-versioning.md).
- Code: `bridge/biscuit_bridge/platform/details/`, `platform/session.py`,
  `platform/adapter.py`, `platform/dispatcher.py`, `boards.py`, `adapters/ghostesp.py`, `adapters/sniffer802154.py`,
  `adapters/evil_m5.py`, `transports/link.py`, `routes.py`, `board_links.py`, `ha_boards.py`,
  `nearby.py`, and `boards.py` in the integration.
- Tests: `bridge/tests/test_session.py`, `test_platform_contracts.py`,
  `test_board_adapters.py` and one file for each adapter. `bridge/tests/boards/` has
  stand-ins for the firmwares, written from their sources, behind the real serial code.
  `tests/ha_integration/test_boards.py` runs the app through a real Home Assistant core to them.
