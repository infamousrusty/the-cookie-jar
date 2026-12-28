---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0047. Stop what was started before letting go of a Biscuit

## Context and problem statement

A Biscuit does what it is told until it is told to stop. The app and the integration
close its link for many reasons: somebody presses Disconnect or connects to another
Biscuit, the app or Home Assistant ends, the options are saved, the entry is renamed or
removed. What becomes of a scan or an attack when its link closes is the firmware's
business. The vendor does not say, and it was not measured on a device.

## Decision drivers

- Whoever closes the link must not leave an attack running that nobody can see.
- What is shown is so. "Nothing runs" is only said when the Biscuit has confirmed it.
- A Biscuit that does not answer does not hold up the end of the app.
- Nobody else's scan is stopped.

## Considered options

1. **Write the stop that belongs to what was started, and wait for its answer.**
2. **Always write `stopscan` before the link is closed.**
3. **Leave it to the firmware**, and say in the documentation that a scan may go on.

## Decision outcome

Chosen option: 1 (`stops.py`, the same file in the app and in the integration).

**What is owed.** Each command that starts something owes the Biscuit a stop from the
moment it is about to be written: `portalstop` for a portal, `karmastop` for Karma,
`stopscan` for everything else. The Biscuit's answer to that stop settles it, for what was
started before that stop and not for what came after. A stop that somebody has just pressed
is owed itself until it is answered. A start that the Biscuit refuses owes nothing. Nor does
what ends by itself, or must not be interrupted (firmware for the nodes, a download). What is
owed outlives a link that was lost, because the scan may as well.

**When the link is closed on purpose**, what is owed is written first, and the Biscuit has
one second for its answer. Commands are written without a response, so the answer is the
only sign that a stop arrived, and closing at once could lose it.

**When it is not confirmed**, because there is no answer or no link, the log says that a
scan or an attack may still be running. The app shows the same (`stop_not_confirmed`) until
the next command. It stays owed: the app writes it first when it is told to connect to the
same Biscuit again, and an entry that Home Assistant loads anew hands it on, so that it goes
out as soon as there is a link. A connection to another Biscuit gives it up.

**Release is the exception.** It leaves the Biscuit to somebody else together with what it
is doing ([ADR-0037](0037-restore-the-link-the-operator-wanted-and-nothing-else.md),
[ADR-0038](0038-the-integration-keeps-the-link.md)), and owes nothing afterwards.

**The time for it** is part of a clean end. The app gives the stop one second and the
release of the link two and a half, the image's init waits five for both
(`S6_KILL_GRACETIME`), and the Supervisor a minute for everything (`timeout`), since an
upload that is coming in may take half of that.

### Why not the others

- **`stopscan` every time** would end a scan that somebody else had started, on a Biscuit
  that the app only looked at, and does not say whether it ends a portal.
- **Leaving it to the firmware** is a guess about a device that can be attacking.

### Consequences

- Good: Disconnect, and switching attacks off, end what runs.
- Trade-off: a disconnect takes up to a second longer when the Biscuit does not answer.
- Trade-off: a stop that stays owed can end a scan that somebody else has started on the
  same Biscuit in the meantime.
- Trade-off: a stop that is written this way is nobody's command. It is not in the
  [audit log](../../audit-log.md), like every other stop of a scan.
- Residual risk: when the app itself is ended by force, or its host loses power, nothing is
  written. What was owed is not kept over a restart of the app or of Home Assistant.
- To be measured: whether a Biscuit goes on after its link has closed, and how fast it
  answers a stop. The [hardware checklist](../../testing-hardware.md) has the step.

## More information

- Tests: `bridge/tests/test_stops.py`, `bridge/tests/ble_peer/test_transport.py`,
  `bridge/tests/test_command_loop.py`, `tests/ha_integration/test_link.py`.
- The Biscuit's answers: [protocol](../../biscuit-ble-protocol.md).
