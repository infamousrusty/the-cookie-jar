---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0060. Put the radio into the app, with one USB stick

## Context and problem statement

Whoever has a radio stick in the machine that runs Home Assistant OS wants one place
for everything that is received. [0032](0032-keep-software-radio-in-a-separate-app-and-read-its-output.md)
kept software radio out of the app, and [0050](0050-build-the-software-radio-platform-beside-the-app.md)
built a platform beside it, which Home Assistant OS cannot run.

Both gave the same reason: an app would get every USB device of the host. That is true
of `usb: true`. It is not true of an option of the kind `device(subsystem=usb)`: the
Supervisor opens the one device that the option names. 0032 knew that option and refused
it, because such a device has no lasting name. It has one: its socket
(`/sys/devices/…/1-1.4`) is the same after a restart and after replugging.

## Decision drivers

- One app to install, with one navigation and one sign-in.
- The app holds credentials and personal data. A radio library reads whatever a USB
  device and the air send.
- Nobody who does not want a radio should run any of it.

## Considered options

1. **The platform's services inside the app, off by default, with one stick.**
2. A second app for the radio, whose page the first one shows.
3. As before: Docker Compose on another machine, and nothing on Home Assistant OS.

## Decision outcome

Chosen option: 1, by the owner. Option 2 has the stronger wall, a container of its own,
but two installs, two updates and a connection between two apps to protect. Option 3
stays for everybody else.

- Five services of the platform run in the app's container: `controller`, `api`,
  `scanner`, `dsp` and `agent`. Each has a user of its own, no right of root, no network
  and no token. The code is that of `sdr/`, and still knows nothing of Home Assistant.
- The app may open one USB device. An administrator chooses the stick in the app, which
  writes the option for itself and starts again.
- Nobody has a password here. Home Assistant says who asks, and administrators only get
  in. Behind that the platform has its accounts, its reservations and its audit log.
- The app is the only way in: it passes requests on to a Unix socket.

This takes the place of 0032. It changes 0050 (the platform is also in the app),
0051 (on Home Assistant OS the parts share a container, so walls 1 and 2 below take the
place of the containers) and 0059 (there, Home Assistant signs people in).

### Consequences

- Good: one app, and results of the radio can stand beside those of a Biscuit.
- Good: every other USB device of the host stays closed to the app.
- Bad / trade-off: the image is larger, and a radio in use takes processor time from Home
  Assistant's machine. If memory runs out, the radio ends first.
- Bad / trade-off: choosing another stick, or using one that was away for more than a
  minute, needs a restart of the app.
- Security impact: more code that reads untrusted input shares a container with the
  app's credentials. These walls stand between them, and each holds without the others:
  1. a user of its own for each service, and files that only their owner can read;
  2. an AppArmor profile for the services, and another for the one with the stick:
     no network, none of the app's files, no other program;
  3. a filter that the service puts on itself (seccomp): no sockets but those it needs;
  4. an environment without a token, and no capability of the kernel.

  What remains is the kernel, which they all share. A container of its own would not
  change that.

## More information

- [The radio in the app](../../sdr/IN_THE_APP.md)
- `addon/radio.sh`, `addon/apparmor.txt`, `bridge/biscuit_bridge/radio_sticks.py`,
  `bridge/biscuit_bridge/webui_app/radio.py`
- [0053](0053-receive-only-by-construction.md): it receives and never sends, here too
