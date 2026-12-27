---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0055. Stream spectrum and audio as binary frames over WebSocket

## Context and problem statement

[0028](0028-list-what-a-biscuit-hears-in-the-app.md) has the app's pages ask every
few seconds, which is right for a list. A waterfall needs ten or more lines a second,
and sound cannot wait at all.

## Decision drivers

- It must pass through ordinary web proxies.
- A slow page must not hold back another reader, or the radio.
- A reader must be able to tell which setting a line belongs to, and what is missing.

## Considered options

1. **WebSocket with small JSON messages for control and binary frames for data.**
2. Server-sent events with text.
3. WebRTC.

## Decision outcome

Chosen option: 1, for this console only. The app keeps asking.

Text would make each line three to four times as large. WebRTC needs ports and
servers of its own, and its sound codecs hide what was lost.

Each frame has a header with its number, its time, the opening of the radio and the
configuration that was in force for all of it, the samples lost, and the share that
was analysed. The server keeps only the newest spectrum for a page that is slow, and
a second of sound. There is no frame for raw samples.

### Consequences

- Good: the scanner and the page can both prove that a line is newer than their own
  command.
- Good: a gap is shown and not smoothed over.
- Bad / trade-off: the layout will be read by hand-written code in the browser. A test
  has to compare it with the published layout when it comes.
- Security impact: every frame is checked in length and content before it is used. A
  lost role or lease closes the stream.

## More information

- [Stream frame](../../sdr/DATA_SCHEMAS.md#4-stream-frame)
