---
status: accepted
date: 2026-12-26
deciders: infamousrusty
---

# 0036. Decide by class who may use a command

## Context and problem statement

The catalogue holds 64 commands. Until now it told two kinds apart: attacks, which
have three interlocks ([ADR-0005](0005-attack-command-gating.md)) and are not taken
over MQTT ([ADR-0014](0014-tiered-broker-connection-for-a-standard-install.md), rule 7), and everything
else. "Everything else" is a wide field: it holds scans that only listen, scans
that transmit, captures of handshakes, and commands that change the Biscuit.

A command arrives by one of four ways, and they know different things about who
is asking:

| Way in | What is known about the sender |
|---|---|
| The app's page | A Home Assistant administrator, checked for every request |
| The integration's actions | The signed-in user, or an automation |
| A button in Home Assistant | Somebody who may use the device's entities |
| MQTT | Nothing. Whoever could publish to the topic |

So what a command may do has to decide which way it may come, and one rule has to
say it for all of them.

## Decision drivers

- Least privilege: what a sender may do follows from what is known about them.
- One rule in the shared core, not one in each half.
- Nobody is ever kept from stopping a Biscuit.
- Everyday scans stay simple: a dashboard for the household keeps working.

## Considered options

1. **Four classes, and one line between "for everyone" and "for administrators".**
2. **Every action of the integration for administrators only**, as Home Assistant
   offers for a whole action.
3. **A list of allowed commands for each way in**, set by the operator.

## Decision outcome

Chosen option: 1.

**Every command has a class** (`kind` in `bridge/biscuit_bridge/catalogue.py`). An
entry without one does not load, so a new command cannot be forgotten.

| Class | What it is | Commands |
|---|---|---|
| passive | Listens, or ends a scan. A Bluetooth scan sends scan requests as well, as a phone does when it searches | 20 |
| active | Transmits to do its work: the network scanners and wardriving | 11 |
| managing | Changes the Biscuit or what it has stored, or ends an attack | 7 |
| attack | Offensive, behind the three interlocks | 26 |

A command that is not passive, and every capture, is in the audit log.

**For everyone** is what is passive and captures no credential material, and every
stop whatever its class. That is 19 commands. **Everything else needs an
administrator**, and does not come over MQTT.

| | The app's page | Action, by an administrator or an automation | Action, by anybody else who can sign in | Button | MQTT |
|---|---|---|---|---|---|
| Passive | ✅ | ✅ | ✅ | two scans | ✅ |
| Every stop | ✅ | ✅ | ✅ | Stop scan | ✅ |
| Passive, and captures handshakes or packets | ✅ | ✅ | no | no | no |
| Active | ✅ | ✅ | no | no | no |
| Managing | ✅ | ✅ | no | no | no |
| Attack | interlocks | interlocks | no | no | no |

- **MQTT.** What is not for everyone is answered with `not_accepted_over_mqtt`,
  an attack with `attack_not_accepted_over_mqtt` as before. Both are written to the
  audit log. The commands that are not in the catalogue (`discover`, `connect`,
  `disconnect`, `start_wifi_scan`, `start_bt_scan`, `stop_scan`, `set_min_rssi`,
  `ping`, `get_status`, `reannounce`) are taken over MQTT as before.
- **Actions.** `run_command` looks up who called it, the way Home Assistant does for
  its own administrator actions, and answers `Unauthorized`. The refusal is in the
  audit log. `start_bt_scan` and `stop_scan` are for everyone.
- **The wardriving modes are active**, although Bluetooth scan requests are all that
  was found of what they send (read in one image of firmware 1.7.52, not to the end,
  and not measured). A class can be made less strict later without breaking anything;
  the other way round, automations stop working.
- **An automation calls without a user** and counts as an administrator, because
  only an administrator can write one. A script runs as the person who started it,
  and is refused what that person would be refused.
- **Captures need an administrator although they only listen.** `sniff_pmkid`,
  `sniff_pmkid_channels` and `packetmonitor` record material that can be used to
  attack a network. The rule asks for the property `capture`, not for names.

### Why not the others

- **Everything for administrators** takes Stop and the everyday scans from the
  household, and an integration whose buttons may do more than its actions is hard
  to explain.
- **A list for each way in** is one more thing to set up and to get wrong. An
  operator who wants to offer more can already do that with an automation.

### Consequences

- Good: a command's class decides the same thing on every way in, and a table that
  was written by hand (`bridge/tests/fixtures/interlock_matrix.v1.json`) holds both
  halves to it.
- Good: every command that is not for everyone leaves a record that says by which way
  in it came, who asked where that is known, and what came of it
  ([the audit log](../../audit-log.md)). An attack waits until its record is on disk,
  and is not sent when that fails. Nothing else waits, and a Stop calls off an attack
  that still does.
- Trade-off: an active scan that is repeated is counted, once an hour, or the scans
  that take turns and a flood of refused messages would fill the file.
- Trade-off: an automation that starts an active scan, a capture or a managing
  command by publishing to MQTT stops working. It calls the integration's
  `the_cookie_jar.run_command` instead, which an automation may do.
- Trade-off: somebody who is not an administrator cannot start a wardriving scan
  from a dashboard any more. An administrator can offer it: a helper button, and an
  automation that reacts to it. A script does not work for this.
- Trade-off: the Biscuit on the app's own Bluetooth has no way in from Home
  Assistant but MQTT. There, what is not for everyone is started from the app's
  page only.
- Residual risk: Home Assistant knows the app only as the Supervisor, so it takes the
  app's word for who asked on its page. Another app that may use Home Assistant's API
  signs in the same way and could name somebody else, as it could already use the
  commands.
- Residual risk: whoever can publish on the broker can still start and stop passive
  scans and choose which Biscuit the app is connected to.

## More information

- Extends [ADR-0014](0014-tiered-broker-connection-for-a-standard-install.md), rule 7, and
  [ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md).
- [ADR-0035](0035-listen-for-several-things-in-turns.md) made `sniff_pmkid_d` and
  `sniff_pmkid_dl` attacks, and found that `sniff_pwn` and `packetcount` capture
  nothing.
- Tests: `bridge/tests/test_command_golden.py`, `test_interlock_matrix.py`,
  `test_broker_profiles.py`; `tests/ha_integration/test_interlock_matrix.py`.
