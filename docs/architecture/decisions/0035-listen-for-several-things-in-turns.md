---
status: accepted
date: 2026-12-25
deciders: infamousrusty
---

# 0035. Listen for several things in turns, run by the app

## Context and problem statement

Live results ([ADR-0028](0028-list-what-a-biscuit-hears-in-the-app.md)) offered
two scans: Wi-Fi and Bluetooth. A Biscuit can listen for much more: devices
looking for a network, disconnect frames, trackers, cameras. Those scans were
in the command catalogue, but much of what they found was shown nowhere, because
the parser did not know the records.

A Biscuit runs one scan at a time, and a new scan command replaces the running
one. A few scans hear several things: `scanall` hears networks and the clients
on them, `wardriveall` hears networks on 2.4 and 5 GHz, Bluetooth, Flock
cameras and Meta glasses, `btflockwardrive` hears Bluetooth and Flock cameras.
The vendor says that combined scans may be less thorough on a board with one
radio chip.

This comes from the vendor's public wiki and from the published firmware v1.7.52
(the image for boards with one chip), which was read and not run. The record
layouts for Find My, Meta, nyanBOX, Biscuit and iBeacon are in the firmware only
and have not been seen from a device yet.

## Decision drivers

- An operator thinks of what to listen for, not of command names.
- Each thing is listened for as much of the time as possible.
- What the operator, or an automation, did last is what the Biscuit does.
- Ticking a box never starts an attack or records a handshake.
- Least data, for the shortest time, as in ADR-0028.

## Considered options

1. **The operator ticks topics; the app works out the scans and takes the turns.**
2. **The page takes the turns.**
3. **The operator picks commands** from the catalogue, several at once.
4. **An entity or an MQTT topic for each new kind of record.**

## Decision outcome

Chosen option: 1.

**Topics into scans** (`bridge/biscuit_bridge/scans.py`). The app works out the
fewest scans that hear all that was ticked, and the page shows the result before
anything starts. A scan that hears several things is used when that saves a turn,
and of two ways that take as many turns the one that brings less besides:
"Networks" alone never lists every Bluetooth device nearby. Four topics can bring
more than was asked for, and the page says so of each. "Devices on a network" lists
the networks too, since the only scan that finds them well does. Flock cameras,
Meta glasses and Axon cameras can list every network and Bluetooth device: on a
board with one radio chip, firmware v1.7.52 runs `flockwardrive`,
`btflockwardrive` and the `sniffbt` types `flock`, `meta` and `axon` as
`wardriveall`, whatever the vendor's description of each says.

**What goes on the air.** No attack is offered, but not every scan is silent. The
Biscuit asks the Bluetooth devices that it hears for their scan response, which
often has the name, as a phone does. In v1.7.52 every scan for Bluetooth devices
that is offered here does so, except the one for iBeacons. `wardriveall` is one of
them. The page says it above the topics.

**Turns** (`scan_rota.py`). What one scan cannot hear takes turns, each for the
same time: 60 seconds unless the operator chooses otherwise, from 15 to 300. The
app runs them, so they go on when the page is closed.

**When a scan does not start.** One that is refused, by the app's own checks or by
the Biscuit (`RSP:<command>:ERROR`, looked for three seconds after each start), is
passed over; after three refusals in a row the turns end. The page names what nobody
listens for and says why, until that scan runs: an empty list would else read as
"there is none of this here". When the Biscuit is out of range or Home Assistant
does not answer, the same scan is tried again, at growing intervals of up to a
minute, for half an hour: as long as the list remembers a device. On the app's own
Bluetooth it is tried again only for as long as the link holds, for example when the
adapter refused it or did not answer in time. Turns belong to the link they began
on, and end when it is gone, at the next change of turn at the latest: only the
operator, or an automation, connects there again, and what the Biscuit was told in
between is not known. Why turns ended is said for twelve hours, long enough for
somebody who left them running overnight, with a button that starts the same choice
again. It stays there when that does not work at once.

