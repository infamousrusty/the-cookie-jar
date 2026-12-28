# Software radio platform

!!! warning "Status: formats only"
    This page describes what is being built. So far the repository holds the
    record and frame formats with their tests. There is no program to start, and
    nothing here has run with a radio. The [roadmap](DEVELOPMENT_ROADMAP.md) says
    what is done, partly done and outstanding.

One web console for several radio receivers: USB sticks, ESP32 boards and
receivers on the network. It shows spectrum and waterfall, plays audio, scans,
decodes and keeps a history. It is **receive-only**.

It is a set of small services of its own in `sdr/`, beside The Cookie Jar app.
The app needs none of it, gets no USB access from it and contains none of its code
([ADR-0050](../architecture/decisions/0050-build-the-software-radio-platform-beside-the-app.md)).
A later pull request puts the platform into the app as well, off by default, for a stick in
the machine that runs Home Assistant.

| Page | What it says |
| --- | --- |
| [Architecture](ARCHITECTURE.md) | The processes, what each may do, and how data flows |
| [Hardware support](HARDWARE_SUPPORT.md) | What each radio can do, and which were tested |
| [Data schemas](DATA_SCHEMAS.md) | Records, stream frames, ids and error codes |
| [Security and privacy](SECURITY.md) | Threats, boundaries, and what is off at the start |
| [Testing](TESTING.md) | What is tested, and how to run it |
| [Roadmap](DEVELOPMENT_ROADMAP.md) | The pull requests, in order, with their state |

A radio is called a *device* in the schemas and a *radio* in the text. A *node* is
a machine that has radios.
