---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0061. Let other machines into the app through a gate of its own

## Context and problem statement

A radio belongs near its antenna, and Home Assistant often stands somewhere else. A small
computer beside the antenna is to bring its radios into the app, and later its other USB and
serial devices. The platform has the way for that: a machine joins with a text that works
once, and calls ([0051](0051-split-the-software-radio-platform-into-processes.md)). In the app
([0060](0060-put-the-radio-into-the-app-with-one-usb-stick.md)) it leads nowhere, because no
service of the radio has a network there, and Home Assistant's own way in is for people who
have signed in with a browser.

## Decision drivers

- Nobody who does not want this should have an open port.
- What strangers in the network can reach must not hold a right, a radio or a credential.
- The machine near the antenna should need no open port either, so that it can stand behind
  any router.
- Nobody should have to get a certificate for a machine without a name.

## Considered options

1. **A small service with one port, that knows the paths for machines and nothing else.**
2. The port of the upload receiver, which exists and has HTTPS.
3. The bridge takes the connections, like those of the browser.
4. The app calls the machines.

## Decision outcome

Chosen option: 1. Option 2 ties the radio to a service that many do without, and puts two
kinds of strangers into one process. Option 3 puts them into the process with Home
Assistant's token. Option 4 needs an open port at every antenna, and the app would have to
be told where each one is.

- **`gate`** has the port. It speaks TLS 1.3 and offers three paths: to join, for the
  messages of a machine, and for its spectra and sound. It has a user of its own and
  asks the controller at a socket that answers these three questions only.
- The port is closed until an administrator opens it in the app. The option and the port are
  set together, and the port can be another one.
- **The certificate is made by the app itself, once.** The text by which a machine joins has
  it in it, and the machine takes no other. That is stronger than an authority, and names do
  not matter: the address may change. It is not renewed, because that would shut every
  machine out, and is valid for thirty years.
- **`uplink`** is the other end. It has the key of its machine and the network, and `dsp`
  there reaches the platform through it. So `dsp`, which works on what comes out of the
  air, has no network any more on any machine.
- Neither of the two reads what it passes on. The controller checks it, as before.
- **Serial devices of a gateway** have a path of their own, `/node/serial`, and a socket of their
  own at `uplink`, which admits the user of the gateway's guard alone. Whoever works with the
  radios there cannot reach it, and the other way round. Until the app works with such devices,
  it refuses this connection, so the gateway knows that nobody listens.

### Consequences

- Good: a machine near the antenna needs power and a network, and opens nothing.
- Good: `gate` and `uplink` pass connections on without knowing radios, so the
  gateway for serial devices goes the same way.
- Bad / trade-off: the app has one more port that somebody can open, and one more service.
- Bad / trade-off: the private key of the certificate is in the backups of the app. It has to
  be: otherwise every machine would have to join again after a restore.
- Security impact: whoever takes `gate` over is in the container, without a right and
  without the way out: it can take connections and make none. It sees the keys of the machines
  that call at that time, and can send false results in their names. It reaches no radio,
  no account and no setting. Whoever steals the certificate's key can pretend to be the app to
  a machine, if they can also take its place in the network.

## More information

- [The radio in the app](../../sdr/IN_THE_APP.md#3-radios-on-other-machines),
  [Security](../../sdr/SECURITY.md#6-inside-the-app)
- `sdr/cookie_jar_sdr/gate/`, `sdr/cookie_jar_sdr/uplink/`, `sdr/compose.node.yaml`
