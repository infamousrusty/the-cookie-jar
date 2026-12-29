---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0054. Lease a radio to one holder at a time, and let a person come first

## Context and problem statement

A tuner is at one frequency at a time. People, the scanner and decoders all want it.
Two of them tuning at once gives each the wrong samples, and neither notices.

## Decision drivers

- A person at the console comes before a machine.
- A command that arrives late must not move a radio that somebody else has now.
- A crashed holder must not keep a radio for ever.

## Considered options

1. **A lease for a short time, renewed while in use, with a number that the agent
   checks when it applies a command.**
2. A lock without an end.
3. A lease that only the controller checks.

## Decision outcome

Chosen option: 1. The order is person, decoder, scan. A higher one takes the radio
from a lower one, and an interrupted scan waits and goes on. Two people do not take
it from each other; an administrator can, and that is logged.

Every command carries the run of the controller and the number of the lease. The
agent compares them **when it applies the command**, because with option 3 a command
that was already on its way would still arrive. Leases run out by a clock that does
not jump, because a machine without a battery for its clock changes its time after
the start. An agent that has lost its link stops the radio by itself.

Leases are held in memory. They last half a minute, so after a new start there is
nothing worth reading back, and the higher run makes every older command void. The
number of the run is in the database. When a restored one is behind, an agent says
which it has seen, and the controller goes on above that for its radios.

The lease is on the physical radio and not on a driver's view of it, because two
drivers can find the same stick.

### Consequences

- Good: samples always belong to the settings of the one who holds the radio.
- Bad / trade-off: the scanner stands still while a person listens on the same radio.
  Two radios solve it.
- Security impact: taking a radio from another person needs a role and leaves a trace.

## More information

- [Architecture](../../sdr/ARCHITECTURE.md)
