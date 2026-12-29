---
status: proposed
date: 2026-12-29
deciders: infamousrusty
---

# 0093. What the app's own devices hear can be kept, in one archive with everything else

## Context and problem statement

A Biscuit, a board and the software radio hear for as long as they listen, and the app showed
that from memory only ([ADR-0028](0028-list-what-a-biscuit-hears-in-the-app.md)): half an hour
later it was gone. What a phone or a script sends is archived, searched and exported. The
operator wants to see all of it in one place, whatever it came from.

Which of it is kept, where, and who decides?

## Decision drivers

- One archive, one index, one clean-up and one set of categories.
- Nothing is kept that nobody asked for.
- The operator's privacy setting holds for what is kept as for what is shown.
- A receiver that is away must not cost anything, and nothing may be there twice.

## Considered options

1. **The bridge hands the lists that it shows to the receiver, over the receiver's local
   socket and as the same device lines that others send, for each device that somebody has
   switched on.**
2. The bridge keeps a database of its own.
3. Each device gets a token and sends to the port like a node.
4. The raw lines of a Biscuit are recorded and uploaded.

## Decision outcome

Option 1 (`bridge/biscuit_bridge/recorder.py`).

- **Upload nodes** lists this app's Biscuit, those in Home Assistant, the boards and the
  radio, with a switch each. All are off. Each use is in the audit log.
- It is read from the lists that `sighting.py` has let through. So what is weaker than
  `min_rssi`, or left out by `drop_randomised`, is not there, and a Bluetooth device has the
  name that `mac_mode` gives it.
- Never kept, whatever is switched on: Wi-Fi clients and what they look for, a client that
  leaves its network, what an iBeacon calls itself, and of the radio everything that has no
  name of its own by design, such as key fobs and tyre sensors.
- What was heard before the switch is not kept.
- A device is written down once a minute at most, with how often it was heard, or sooner when
  it is 10 dB nearer. The receiver makes no difference between these lines and those of a
  node: they are thinned, archived, counted and deleted the same way
  ([ADR-0092](0092-live-data-in-confirmed-batches.md)).
- The radio keeps its own history of results, by its own setting. Here it is read on from the
  last result that was stored, so a pause of the receiver leaves no gap.
- Spectra, recordings of signals and signals that nobody decoded stay with the radio. They
  name no device.

Option 2 would be a second place to search, limit, back up and delete. Option 3 would have
the app talk to itself through the network. Option 4 would store the addresses of people's
devices that the setting hides.

### Consequences

- Good: search, map, exports, categories and deletion by age hold for everything.
- Bad: these observations have no position. No device of the app says where it is.
- Bad: with `mac_mode` on `hashed`, a Bluetooth device from here and the same one from an
  upload are two devices in the index: an upload has the address that the node wrote down.
- Bad: with `truncated`, all devices of one maker are one.
