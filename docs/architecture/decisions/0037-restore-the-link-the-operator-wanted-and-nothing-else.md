---
status: accepted
date: 2026-12-26
deciders: infamousrusty
---

# 0037. Restore the link the operator wanted, and nothing else

## Context and problem statement

The app's own Bluetooth link to a Biscuit can end at any time: the Biscuit is
switched off, walks out of range or restarts. The app did not notice. It showed
the Biscuit as connected until the next command failed, and then waited for the
operator to connect again. A recording that was meant to run overnight ended
with the first interruption.

A Biscuit accepts one connection at a time. An app that always connects by itself
therefore locks out the phone app, and any other program.

## Decision drivers

- What is shown is true: a lost link is said at once, over MQTT too.
- Nothing is transmitted that the operator did not ask for.
- The operator can always get the Biscuit back from the app.
- A Biscuit that is away, or keeps dropping the link, is not hammered.

## Considered options

1. **Restore the link that the operator last asked for, but not what ran on it.**
2. **Restore the link and the scan.**
3. **Connect to any Biscuit in range.**
4. **Only say that the link was lost.**

## Decision outcome

Chosen option: 1.

- The app remembers one intent: the Biscuit that the operator connected to. A
  connect that worked sets it, and a disconnect clears it. It is kept in `/data`,
  so that a restart goes back to it as well.
- A link that ends without being asked to is restored to that Biscuit only. The
  first attempt comes after a second. The pauses double up to a minute, each
  shortened by up to a quarter at random. They start again from a second only
  once a link has held for a minute.
- No scan and no attack is started again. Only a command starts one, so the
  confirmation of an attack is never used twice.
- Scans that take turns ([ADR-0035](0035-listen-for-several-things-in-turns.md))
  end with the link as well, as before: at once now, and the page says that the
  link was lost, also when it is back by then. One press starts the same choice
  again.
- **Release for 10 minutes** leaves the Biscuit to another program and then takes
  it back: sooner if two searches in a row did not find it, so that somebody has had it,
  and a later one does. The link is `pending` until it is back. Disconnect lets go of it for good.
- `release` is taken wherever `disconnect` is, over MQTT too
  ([ADR-0036](0036-decide-by-class-who-may-use-a-command.md)): it sends nothing to
  the Biscuit, and the worst it does is to let go of it.
- `ble_auto_reconnect` switches all of this off except for saying that the link
  was lost. It is on by default.
- A connect that fails is reported and not repeated: the operator is there and
  sees why.

### Consequences

- Good, because an unattended node recovers by itself, and an automation can tell
  a Biscuit that was lost from one that nobody wants (the `link` topic).
- Good, because a Stop can be sent again as soon as the link is back.
- Bad, because a scan does not go on after an interruption. An automation can
  start one when `link` becomes `connected`.
- Bad, because the app holds a Biscuit that the phone app may want. The release,
  and the text that says so, are there for that.
- Neutral, because the integration's own link, through Bluetooth proxies, is not
  part of this decision. Turns go on there after an interruption, because the
  integration remembers what the Biscuit was last asked to do and by whom.

## Pros and cons of the other options

- **Restore the scan too**: a Biscuit could transmit, or go on collecting, hours
  after the person who asked for it has left, and the app cannot tell whether it
  is still scanning by itself.
- **Any Biscuit in range**: it may be somebody else's.
- **Only say it**: an unattended node stays silent until somebody looks.
