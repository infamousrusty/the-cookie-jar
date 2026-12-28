---
status: proposed
date: 2026-12-28
deciders: infamousrusty
---

# 0090. A small app that Flock You feeds, and findings of others as weak evidence

## Context and problem statement

Flock You is an Android app that finds trackers, rogue access points, signs of false mobile cells
and more. It keeps what it finds on the phone, and has no function that sends it anywhere. What
it finds should reach The Cookie Jar, and nobody should have to do anything for it.

How does it get there, and what is it worth once it is there?

## Decision drivers

- Sending has to be automatic.
- One person maintains this project.
- Flock You is GPL-3.0-or-later, and this repository is Apache-2.0.
- What a phone heard, with times and places, is a record of where somebody was.

## Considered options

1. **An app of our own that receives the messages which Flock You already sends to other apps**
   (its "automation broadcasts"), and uploads them.
2. A fork of Flock You with an upload.
3. An app of our own that detects by itself.
4. Home Assistant's own phone app, which can listen for the same messages.

## Decision outcome

Chosen option: 1. Flock You passes on each new finding, and each one that it takes more seriously
than before, to one app that is named in its settings.

A fork would also send repeats. It would have had to follow about 1,000 changes a month, in a
repository of its own, with its own signature and updates. Detecting ourselves means writing each
detector again. With Home Assistant's app the findings go past the receiver: no archive, no
retention, no map, and addresses in Home Assistant's history.

**The file.** `cookie-jar-phone`, version 1, has a list of fields and nothing besides. A file with
another field is refused: what crosses from a phone to the receiver is decided by a list.

**What a finding is worth.** It is a claim, stored with who makes it. The rule is
`builtin.another-detector` with a confidence of 0.3, below what the index gives a record for its
radio alone. A kind that is not on the receiver's list becomes `OTHER`; the record keeps its name.

### Consequences

- Good: Flock You stays as it is and updates itself. The app is small, uses no library, and asks for
  no permission to scan or to know where the phone is.
- Bad / trade-off: repeats and "last seen" do not arrive. If Flock You changes its messages, the
  app has to follow. Findings about the same thing can arrive twice, as anomaly and as detection.
- Security impact: the messages prove nothing about their sender, so any app on the phone can
  make one up. Every part is checked at both ends, their number is limited, and they are weak
  evidence. A phone has its own token, which can only upload.

## More information

- Read in Flock You at `1e32a5d` (26 December 2026): `BroadcastSettings.kt`,
  `DetectionProcessor.kt`, `SubsystemManager.kt`. None of its code is used here.
- [The app](https://github.com/infamousrusty/the-cookie-jar/blob/main/phone/README.md),
  [uploading to the receiver](../../receiver-upload.md)
