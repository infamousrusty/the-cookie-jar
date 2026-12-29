---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0083. Work with the boards of a gateway in the bridge

## Context and problem statement

A gateway ([ADR-0081](0081-a-separate-debian-gateway-for-remote-devices.md)) brings its
serial devices to the app over the connection that it keeps to the radio platform
([ADR-0061](0061-let-other-machines-into-the-app-through-a-gate.md)). The radio platform
knows which machine may come in. It has no idea what a GhostESP is. The bridge knows every
board ([ADR-0070](0070-boards-that-say-who-they-are-and-what-they-hear.md)),
and has no port for other machines. How do the two meet?

## Decision drivers

- A board on a gateway is used like one on a cable: found, asked, added, listened with.
  No adapter has to know where it is.
- One place decides who may come in, and shutting a machine out ends all of it at once.
- The processes of the radio get nothing new that they can ask of the bridge.
- A connection breaks now and then. A scan should live through that.

## Considered options

- A: the radio platform works with boards too
- B: the bridge listens for gateways itself, at a port of its own
- C: the controller of the radio platform lets a gateway in and hands its connection on
  to the bridge at a local socket

## Decision outcome

Chosen option: "C", because it needs neither a second list of machines nor a second port,
and each side goes on doing what it knows.

- **The bridge listens**, at `/srv/radio/run/serial/bridge.sock`, and the controller calls.
  The folder lets in the controller's user alone, and the bridge asks the kernel who is
  calling. What the controller says with it is the id and the name of the machine.
- **Nothing else comes with the connection.** The bridge answers the messages of
  [the guard](../../gateway/serial-messages.md) there and nothing else. There is no way
  from this socket to a command, a setting or a token.
- **A gateway is a stranger to the bridge as well.** Its messages have limits of size and
  number. A message that cannot be read ends the connection. Names that a device chose
  are shown as text.
- **A board has the route `gateway`**, and its place is the id of the machine and the id
  that the gateway gave the device. Both stay when either is started again. Everything
  above the route is the same as for a cable.
- **A device is opened for commands only**, never for anything. The app has no words yet
  that a gateway would have to be unlocked for. With it go the lines that end its scan, so
  that the gateway stops a board when the app is gone.
- **A lost connection may come back for 30 seconds.** The bridge then goes on with the
  stream where it was. Bytes that were lost for good end the link, and the session begins
  anew, because a gap in the middle of a line makes two lines into a wrong one.

A would need all adapters a second time. B would need a second certificate, a second key
for each machine and a second page to admit them.

### Consequences

- Good: an administrator admits or shuts out a machine once, for radios and boards.
- Good: the app on a gateway is no more than what it is on a cable: scans and what ends
  them, through the same dispatcher.
- Bad / trade-off: boards on a gateway need the radio platform to be switched on, because
  its gate is the only way in. It works without a radio.
- Bad / trade-off: a machine that is removed and joins anew has a new id. Its boards have
  to be added again.
- Bad / trade-off: after a restart the bridge opens each device anew, and the gateway ends the
  scan that was running. A device that nobody opens again is let go after 30 seconds.
- Security impact: one more socket at the bridge, which runs as root. Of all processes only
  the controller reaches it, and that process already checks what other machines say.

## More information

- [Gateway](../../gateway/README.md)
- [Messages](../../gateway/serial-messages.md) between gateway and app
