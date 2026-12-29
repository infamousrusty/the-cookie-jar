---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0051. Split the software radio platform into processes that meet at Unix sockets

## Context and problem statement

[0026](0026-transport-abstraction-and-session-supervision.md) runs all devices of
the app in one process, because reading text lines is cheap. Computing the spectrum
of a 2.4 MS/s radio took 4 % of one server core in a measurement, and decoders are
programs in C that read whatever is on the air.

## Decision drivers

- Device rights belong in the smallest program.
- A decoder must be expected to be taken over.
- Few secrets to hand out, store and lose.

## Considered options

1. **One process for each task, each in a container of its own, connected by Unix
   sockets. The kernel names the caller.**
2. The same processes on an internal network, each with a service key.
3. One process with threads.

## Decision outcome

Chosen option: 1. With option 2 every container could reach every other, a decoder
too, and only its key would hold it back. Option 3 gives native code the rights of
the whole program.

`agent` has the devices and no network. `dsp` is the only one that talks to it.
Decoders reach only `dsp`. `controller` is the only one that opens the database.
`web` has the one public port. Each service has a user id of its own; the directory
of a socket belongs to the service that listens there, and only the group that may
call can enter it. The listening side reads the caller's user id from the kernel.

Tried with two containers without a network on Docker: a permitted user connects and
is recognised, another is refused at the directory. A volume in memory must be given
an owner and a mode, or anyone can write into it.

A remote node runs `agent`, `dsp` and decoders, and dials in over HTTPS to the same
public port. It joins with a text that holds the address, the certificate to expect and
a code for one use, and works once an administrator has said yes. A key for each node
was chosen over client certificates, which would need an authority that renews them.

### Consequences

- Good: no internal ports and no internal passwords.
- Good: the same arrangement works for several processes in one container.
- Bad / trade-off: more parts to start and to watch than one program.
- Bad / trade-off: `api` still sees the passwords and tokens of the people who use
  it. The most powerful actions therefore need the password again.
- Security impact: a taken-over decoder can send false results and nothing more.

## More information

- [Architecture](../../sdr/ARCHITECTURE.md), [security](../../sdr/SECURITY.md)
- Amended by [0060](0060-put-the-radio-into-the-app-with-one-usb-stick.md): in the app
  the processes share one container, and other walls stand between them
