# Files: import, signatures and duplicates

!!! info "Status: design, not yet implemented"
    The "today" column was read from this repository on 25 December 2026.

## 1. Summary

Anyone can take data out of the app and put it back, into the same installation
or another, without hardware: JSON or CSV, from the app's own page.

Two different protections, which are easy to confuse:

- **Hashes stop duplicates.** The same data imported twice counts once, also when
  it comes in another file, another format or together with new data.
- **Signatures show origin.** A signed file came from a known installation and
  was not changed. A signature does not stop duplicates, and does not prove that
  an observation is true.

## 2. Today and after

| | Today | After |
| --- | --- | --- |
| Export JSON, CSV | Yes | Yes, optionally signed |
| Import in the app's page | **No.** Only over HTTPS with a node's token | Yes, for administrators |
| The same file sent again | Kept **twice**, unless the sender sets an `Idempotency-Key` | Recognised, not stored again |
| Two files that overlap | All records kept twice | Only the new records are added |
| Changed on the way | Not noticed | Noticed when signed |

## 3. Three levels of duplicate check

| Level | Compared | Answer |
| --- | --- | --- |
| File | SHA-256 of the bytes | "Already imported on 3 January", with a link |
| Record | A record identifier | "Added 120, 380 were already here" |
| Live batch | Batch number of the sender | Silent; see the [gateway](bluetooth-gateway.md#nothing-lost-nothing-twice) |

### The record identifier

A keyed hash, HMAC-SHA-256, over a fixed list of fields: kind, address, time,
source, channel, signal and position. The key belongs to the installation and
never leaves it.

- **Why keyed.** A plain hash of an address and a time could be undone by trying
  addresses, and would give away what a share-safe export hides.
- The identifier travels in the export with the installation's public id. Whoever
  imports it compares it as it is, and does not need the key.
- A file from elsewhere has no identifiers. The importing installation computes
  its own.
- **A record without a time has no identifier.** Two sightings cannot be told
  apart from one repeated, so for those only the file check applies, and the
  result says so.

The check is a unique index in the database, in the same transaction as the
import. Two imports at once cannot both add a record.

## 4. The signed file

One file, so that it can be sent from a phone: a ZIP with exactly two entries.

| Entry | Content |
| --- | --- |
| `observations.csv` or `observations.json` | The export as it is today, plus the record identifier |
| `manifest.dsse.json` | The signed manifest |

The manifest holds the format and version, SHA-256 and size of the data, number of
records, time of export, the app's version, the installation's public id and the
privacy setting the export was made with. No name of the installation, no
position, no user.

- **Signature: Ed25519**, in a DSSE envelope. DSSE signs the exact bytes, so
  there is no question of how JSON is written.
- The key is made at first use, stays in the app's private storage, and is part of
  Home Assistant's backup. Restoring a backup on a second machine makes two
  installations with one identity; the page offers a new key for that case.
- This key signs an operator's data. It has nothing to do with releases, which
  stay without long-lived keys.

A plain CSV or JSON remains possible in both directions.

## 5. What the operator sees on import

| Signature | Result |
| --- | --- |
| Valid, from this installation | Imported |
| Valid, from one the operator trusts | Imported, origin shown |
| Valid, unknown | The fingerprint is shown; import once, trust, or cancel |
| None | Imported after a confirmation, marked as unsigned |
| **Invalid, or data changed** | **Refused** |

Trust is a decision per fingerprint, compared with the sender over another
channel. It is recorded in the audit log and can be withdrawn.

## 6. The import itself

1. The page sends the file through Home Assistant to the app. Administrators
   only, audited with user, hash and counts.
2. The bridge streams it over the receiver's private socket. The app's upload
   port stays a separate boundary
   ([ADR-0007](../architecture/decisions/0007-separate-ingest-boundary.md)).
3. The receiver checks in this order: size, container, manifest, signature, hash,
   then parses. Nothing is parsed before the hash fits.
4. A **preview** shows records, period, kinds, origin and duplicates. Only then
   does the operator confirm.
5. Archive and index, as for an upload; an import can be deleted as a whole, and
   follows the retention period.

| Limit | Value |
| --- | --- |
| File through the page | 10 MiB, the receiver's present default. Home Assistant's own limit for a request that is not streamed is 16 MiB |
| Unpacked | Counted while unpacking, with the same record limits as an upload |
| ZIP | The two names above and no others; no directories, links, encryption or nested archives |

CSV written by the app puts an apostrophe before a cell that a spreadsheet would
run as a formula. The import of the app's own files takes it off again, otherwise
an export and import would change names.

Position: an export made share-safe has rounded positions and stays rounded. An
import cannot restore what was left out, and the page says which kind it is.

## 7. Work

1. File check: the hash of an upload becomes unique for its source. Existing
   doubles stay; nothing is deleted without being asked.
2. Record identifiers: a database step that fills in old records in the
   background.
3. Import page with preview, for plain files.
4. Signed export and import, trusted installations, new key.

Steps 1 to 3 need no new dependency. Step 4 adds `cryptography`, which the gateway
needs too.

## 8. Accepted when

- Export, delete, import gives the same records. Import again adds none.
- The same data as CSV and as JSON counts once.
- Two exports that overlap by half add only the other half.
- One changed byte in a signed file is refused.
- A ZIP that unpacks to more than the limit, has a third entry or a path in a name
  is refused without filling the disk.
- Two simultaneous imports of one file leave one copy.

## 9. Open questions

| Question | For |
| --- | --- |
| Time to fill in identifiers for a large existing database | Step 2, measured |
| Should a node's HTTPS upload be allowed to carry a signed file as well? | Later, if someone needs it |
