---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0057. Build the radio libraries from fixed commits and keep each in a process of its own

## Context and problem statement

USB sticks need librtlsdr, and other radios SoapySDR. Both are written in C and C++,
read data that a stranger can shape, and have faults that matter here: they crash, hang,
or report success when nothing was done. librtlsdr is under the GPL, version 2 or later;
this repository is under the Apache licence 2.0.

## Decision drivers

- One radio that fails must not stop the others.
- What is in an image can be named exactly and built again.
- No licence is broken by passing an image on.

## Considered options

1. **Build them from fixed commits, load them with `ctypes`, one process for each open
   radio and for the search of each driver.**
2. The packages of Debian with the Python bindings pyrtlsdr and SoapySDR.
3. `rtl_tcp` or a SoapyRemote server for every stick.

## Decision outcome

Chosen option: 1.

- Debian 13 has librtlsdr 2.0.2, which can hang when a USB transfer fails; 2.0.3 of
  August 2026 does not. SoapyRemote before 0.5.4 of November 2026 does not check the
  lengths in what a server sends, and Ubuntu 24.04 has 0.5.2. So option 2 brings known
  faults, and two bindings that hide the error codes needed to say what is wrong.
- Option 3 opens a port without a sign-in for every stick, and rtl_tcp answers no
  command.

`ctypes` declares only the functions that are used, so none that transmits can be
called. A crash takes one process along. A limit on memory holds for each.

The agent's image as a whole falls under the GPL, version 3, because it contains
librtlsdr beside code under the Apache licence. The code in the repository stays under
the Apache licence. The sources of all five libraries are in the image. The other images
contain none of them.

### Consequences

- Good: the same libraries in the image, in the tests and on a developer's machine.
- Good: faults are found by tests that run the real library on a stand-in for libusb.
- Bad / trade-off: a new release of a library is noticed and built by us and not by the
  distribution. The commits have to be looked at with every release of the platform.
- Bad / trade-off: a process for each radio costs about 30 MB of memory.
- Security impact: whoever takes over a library through a stick has a process without
  network and without rights, and the other sticks.

## More information

- [Drivers](../../sdr/DRIVER_ADAPTERS.md), [0051](0051-split-the-software-radio-platform-into-processes.md)
