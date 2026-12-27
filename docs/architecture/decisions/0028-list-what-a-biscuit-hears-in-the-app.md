---
status: accepted
date: 2026-12-24
deciders: infamousrusty
---

# 0028. List what a Biscuit hears in the app, from memory

## Context and problem statement

The app can start a scan on any Biscuit, and then shows three numbers. What was
found is somewhere else: for a Biscuit behind a Bluetooth proxy, the last
device and the last access point on its device page in Home Assistant; for the
app's own, on the MQTT broker. The owner asked (2026-12-24) for an interface
that is usable and interactive, with a real Biscuit connected through a proxy.
The first thing anyone wants from a scan is the list.

[ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)
kept observations out of the app on purpose: the app needed the state of a
Biscuit, not what it saw. With a list in the app that reasoning no longer
holds, so this record changes it, and says within which limits.

What a scan hears is personal data: names of networks and of people's devices,
and addresses that identify them.

## Decision drivers

- The list is useful while the scan runs: up to date within seconds.
- Least data, for the shortest time. Nothing new on disk, on the broker or in
  Home Assistant's history.
- The operator's privacy options hold here as they do everywhere else.
- A hostile radio nearby can announce any name and any number of devices. It
  must not be able to exhaust memory, break the page or run anything in it.
- The same list for a Biscuit behind a proxy, on the app's own Bluetooth and on
  a serial cable.

## Considered options

1. **A small table in memory where the Biscuit is connected, read on request.**
2. **Store every observation in the receiver's index** and use the data views.
3. **Read Home Assistant's entity states.**
4. **Stream each observation to the browser.**

## Decision outcome

Chosen option: 1.

**The table** (`bridge/biscuit_bridge/heard.py`, vendored into the integration
as part of the shared core). One entry for each access point, Bluetooth device
or Wi-Fi client: the name it gave last, its type or security, channel, last and
strongest signal, how often it was heard, and when first and last. At most 500
entries, the one not heard for longest making room for a new one, and each
dropped 30 minutes after its device was last heard (looked at once a minute, so
also when nobody scans or reads any more). It lives in the process that holds
the connection, is never written anywhere, and ends with the process, with the
config entry, when the operator clears it, or when the app's own Bluetooth
connects to another Biscuit.

**What it holds of an address.** Bluetooth devices and Wi-Fi clients are listed
under the identifier `mac_mode` gives them: a keyed hash by default. The address
itself is used only to find the entry again, as a hash under a random key that
lives as long as the table. That key is why two devices of one vendor stay two
entries when `mac_mode` is `truncated`. Access points are listed with their
BSSID, as in the integration's "Last access point" and the MQTT topic. A Wi-Fi
client's entry also names the BSSID it was last heard with, so the list says who
was on which network: under the pseudonym, for the same 30 minutes, in memory
only.
Sightings weaker than `min_rssi` are left out, access points among them, and are
not counted (since 1.0.0-alpha.10; before, the floor did not hold for access
points). One function applies these options for the list, for MQTT and for the
entities (`bridge/biscuit_bridge/sighting.py`). The options are those of whatever holds the connection: the integration
entry's for a Biscuit behind Home Assistant, the app's for its own Bluetooth or
cable. `drop_randomised`, which leaves out randomised addresses, exists only in
the app.

**How the app gets it.** Two WebSocket commands, `biscuit_recon/observations`
and `biscuit_recon/observations/clear`, for administrators only, over the
channel of ADR-0016. One answer holds the 300 devices heard most recently and
the total, and always fits the app's message limit. Beside the list it says
whether the Biscuit is connected, what it is scanning, and the last error it
reported, without any address in it. The app checks every field
again, and serves its own Biscuit's table through the same shape:
`GET api/control/devices/{local|ha/…}/heard`. The device list
(`biscuit_recon/devices`) still carries nothing observed.

**In the browser.** The page asks every two seconds while it is open and in
front, and not otherwise. Names are set as text; control characters and text
direction overrides are removed at the source.

### Why not the others

- **Storing** everything is wanted too, and comes as its own change, because it
  needs what storing personal data needs: a switch that is off by default,
  retention, export profiles and erasure. A list that is gone in half an hour
  needs none of that, and an operator who only wants to look should not have to
  store.
- **Entity states** hold one device of each kind, are written to the recorder's
  database, and would make the app read whole states.
- **Streaming** repeats the same device many times a minute. The page would
  build the same table in the browser, start empty at every visit, and need a
  second kind of connection through ingress.

### Consequences

- Good: a scan started in the app shows its results there, on every transport.
- Good: nothing to configure and nothing to clean up.
- Trade-off: the list is a look at the present. It is lost when Home Assistant
  or the app restarts, or the integration is reloaded.
- Trade-off: the app and the integration have to be of the same generation. An
  integration that does not know the command is reported as older than the app,
  with the version to install.
- Residual risk: for up to 30 minutes the names and pseudonyms of up to 500
  devices are in memory, readable by any Home Assistant administrator. An
  administrator can already read the latest of each kind from the entities, and
  every raw line through ADR-0027.
- Residual risk: a radio that announces a new address every few milliseconds
  can push genuine devices out of a full table. The page says that the list is
  full and how many made room.

## More information

- Amends [ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md),
  whose device list is unchanged, and leaves
  [ADR-0023](0023-live-observation-data-model.md) as the record for storage.
- Amended by [ADR-0035](0035-listen-for-several-things-in-turns.md): detections
  and disconnect frames are listed too, with room of their own beside the 500
  devices, and the page names what had to make room instead of counting it. The
  device list carries what the Biscuit said went wrong last, addresses replaced.
- Tests: `bridge/tests/test_heard.py`, `test_heard_runner.py`,
  `test_ha_devices.py`, `test_webui_control.py`;
  `tests/ha_integration/test_websocket.py`.
