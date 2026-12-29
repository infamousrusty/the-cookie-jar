---
status: accepted
date: 2026-12-29
deciders: infamousrusty
---

# 0095. Findings come from modules that look at each upload, and say why

## Context and problem statement

The app stored and sorted what sensors heard, and judged nothing of it. What looked like a
judgement came from other programs, such as the detector on a phone, and those send a
conclusion without what it rests on. The operator wants the app to say itself what stands out,
on every radio, with reasons that a person can check.

## Decision drivers

- A person has to be able to see why, what else it could be, and what is not known.
- No weak sign may look like proof, and an unknown device is not a bad one.
- It works on a small machine, and never makes a sender wait.
- Better rules have to reach what was stored before.
- What is deleted is gone, also from everything that was derived from it.
- A module for another radio must not need a change to the others.

## Considered options

1. **Modules with one interface that look at an upload once it is in the index, in the
   background.**
2. Rules that are applied to each line while it arrives.
3. An engine for streams or rules beside the app, such as Sigma with a SIEM, or Zeek.
4. A model that is trained on what is normal.

## Decision outcome

Option 1 (`receiver/wardrive_receiver/detection/`, `service/detector.py`).

- A **module** has a name, the radios it reads, what it needs of a sensor, its rules, and
  `look(view)`, which gives what it found in one upload. It reads the index and writes
  nothing. A module that fails costs its own findings of that upload.
- A **rule** has everything that is true of all its findings: what it is taken for, severity,
  possible harm, the kind of evidence, where its confidence begins, what else it could be, and
  what cannot be known. Tests refuse a rule without the last two.
- **Confidence** is where the rule begins plus named reasons, each with its own points, kept
  between 5 and 95 %. All of them are shown. It is no measured probability, and the
  documentation says so.
- **Six values stay apart**: severity, confidence, evidence, possible harm, how often, and by
  how many senders. No total is made of them.
- A **finding** is what all uploads say of the same rule and subject. `finding_said` has a row
  for each upload, so an upload can be taken out again. `examined` has which release of the
  rules looked at an upload; with another release all are looked at again.
- **What people decide** is in a file beside the index, because the index can be made anew.
  The key of a finding is a digest of rule and subject, so it is the same in every index.
- *Being worked on* keeps the uploads of a finding from being deleted by age, and nothing else
  does. *Trusted* is about one finding, never about a device.
- The word of another program is a rule of its own, with at most 50 %.

Live data becomes an upload every five minutes, so it is looked at within that time.

Option 2 sees one line at a time. A tracker that comes along, a network that lost its password
or a flood are only seen over many, and it could not look at older data. Option 3 is another
service to run and secure on a small machine, and none has rules for these radios. Option 4
cannot say why, and there are no recordings yet to train or test it with.

### Consequences

- Good: 100,000 records are looked at in about half a second, after 15 seconds of storing
  them (measured on the development machine with made-up records).
- Good: a new radio is a new module, and its first release looks at everything stored.
- Good: nothing reaches a sensor. The modules only read.
- Bad: up to five minutes pass before something that arrives live is a finding.
- Bad: at most 500 findings of each module are kept for one upload.
- Bad: how often each rule is right is not known until there are recordings with known content.
- Bad: *False alarm* and *Trusted* keep a digest of an address after its uploads are gone.
  Whoever has the file and tries all addresses can find it out. It is as well protected as the
  index, and is in the overview of what is kept.
