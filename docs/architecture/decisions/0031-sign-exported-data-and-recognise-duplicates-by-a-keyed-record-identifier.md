---
status: proposed
date: 2026-12-25
deciders: infamousrusty
---

# 0031. Sign exported data, and recognise duplicates by a keyed record identifier

## Context and problem statement

The owner wants to take JSON and CSV out of an installation and put them into the
same or another one, with signatures or hashes against duplicates (2026-12-25).
Today the app exports but cannot import in its page, and a file that is uploaded
twice without an `Idempotency-Key` is stored twice.

## Decision drivers

- The same data counts once, in any file, format or mixture.
- A changed file is noticed, and its origin can be checked.
- An export made to be shared does not give away what it hides.

## Considered options

1. **A keyed identifier for each record, and a signature over the file.**
2. A hash of the file only.
3. A plain hash for each record.
4. A signature only.

## Decision outcome

Chosen option: 1. Option 2 misses data that comes in another format or together
with new data. Option 3 could be undone by trying addresses. Option 4 does not
stop duplicates at all, because the same signed file is valid every time.

- Files are compared by SHA-256 of their bytes.
- Records are compared by an HMAC-SHA-256 over fixed fields, with a key that never
  leaves the installation. The identifier travels with the export. A record
  without a time gets none.
- A signed export is a ZIP with the data and a manifest signed with Ed25519 in a
  DSSE envelope. Unsigned CSV and JSON stay possible and are marked as such. A
  file with a wrong signature is refused.

### Consequences

- Good: overlapping exports can be merged.
- Bad / trade-off: a unique index and a one-time step for existing records.
- Bad / trade-off: a restored backup has the same key as the original.
- Security impact: one more key in the app's private storage. It signs an
  operator's data and nothing else; releases stay without long-lived keys.

## More information

- Design: [Signed files](../../ingest/signed-files.md)
- Builds on [0007](0007-separate-ingest-boundary.md)