**Whoever acts last wins.** Any command for that Biscuit that goes through the
app ends its turns. Stop does so even when it cannot be delivered, because Home
Assistant is just starting: the scans would else begin again by themselves once
it is there. Only a command that the checks refused leaves them running.
Commands also come from a button in Home Assistant, an automation or over MQTT.
So the app looks at each change of turn, and whenever the page reads the list, at
what the Biscuit was told last. When that did not come from the app, the turns
end and the page says so. The same rules hold as for its own commands: one that
could not be delivered counts, one that the checks refused does not, and it makes
no difference that the scan asked for is the one whose turn it is. When there is
nobody to ask, no scan is sent: that is tried again as above. On the app's own
Bluetooth commands wait in one queue, and the last look is taken when the scan
comes out of it, so a Stop that waited before it holds.

The integration therefore keeps two things apart (`scan_state.py`). What the
Biscuit *runs* is known only from a command sent over the present link: it does
not say what it runs, and may have been restarted before the link was made. What
it was last *told* outlives the link, and the reload that saving the options of a
Biscuit causes, so that somebody who stops a scan and carries the Biscuit away
does not find it scanning again. A link that was renewed is no stop, and the
turns go on.

**A restart ends the turns.** After one of Home Assistant nobody knows what the
Biscuit was told last, and that may have been a Stop. The turns end, the page
says why, and one press goes on with them. The app stores nothing about them
either: a restart of the app ends them too, and nothing is left of the choice.
Both leave the Biscuit with the scan it was running. So after a restart no scan
starts by itself.

**Requests to Home Assistant run side by side.** It can take seconds to reach a
Biscuit that is far away. That must not hold up a Stop for another one, nor the
page, so the app no longer waits for one answer before it asks the next thing
(`ha_devices.py`). Commands to one Biscuit still go one after another, except a Stop,
which waits for nothing since [ADR-0038](0038-the-integration-keeps-the-link.md).

