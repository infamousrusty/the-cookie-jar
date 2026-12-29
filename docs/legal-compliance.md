# Lawful use, data protection & compliance

This system observes nearby wireless devices. Read this before deploying it.
Nothing here is legal advice; it is the engineering-and-compliance framing the
design assumes, for a UK context.

## 1. The data is personal data

A device MAC address, combined with RSSI and (via a node's GPS) location and
time, can single out and track an individual's device. Under the **UK GDPR** and
the **Data Protection Act 2018**, that makes it **personal data**, and
systematic observation of people's devices can amount to monitoring. A
pseudonymised (hashed) identifier is still personal data — pseudonymisation
reduces risk but does not take the data outside the regime.

You are the **controller** for whatever you collect. That carries obligations:
a lawful basis, purpose limitation, data minimisation, storage limitation,
security, and (often) transparency and a DPIA.

## 2. Authorised scope only

Deploy only where you have a lawful basis and authority:

- **Your own estate / assets** — surveying your own premises, tracking your own
  tagged equipment, home automation and presence on your own property.
- **A documented security engagement** — with written authorisation and a
  defined scope from the asset owner (standard penetration-testing ground
  rules).
- **Research you are permitted to run** — on your own equipment / in a lab, or
  with the relevant permissions.

Do **not** use it to track or profile people who have not consented and whom you
have no lawful basis to monitor, to follow individuals, or to capture the
**content** of third parties' communications. Intercepting the content of
communications without lawful authority engages the **Investigatory Powers Act
2016**; unauthorised access to systems engages the **Computer Misuse Act 1990**.
"Capture" features must be confined to your own traffic or an authorised,
scoped engagement.

## 3. Data-protection controls built into this project

| Principle | How the project supports it |
|---|---|
| **Data minimisation** | `mac_mode` for the addresses of Bluetooth devices and Wi-Fi clients: `raw` / `hashed` / `truncated` (`bridge/biscuit_bridge/identity.py`). Access points keep their address and network name. RSSI floor to drop far-field noise; option to drop randomised MACs; GPS can be disabled per node. |
| **Storage limitation** | Uploads are deleted after `receiver_retention_days` (14 by default) while the receiver runs, but for those that a finding rests on that somebody works on. No entity puts what a scan heard into Home Assistant's history, except the opt-in "New device seen" events: the two "last" sensors are off by default and have a time as their state (`tests/ha_integration/test_history.py` reads the database after a scan). The example configuration (`homeassistant/configuration.yaml`) sets `recorder.purge_keep_days`, leaves those times out as well and purges them every night; `tests/ha_integration/test_examples.py` compares its patterns with the entities of a real Home Assistant. An install without it keeps the times as long as the recorder's own default says. See the table below. |
| **Security** | TLS to your own broker, per-node credentials and ACLs, access through Home Assistant's own sign-in — see `security.md`. |
| **Pseudonymisation** | Keyed BLAKE2b hashing; rotate the key to break linkability across periods. |
| **Purpose limitation** | Topic/entity schema surfaces only observation metadata, not payload content. |

Default posture out of the box: `mac_mode = hashed`, `min_rssi = -95`,
`purge_keep_days = 7` (in the example configuration). Tighten these to your actual
purpose and retention need.

### What is stored, where and for how long

"The app" is The Cookie Jar's app; "the integration" is its other half, which runs
inside Home Assistant (`the_cookie_jar`). Observations are what a Biscuit hears
around it, or another board.

| What | Where | How long | Who can read it | How it is deleted |
|---|---|---|---|---|
| Live results: names, identifiers as `mac_mode` says, network addresses, signal, what a scan found (cameras, trackers), who claims to send disconnect frames, and up to three names of networks that a Wi-Fi client asked for | Memory of the app, and of the integration for the Biscuits it reaches | Half an hour after it was last heard; at most 500 devices, 100 more that a search reported, 100 detections and 50 entries of disconnect frames | Administrators of Home Assistant | By itself; at a restart |
| Other boards you added: the name you gave each, its firmware, and its serial port or Bluetooth address | `/data/devices.json` in the app | Until the board is removed | Administrators, in the app | Remove the board |
| Raw lines of a capture, for a Biscuit the integration reaches | Memory of the integration. The app replaces names, addresses and positions in each line as it reads it, and keeps only that version, in its memory | Until the window is cleared, or 3 minutes after it ends; the app's version until it is discarded, or 15 minutes | Administrators of Home Assistant. `capture_enabled` switches the app's side only | By itself; at a restart |
| The Biscuits you added: name, address, serial number, firmware version, region of the terms | Home Assistant's configuration folder | Until the entry is removed. Home Assistant keeps the address in its registries for 30 days more | Users of Home Assistant (name, address, serial number); administrators, the rest | Remove the entry |
| Observations over MQTT (`observation/…`): Bluetooth devices and Wi-Fi clients as `mac_mode` says, access points with their address and network name as heard | Not kept by the broker: delivered once | None there; every subscriber keeps what it wants | Whoever may read the node's topics | Nothing to delete at the broker |
| State over MQTT (`devices`, `connected`, `scan`, `telemetry`, counters of the receiver): Biscuits in range with name and address | Broker, as retained messages | Until replaced | Whoever may read the node's topics | An empty retained message to the topic |
| Link, scan state, counts and other sensors; when a Bluetooth device and an access point were last heard, if somebody switched those sensors on; the opt-in "New device seen" events; the opt-in senders of the receiver, by the names you gave them, with when their data came and how much they heard, and the opt-in "New finding" events; and the actions that were run, with their arguments. Up to 1.0.0-alpha.9 also what was last heard: see [below](#history-from-before-100-alpha10) | Home Assistant's recorder database | `recorder.purge_keep_days` (Home Assistant's default is 10 days) | Users of Home Assistant who can see the entity | `recorder.purge_entities`, or by age |
| Original uploads: whole wardrive files with addresses, network names, positions and times | `/data/receiver/archive` in the app | `receiver_retention_days`, 14 by default, 1 to 365. One that could not be read is set aside for 14 more days. **Only while the receiver runs**: when it is switched off, or cannot start, nothing is deleted | Administrators, in the app; every download is audited | By age, or one upload under **Data**, which also needs the receiver to run: delete what you do not want to keep before you switch it off. The database copy is overwritten; [single entries can stay a while](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#known-limits) |
| The index of those uploads | `/data/receiver/wardrive.sqlite3` | As long as the upload it came from | Administrators, in the app | With the upload |
| Devices that are remembered, only if `receiver_remember_devices_days` is above 0 (it is 0 by default): address, name, vendor, what each is taken for, and when, how often and how strongly it was heard. Never where, or by which node | In that index | So many days after it was last heard, up to 3650. [Some are never remembered](architecture/decisions/0094-one-record-for-each-device-and-ten-kinds.md) | Administrators, in the app | By age, while the receiver runs, or all of them by setting the option to 0. What came from an upload that somebody deletes goes with it |
| Review states and notes on observations, and what was taken off the map | In that index, and in `annotations.json` beside the upload in the archive. If that file could not be read once, what it had stays there as `annotations.unreadable.json` | As long as the upload | Administrators, in the app | In the app, or with the upload |
| Findings: what [stood out](findings.md) in an upload, with addresses and network names | In that index | As long as an upload speaks for them | Administrators, in the app | With the uploads |
| What people decided about findings: a status, notes, and the user id of who wrote them | `/data/receiver/finding_decisions.json` | As long as the finding. *False alarm* and *Trusted* stay after it, without the notes, as a digest of the rule and the address. **Uploads of a finding that is *Being worked on* are not deleted by age** until its status is another one, at most 200 for each | Administrators, in the app | By itself, or by another status. An upload can be deleted by hand all the same |
| An index that was replaced, because it was damaged and somebody [made it anew](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#making-the-index-anew): everything that was in it, also of uploads that are deleted later | `/data/receiver/archive/quarantine`, and so in backups of the app | 14 days | Administrators, on the disk or in a backup; the app does not show it | By age, while the receiver runs. An upload deleted in the app goes from it with the rest of that file |
| Saved searches, whose text can be an address or a network name, and added lookup lists | `saved_searches.json` and `lookup_lists.json` in `/data/receiver` | Until deleted | Administrators, in the app | In the app |
| Audit trail of the receiver: who did what with the data, with the Home Assistant user id, and for an export the filters it used. A text that was searched for stands there as a keyed digest, not as it was typed | The same database as the index, and its key in `audit_key.json` beside it | 12 months, while the receiver runs | Administrators, in the app | By age, or with the app's data |
| Exports. [A share-safe one](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#exports) hides addresses, names and exact places and times, and is personal data all the same. Whoever uploads one to a public map, such as WiGLE, publishes it; the app sends none anywhere | Not kept by the app: they go to the browser that asked | As long as that file is kept | Whoever holds the file | By whoever holds it |
| [Audit log](audit-log.md) of commands (every one that attacks, transmits, captures or manages the Biscuit, with the Biscuit's address, the Home Assistant user id of who asked, and what was sent, which can name a network or a device: treat it as confidential) and the record of accepted terms, with the name given | `/data/biscuit-audit.log` and `biscuit-acceptance.jsonl` in the app; the same names in Home Assistant's configuration folder for the integration | No limit | Whoever can read those folders | By hand |
| Log of the app, and Home Assistant's own log for the integration: Biscuit addresses in connection messages, the audit lines again with their user ids, and the record of accepted terms | Home Assistant host | As the host or Home Assistant rotates its logs | Administrators of Home Assistant | By the host or Home Assistant |
| Upload nodes: names, and tokens as SHA-256 digests | `/data/receiver/sources.json` | Until the node is revoked | Administrators, in the app (never the token) | In the app |
| Settings of the app, with the broker's address and account; its password is in `options.json` | `/data/options.json`, `/data/bridge.toml`, `/data/receiver.toml` | Until changed | Administrators of Home Assistant | With the app |
| Keys for the pseudonyms | `/data/mac_hash.key`, or the option `mac_hash_key`; `/data/receiver` for first-seen events; the integration's configuration entry | Until deleted or changed | Whoever can read those folders | Delete the file or change `mac_hash_key`; for the integration, remove the Biscuit and add it again. Earlier pseudonyms can then no longer be linked to new ones |

### History from before 1.0.0-alpha.10

The sensors "Last BT observation" and "Last Wi-Fi AP" had the last device's
identifier or the last network's name as their state, and name, address and signal
as attributes, so Home Assistant's recorder kept each of them. The Biscuit's own words
about an error, which can name a network or a device, were an attribute of its sensor
"Connectivity", and with the example package also of "Biscuit last command result".
That history goes by age (10 days, unless `recorder.purge_keep_days` says otherwise).

To clear it at once, first restart Home Assistant and take over every Biscuit: until
then the old integration goes on writing it. Then run this action under **Developer
tools → Actions**, with the ids that your entities have:

```yaml
action: recorder.purge_entities
data:
  keep_days: 0
  entity_id:
    - binary_sensor.connectivity          # of every Biscuit
    - sensor.biscuit_last_command_result  # of the example package
  entity_globs:
    - sensor.*last_bt_observation*
    - sensor.*last_wi_fi_ap*
```

Backups from before keep what they have. So does one from the first seven days after
the update: for so long Home Assistant keeps the last value of an entity that is gone,
here the two that the app had over MQTT, in `.storage/core.restore_state`.

### Backups

A full backup of Home Assistant contains the app's `/data` and the
configuration folder, and the recorder database unless its history is left out.
So it holds everything above that is on disk, for as long as the backup is kept.
Deleting an upload does not take it out of a backup. Uninstalling the app deletes
its `/data` and leaves the integration, its files, the recorder and the broker as
they are ([how to take the integration away first](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md#the-home-assistant-integration)).

## 4. Before you deploy — checklist

- [ ] Documented **purpose** and **lawful basis** for what you collect.
- [ ] Deployment is within an **authorised scope** (your estate / written
      engagement / permitted research).
- [ ] **DPIA** considered — monitoring of this kind usually warrants one;
      consult the ICO's guidance on DPIAs and on surveillance/BWV-style
      processing.
- [ ] **Minimisation** set: choose the weakest identifier that meets the purpose
      (prefer `truncated`/`hashed` over `raw`); disable GPS where not needed.
- [ ] **Retention** set to the minimum necessary; purge verified.
- [ ] **Transparency** addressed where people could be observed (signage /
      notice), unless an exemption applies.
- [ ] **Access** to the data restricted; security checklist in `security.md`
      completed.
- [ ] Vendor firmware treated as **untrusted** — never executed or flashed from
      this tooling.

## 5. Offensive commands (attacks)

The Biscuit firmware includes offensive capabilities (deauthentication, beacon/
probe/BLE spam, "evil portal" captive-portal credential capture, karma). This
build catalogues and can forward those documented commands, **gated** behind a
master switch, an explicit per-invocation confirmation, and mandatory audit
logging (see `command-catalogue.md`, which also lists the commands that transmit
without this gate). The gating and logging are safety and
accountability controls — **they are not authorisation**.

Use offensive commands **only** on equipment you own or are **explicitly
authorised in writing** to test, within a defined scope. In a UK context:

- **Deauth / jamming / interference** — can engage the **Wireless Telegraphy Act
  2006** (e.g. s.68) and cause unlawful interference to others' communications.
- **Evil portal / karma / credential capture** — capturing other people's
  credentials or traffic without authority engages the **Computer Misuse Act
  1990** and the **Investigatory Powers Act 2016** (unlawful interception).
- **Beacon/BLE spam** — can constitute unlawful interference and disrupt others'
  devices.

Attacks are **off by default**, never automated, and never fired from a trigger.
Keep them disabled unless you are actively running an authorised engagement, and
retain the audit log as part of your engagement records.

## 6. References (verify current versions)

- ICO — Guide to the UK GDPR; Data protection impact assessments.
- NCSC — device and network security guidance.
- Data Protection Act 2018; UK GDPR; Investigatory Powers Act 2016; Computer
  Misuse Act 1990.

If a deployment could affect other people, get the data-protection position
signed off before switching nodes on, not after.
