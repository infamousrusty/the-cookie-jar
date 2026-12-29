---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0081. A separate Debian gateway for remote devices

## Context and problem statement

Radios and serial boards need a free USB socket near an aerial, and the Home
Assistant host often has neither. Home Assistant OS is a read-only image without a
package manager, so nothing can be added to it, and a Debian cannot be patched into
it. The usual answer, ser2net on some Linux box, sends every device over plain TCP
without a sign-in and with no limit on what may be sent to a radio.

## Decision drivers

- Home Assistant orchestrates and The Cookie Jar controls. A machine that brings
  devices in must not become a second place that decides.
- A taken-over gateway must not reach the rest of the network, and a taken-over
  board must not become a keyboard.
- One person looks after it, so it repairs and updates itself, or gives up safely.
- Everybody downloads the same image, so it can hold no secret.

## Considered options

- A: settings for an existing Debian or Ubuntu, applied by a script
- B: an image of Debian 13, built from its packages, with our settings in one package
- C: an image that is replaced as a whole, with two copies of the system
- D: a virtual machine or an app on the Home Assistant host

## Decision outcome

Chosen option: "B", because the state of the machine is known from its first start,
and Debian keeps updating it without us.

- The hardware is a second small PC, x86-64 with UEFI and Ethernet. Devices that The
  Cookie Jar does not use, such as Zigbee sticks, stay where they are.
- The start is Debian's signed shim, systemd-boot and kernel, with Secure Boot on. A
  new kernel has three tries, and the one before it takes over after that. A start
  counts as good only once the firewall is up.
- The firewall drops by default in both directions. Each system user may reach what
  its program needs, and nobody else anything. Without the firewall there is no network.
- USB devices are blocked from the first moment until the owner admits them, one by
  one. Keyboards, disks and network adapters are refused even then, and the drivers of
  adapters that hide what they are do not load.
- SSH takes keys only, from named networks only. No account has a password, and nobody
  can sign in at the screen.
- The owner's keys and networks come from a file on the start partition, which is
  taken over at any start and then removed. Whoever can write there holds the disk
  and could change anything on it, so this opens no new way in. It is also the way
  back in after a mistake.
- Updates come from Debian's stable and security archives every night. Each one leads
  to a restart at 04:00, because Debian has no live patches for its kernel.

C protects better against a half-done update. It costs a release of ours for every
security fix in Debian, which one maintainer cannot promise. D does not add a USB
socket, which is the reason for the gateway.

### Consequences

- Good: the machine finds its way back from a bad kernel and from a lost key.
- Good: every setting that is not tied to the disk is in one Debian package, so what
  changes between two versions can be read, tested and updated.
- Bad / trade-off: the image is built from the packages of the day, so two builds are
  not the same byte for byte. The manifest names every version. A fixed copy of the
  archive would give an image that is behind on security fixes from its first day.
- Bad / trade-off: a power cut in the middle of an update can leave packages half
  installed. The file system survives it, and so does the previous kernel. Until the
  first new kernel arrives there is no previous one, and the image has to be written
  again if its start files were cut off.
- Bad / trade-off: until this project has a signed package archive, Debian's packages
  update themselves and the gateway's own package does not.
- Security impact: a new machine is a new thing to attack. It answers on one port, to
  named addresses. The disk is not encrypted, because the machine has to start by
  itself, so whoever takes the disk can read it. It holds no password and no key
  of another machine so far.

## More information

- [Gateway](../../gateway/README.md): what is built, how to set it up, what follows
- [Legal interlock](../../legal-interlock.md): what stays in the app
