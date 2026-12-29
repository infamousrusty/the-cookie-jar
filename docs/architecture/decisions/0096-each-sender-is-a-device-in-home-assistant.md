---
status: accepted
date: 2026-12-29
deciders: infamousrusty
---

# 0096. Each sender is a device in Home Assistant, if somebody wants that

## Context and problem statement

Phones, boards and radios send to one receiver, and Home Assistant saw one number for all of
them. The operator wants to see there what each device hears, sorted by kind, whether it is
still there, and to be told when something stands out.

## Decision drivers

- An automation has to be able to act on one device and on a finding.
- What reaches the broker is read by whoever may read the broker, and the recorder keeps it
  beyond the receiver's retention.
- A device that says nothing must not look as if there were nothing to hear.
- The receiver has no connection to the broker, and is to stay that way.
- The rule files for brokers that are published already must go on working.

## Considered options

1. **One device for each sender, with a state, a time and counts, and one event entity for
   new findings. Off by default.**
2. One entity for each device that was heard.
3. The same as option 1 through the Home Assistant integration of the app instead of MQTT.
4. The numbers of each sender as attributes of one sensor.

## Decision outcome

Option 1. The receiver works out what may be told (`service/home.py`), the bridge asks for it
with each poll, rebuilds it field by field and publishes it (`receiver_senders.py`).

- **State** is one of six words and never "clear" or "safe". A sender of files cannot be told
  from one that is off, so it is `quiet` and not `offline`.
- **Counts** are devices within the last hour in ten groups, the ones of the app's pages. No
  address, network name or position leaves, and a finding is its rule and its ratings: its
  sentence can hold all three.
- **The names** of the senders are published. Without them nobody could tell which is which.
  That is the main reason why it is an option and off.
- How many findings are open is always published, like the other counts of the receiver.
- **A sender is one message** (MQTT device discovery, in every supported release of Home
  Assistant), under the discovery topics that a node may write already.
- **What was announced is written to a file** before it is announced. A node may not read
  discovery topics, and a retained message that nobody remembers would leave a dead device in
  Home Assistant for ever.

Option 2 makes entities by the thousand, most of them seen once, and hands the broker every
address. Option 3 needs a second way from the receiver to the integration, and leaves out
those who run the bridge without the app. With option 4 the recorder keeps every attribute with
each change, and there is no history of one number.

### Consequences

- Good: a dashboard, an alarm for a quiet sensor and one for a finding need no new code.
- Good: the broker's rules and the receiver's isolation are as before.
- Bad: counts by the hour show when somebody is out with a phone. The documentation says so.
- Bad: one more small file in `/data`. If it is lost, a sender that is removed afterwards
  stays in Home Assistant until somebody deletes its device.
- Bad: up to a minute passes until Home Assistant knows, and new findings that wait in memory
  are lost with a restart. The page has them.
