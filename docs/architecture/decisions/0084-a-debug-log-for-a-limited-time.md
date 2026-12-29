---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0084. A debug log for a limited time, without personal data

## Context and problem statement

Boards and gateways are tried on hardware that only the owner has. When something does not
work there, the ordinary log says that a link was lost and not what went before. A log that
says more would hold network names, addresses and what people typed, on the disk and in
backups. [ADR-0027](0027-capture-a-biscuits-raw-lines-from-the-app.md) ruled
that out for the lines of a Biscuit. How does somebody see enough to find a fault?

## Decision drivers

- What went to and fro, in which order, and which part gave up first.
- Nothing personal, no secret and no address in it, also when a new message is written
  without thinking of this log.
- Nobody forgets to switch it off.

## Considered options

- A: an option for the level of the ordinary log
- B: a log of its own, in memory, for a limited time, that replaces what it does not know
- C: as B, and it shows everything to an administrator

## Decision outcome

Chosen option: "B", because A stays on for ever and writes to the disk, and C would put
personal data into a file that is made to be passed on.

- **The switch** is in the app under Settings, for administrators. It holds for an hour at
  most and is off after a restart. Switching it on or off and saving the file are in the
  [audit log](../../audit-log.md).
- **In memory only**, 4 MB at most. The oldest lines make room for new ones, and the file
  says how many. A finished log is gone after an hour. What it gathers does not get into
  the ordinary log.
- **What is not known to be harmless is replaced.** A message consists of words from the
  source code and of what is filled in. The words are shown, and a test sees to it that no
  message is put together in any other way. Of what is filled in, numbers, the app's own ids
  and names of errors are shown. A reason out of a fixed list is shown where the code says
  that it is one. All other text is replaced by its length.
- **A line of a device is shown by its shape**: the words that the firmwares themselves
  print, and for the rest an `x` for each letter and a `0` for each digit. A line that the
  app sends is shown in full when it is on the list of what a board may be sent, because
  that list has no room for a name.
- **An error is shown by its kind and place**, never by its text.

### Consequences

- Good: a fault on somebody's hardware can be looked into with one file.
- Good: a new log message is safe by default. Forgetting to mark a harmless word costs
  detail and gives nothing away.
- Bad / trade-off: which network a board heard cannot be seen, only that it heard one.
- Bad / trade-off: a network that is called like a word of a firmware, such as `auto`, is
  shown with that name.
- Residual risk: the length of a name, the times and the USB numbers of boards stay in it.
  Read the file before passing it on.

## More information

- [The gateway's own debug log](../../gateway/README.md)
