---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0064. Keep recordings as files with an end, and tell other programs only facts

## Context and problem statement

An operator wants to keep what a radio has heard, and other programs want to know how the
platform does and what it hears. A recording is the most delicate thing that the platform has: it
keeps what people have said. Numbers and events are the way by which most data leaves such a
system unnoticed. Who writes the files, how do they end, and which part may tell whom what?

## Decision drivers

- The disk must never fill up, and a slow disk must not make a hole in the sound.
- What may not be heard may not be recorded either, also if that changes while it goes on.
- A recording has to be gone after its time, whatever else happens.
- A crash must not cost the whole file.
- A service with a network must not have more than what it is there to send.
- Raw samples go through no broker.

## Considered options

For the files:

1. **The controller writes them, on threads, beside the database, with the list in the database.**
2. A process of its own writes them, on the machine with the radio or beside the controller.
3. The browser records what it plays.

For numbers and events:

1. **Numbers are an operation of the interface. Events go through a service of its own, that the
   controller tells only what it is to publish.**
2. A service `metrics` with a port of its own, and an `mqtt` that reads the same stream as the
   pages.
3. The controller speaks to the broker itself.

## Decision outcome

Chosen option: the first of each list.

- **The controller decides who may record, so it also ends a recording.** With option 2 the rule
  and the file would be in different processes, and one of them could be late. Option 3 stops
  with the page, and nobody can delete the file after seven days.
- **A recording asks for a channel like a listener**, by the way that the sound takes already. It
  reserves nothing and tunes nothing. The same rule decides, and a second notice, because
  keeping something is more than hearing it.
- **The file has a head that is right only at the end.** It is written with room for that, and
  closed when the recording ends or at the next start. The hash is made then.
- **Formats that others read**: WAV, and SigMF for samples, which says frequency, rate and time.
  FLAC would halve the size of the sound, and needs one more library in the process with
  the database.
- **Limits on age, number, size and the free disk**, all in force from the first recording on.
  What the list does not know is deleted at the start, so no file can outlast its record.
- **No encryption by the platform.** Its key would lie beside the files. It is the matter of the
  disk.
- **Numbers are `GET /metrics`**, with the rights, the limits and the log of every other request.
  The plan had a process and a port for them. That would have been a second way into the
  platform with a second kind of sign-in, for a page of text that is asked for twice a minute.
- **`mqtt` hears facts of five kinds.** The controller makes them, from lists of fields that may
  leave. The service cannot ask for more, and nothing comes back. Of what decoders
  understand, only the sorts leave that are marked for it (`outside` in `kinds`).
- **It is off** unless somebody adds a Compose file, and then the controller opens one more
  socket.

### Consequences

- Good: whoever takes over the service at the broker learns what the broker is told anyway.
- Good: there is one place that knows whether something may be recorded, and it is asked again
  at every change.
- Bad / trade-off: the controller has more to do. Eight recordings of 200 kHz are 8 MB in a
  second through it. The files are written in threads, and what waits for the disk is limited.
- Bad / trade-off: a restore deletes recordings that are newer than the backup. The
  [page about operations](../../sdr/OPERATIONS.md#1-recordings) says so.
- Bad / trade-off: Prometheus needs a token.
- Bad / trade-off: Home Assistant does not find the topics by itself, because its discovery would
  have to be written by a service that knows Home Assistant.
- Security impact: content is on the disk for the first time. It is off at the start, limited to
  bands that are meant for everybody, to operators and to seven days. One more library
  (paho-mqtt) is in one image, which has no other data.

## More information

- [Operations](../../sdr/OPERATIONS.md)
- [ADR-0058](0058-let-people-hear-and-keep-only-what-is-meant-for-everyone.md), about what may be
  heard and kept
