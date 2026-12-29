---
status: proposed
date: 2026-12-29
deciders: infamousrusty
---

# 0092. Live data arrives in confirmed batches and is stored as files

## Context and problem statement

The receiver took files after a drive. Devices on the network, and those of the app itself,
hear something every second, and it is to be seen while that happens and kept afterwards. How
does it arrive, and where does it go?

## Decision drivers

- What was confirmed is not lost, whatever breaks: the link, the power, the receiver.
- Nothing is stored twice.
- One archive, one index, one clean-up, whatever something came from.
- One port, one token and one certificate for each device.
- A device that listens for months must not push out what somebody uploaded.
- A script or a small board must be able to do it.

## Considered options

1. **A WebSocket at the upload port, with numbered batches, each confirmed once it is on the
   disk; closed every few minutes into a file that is archived like an upload.**
2. MQTT, over the broker that Home Assistant has.
3. A small upload every few seconds, with what exists.
4. Rows written straight into the index.

## Decision outcome

Option 1.

- The lines are the project's own ([device lines](../../ingest/device-lines.md)). What a line
  may have is an allow-list, and names travel as digits.
- A session has a random name. The receiver says which number comes next, also after it was
  started again: the open file itself holds the last number, so there is no second record that
  could disagree with it.
- One line of each device is kept for a minute, sooner if it is much nearer or the sender
  moved. What is left out is counted in the next line.
- When archive and index reach 90 % of their limit, the oldest live data is deleted, and
  nothing else.
- The devices of the app itself hand over their lines the same way, over the receiver's local
  socket. A name for each of them takes the place of a node.
- `receiver/tools/cookie_jar_send.py` is the reference: one file, only Python itself.

Option 2 gives no answer that something is on the disk of the receiver, and lets whoever may
write to the broker write here. Option 3 is a TLS handshake, an archive entry and an audit row
for every few lines, and the hourly number stands against it. Option 4 loses the archive, from
which the index can be made anew.

### Consequences

- Good: a power cut costs what was not confirmed, and the sender still has that.
- Good: exports, map, deletion by age and the restored index needed no change.
- Bad: under **Data**, something is there up to five minutes after it was heard. Until then
  it is in the live view only.
- Bad: the disk is flushed once for each batch. The pace of ten a second for each device and
  the one batch in two seconds of the sender keep that small.
- Bad: how often a device was heard is right; when each time was, within a minute, is not kept.
