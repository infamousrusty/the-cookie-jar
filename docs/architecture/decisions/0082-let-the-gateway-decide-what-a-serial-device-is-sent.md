---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0082. Let the gateway decide what a serial device is sent

## Context and problem statement

The gateway of [ADR-0081](0081-a-separate-debian-gateway-for-remote-devices.md) offers
serial boards to The Cookie Jar. Many of these boards run firmware that can attack, and
an attack is one line of text away from a scan. The app has its interlocks. Whoever
takes over the app, or the way to it, passes them, and the board is in another room.

## Decision drivers

- The app controls. The gateway may refuse or end something, and starts nothing.
- No serial device is on the network, not even for a moment.
- What somebody unlocked must end with the unlock, also when a program dies, the app is
  gone or the board is busy.
- ser2net knows serial devices well. It has no idea what a line means.

## Considered options

- A: ser2net on the network with TLS and certificates, the app as the only client
- B: ser2net on local sockets, and a program of ours that passes everything on
- C: as B, and that program decides what a device may be sent
- D: our own program at the serial port, without ser2net

## Decision outcome

Chosen option: "C", because a taken-over app cannot attack with it unless somebody at
the gateway unlocked a board, and ser2net goes on doing what it does well.

- Each device that the owner admitted has a ser2net of its own, at a local socket, for
  one user. It holds that one device and no network. There is no control port.
- The guard is the only program that reaches these sockets. It has no network either,
  and no right to the devices themselves.
- A device is opened to listen, for commands, or for anything. For commands, a line goes
  out only when it is on the gateway's list as a whole.
- Anything else needs somebody who is signed in at the gateway: `cookie-jar-serial
  unlock`, for 60 minutes at most. The app can neither do it nor make it longer. The
  app's own interlocks apply as before, so this is one more and replaces none.
- `cookie-jar-serial trust` allows it for good. It is for radios with a binary protocol,
  such as LoRa boards, where no list of lines is possible. It needs a device with a
  serial number of its own.
- Before a device is sent what was unlocked, the guard writes on the disk that it owes
  it a stop. It crosses that out only once the stop has gone out.

A and B give the app everything a board can do. D would mean to write again what ser2net
has done well for years.

### Consequences

- Good: a fault in the app or in its interlocks does not reach the boards.
- Good: a crash or restart of any part ends a running attack a few seconds later.
- Bad / trade-off: a new command needs a new version of the gateway's package, and the
  list has to be the same as the app's.
- Bad / trade-off: the guard knows that the stop has gone out, not that the board obeyed.
  A board that reads nothing goes on until it is pulled out. `lock` says so then.
- Bad / trade-off: `stop` and `stopscan` come from the firmwares' own sources. Whether
  they end every attack of every version has not been tried on a board.
- Bad / trade-off: resetting a board from the app is not possible yet.
- Security impact: smaller than any way that puts ser2net on the network. The guard
  reads what boards say and what the app asks for, so it runs without rights, without a
  network and with one folder that it can write to.

## More information

- [Messages](../../gateway/serial-messages.md) between the guard and the app
- [Legal interlock](../../legal-interlock.md): what stays in the app