**What is not offered.** Every attack, what records handshakes, what needs the
Biscuit to join a network, and a few scans whose results the app cannot get: the
[command catalogue](../../command-catalogue.md#what-live-results-offers) has the
reason for each. Every turn passes the same checks as any other command.

**New records stay in the list.** Probe requests, disconnect frames and
detections go to the table of ADR-0028 and nowhere else: not to MQTT, not to an
entity, not into the counts. They are about people's devices, and Home
Assistant's recorder would keep them. The scan of every beacon, about ten a
second from each network, is counted and listed, but the app does not publish it
to MQTT: each would be a new state for the recorder. The integration's *Last
Wi-Fi AP* does follow them, at most once a second, as during any scan. Find My
trackers, iBeacons, and what the six searches below report are counted and
published like any Bluetooth device. What is published about a device does not
name the scan that reported it. The scan that runs is published too, as the scan
state, so somebody who reads both can work that out. The UUID and the two numbers
of an iBeacon are only in the list: they name one beacon for good, which the
pseudonym of its address is there to avoid.

**Places in the list.** Detections, 100 at most, devices that a search reported,
100, and disconnect frames, 50, do not compete with the 500 other devices for
room, nor with each other, and are part of every answer to the page. A phone that
uses a new address for each probe request would otherwise push out the one camera
that was looked for, and so would a search that this firmware does not know. The
page says which of these had to make room.

**Which scan found it.** The scans for AirTags, SmartTags, Flipper Zeros, card
skimmers, Axon cameras and Meshtastic radios report an ordinary Bluetooth
record. The list adds which of them was running, and the page shows it: "Found
by the scan “Axon body cameras”". It is not called more than that, since
firmware that does not know a type reports every device. The scan for Axon cameras
can report every other device as well, as above, so there it is added only to those
that the Biscuit itself gives the type `AXON`. In the first two
seconds of such a scan nothing is added, because the results of the scan before
it can still arrive.

**Probe requests** show which networks a device looks for, and so where its
owner has been. Three names at most are kept for a device, in memory, each for
half an hour after it was last asked for, even while the device itself stays
listed. The app's `drop_randomised` applies to them, and to a device that says
it leaves its network. It does not apply to detections, nor to disconnect frames
that claim to come from the network itself: those are what was asked for. Of a
disconnect frame the list keeps who it claims to come from and whether it was
meant for everybody, never which device it was meant for. To the vendor, more
than ten from one source are a sign of an attack; the page points them out when
they came within a minute, and says how long ago that was, since a network that
sends one now and then gets to ten as well.

**What a Biscuit says went wrong is for the administrator's page only.** It is
free text from a device and can name a network or another device. An entity's
attributes, MQTT and the logs have a fixed code instead, `biscuit_refused` or
`biscuit_error`. Even on the page an address in it is replaced.

**Detections are leads.** A Pineapple, a Flock camera known only by the
manufacturer's prefix of its address, and a Biscuit that did not announce its
model may be something else. The page calls them "Possible".

**The capture page knows the new records** (ADR-0027). Each has its format in
`capture/redact.py`: names and addresses get their stand-ins, a serial number,
a UUID or what a device says about itself becomes zeros of the same length, and
only channel, signal, counts and the firmware's own words stay. A line in any
other form is masked and marked, as before.

**A correction to the catalogue.** `sniff_pmkid_d` and `sniff_pmkid_dl` send
deauthentication frames to obtain the PMKID. They were offered as ordinary scans
and are attacks now, behind the same three interlocks: terms accepted, master
switch, and a `confirm` that repeats the key. An attempt without them is refused
where the interlocks are enforced, in the integration or in the app's bridge, and
is in the audit log there. The app does not send the two to an integration from
before this change, which would run them without asking. An attack that does not
get as far as the integration, for this or another reason, is in the app's own
audit log. `packetcount` and `sniff_pwn` are no longer
marked as recording handshakes, since they do not.

### Why not the others

- **Turns run by the page** stop when a phone locks its screen, and two open
  pages would each run their own.
- **Picking commands** asks the operator to know which command hears what, and
  that the second replaces the first.
- **An entity or topic for each kind** puts people's devices in the recorder's
  database and on the broker, and holds only the last of each.

### Consequences

- Good: every detection the app can read is one tick away, in one list, and the
  common choices still take one scan.
- Trade-off: with five turns, each thing is heard a fifth of the time. The page
  says how long a round takes.
- Trade-off: an automation that runs one of the two PMKID keys through
  `the_cookie_jar.run_command` is refused until attacks are enabled, the terms are
  accepted and `confirm` is added. Over MQTT they are refused, like every attack.
- Trade-off: an integration older than the app offers fewer topics. The page
  greys out the rest, and Devices says what to update. It does not remember what a
  Biscuit was told once the link is gone, so turns end when the Biscuit goes out of
  range, or its options are saved.
- Trade-off: turns that were left running overnight do not survive an update of
  Home Assistant or of the app. Somebody has to press the button.
- Trade-off: a Biscuit that is stopped at the device itself, or by a client that
  the app does not see, gets its next scan when the turn changes.
- Residual risk: a command from Home Assistant that arrives in the instant between
  the app's look at a Biscuit there and its next scan is overtaken by that scan.
- Residual risk: a device may print something else than was read from the
  firmware. Such a record is ignored, and the topic stays empty.
- Residual risk: the names a device asks for can point to a home or an employer.
  For half an hour any Home Assistant administrator can read them.

## More information

- Amends [ADR-0028](0028-list-what-a-biscuit-hears-in-the-app.md): the list has
  a fourth kind, detections, with places of its own beside the 500, and a client's
  entry can name networks it asked for.
- [ADR-0005](0005-attack-command-gating.md) has the interlocks, and the
  [protocol document](../../biscuit-ble-protocol.md) every record.
- Tests: `bridge/tests/test_scans.py`, `test_scan_state.py`, `test_scan_rota.py`,
  `test_parser.py`, `test_ha_devices.py`, `test_webui_control.py`,
  `test_heard.py`, `test_heard_runner.py`, `test_webui_heard.py`,
  `test_live_page.py`, `test_capture_redact.py`;
  `tests/ha_integration/test_scans_in_app.py`.
