---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0058. Let people hear and keep only what is meant for everyone

## Context and problem statement

A radio receives whatever is in the air: broadcasting and amateurs, and also speech and
messages between other people. In the United Kingdom, section 48 of the Wireless Telegraphy
Act 2006 is about using radio equipment, without authority, to learn the content, the sender
or the addressee of a message that is not meant for oneself. Other countries have rules of
their own. The software cannot tell from a signal whom it is meant for. So what may be heard,
decoded and recorded has to be settled some other way, before anybody presses a button.

## Decision drivers

- What is delivered must not make its owner break the law by surprise.
- Most of what people want to hear is meant for everybody, and must be easy to hear.
- The rule has to hold for everybody who can sign in and for every program with a token, and
  not only in the console.
- It must be possible to see afterwards who switched something on.

## Considered options

1. **A band plan says what is meant for everybody. All else is silent, and an administrator
   accepts a notice first.**
2. Everything can be heard, and a text warns of the law.
3. A fixed list of bands in the code.
4. No sound until the project's legal review.

## Decision outcome

Chosen option: 1. Option 2 leaves the decision to whoever happens to listen. Option 3 is
right for one country and one day only. Option 4 also withholds what nobody doubts.

- Each band of a plan is `general`, `private` or `unsettled`, and `unsettled` unless
  somebody has said otherwise. There is sound only if the **whole width** of a channel lies
  in bands that are `general`. Between two bands, outside the plan and without a plan it is
  silent. The width is that of the channel, whose filter fades out over 1 kHz more.
- **A correction of the frequency opens nothing.** Whoever sets a radio says how far its
  crystal is off, and nobody can check that. So a channel has to be meant for everybody both
  where it is said to be and where it would be without the correction.
- The **controller** decides, before a machine with a radio is asked for sound, and again
  for everybody who listens whenever a plan, a notice, a role or a sign-in changes. The
  console only explains the answer.
- **An administrator accepts the notice** with their password, for the whole platform. If
  the text gets a new meaning it gets a new version, and has to be accepted again, as after
  a backup was restored. Choosing a plan, and changing the one in use, needs the password
  as well. No program can do these things.
- **When nobody knows, it is silent.** If a right has changed and the database cannot be
  read, all sound ends.
- **Operators and administrators** can listen. Viewers cannot.
- The audit log says who accepted or withdrew the notice, who changed or chose a plan, and
  who began to listen to which radio. It does not say to what frequency, because that would
  be a record of what people like to hear.
- What a scan notes about a signal is no content: frequency, width, time and level.
- **Decoding and recording** follow the same rule when they come: what is not known to be
  meant for everybody is not kept. Messages between other people stay locked in every
  published version until the legal review.

### Consequences

- Good: nothing private is heard because somebody turned a knob.
- Good: the rule holds for the console, for programs and for listening along with a scan,
  because they all go through one check.
- Bad / trade-off: without a plan nothing can be heard, and none is in use until an
  administrator chooses it. The one for the United Kingdom comes with the platform. Each of
  its lines is compared with the table of the authority by a test, and what is `general` in it
  was decided here, not by the authority. Elsewhere somebody has to write a plan first.
- Bad / trade-off: an administrator who writes `general` beside a band can hear it. The
  platform cannot check that. It is a decision of a person, and the log has their name.
- Bad / trade-off: a stick whose crystal is off by 50 ppm loses the last channels at the
  edges of a band.
- Bad / trade-off: a transmission that is meant for everybody, in a band that also carries
  others, needs a line of its own in the plan.
- Security impact: whoever takes over the controller, or a machine with a radio, can hear
  everything that this machine can receive.

## More information

- [Security and privacy](../../sdr/SECURITY.md)
- [Who may listen to what](../../sdr/API_REFERENCE.md#listening)
- Wireless Telegraphy Act 2006 (2006 c. 36), section 48, at legislation.gov.uk
