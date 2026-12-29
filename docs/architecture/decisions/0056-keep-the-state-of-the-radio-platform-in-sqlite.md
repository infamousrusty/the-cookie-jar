---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0056. Keep the state of the radio platform in SQLite, opened by one process

## Context and problem statement

[0028](0028-list-what-a-biscuit-hears-in-the-app.md) stores nothing of what the app
hears. A radio platform has accounts, settings, leases, bookmarks and a history,
and must have them again after a power cut. The receiver has a SQLite file but
changes its tables in place, without a version to go back to.

## Decision drivers

- What was confirmed must be there after a crash.
- Going back to the version before must be possible.
- One person looks after the machine.

## Considered options

1. **SQLite, opened by `controller` alone.**
2. PostgreSQL in a container of its own.
3. Files in JSON, as the app has them.

## Decision outcome

Chosen option: 1. A database server would add a network service, a password and an
upgrade procedure of its own, for a few rows a second. A measurement on a small
server gave 37,000 rows a second in batches of 50 that were each safely on the disk.
Files in JSON cannot change two things as one.

- `controller` holds a lock on the folder. A second one does not start.
- One thread has the one connection, and each piece of work is one transaction. A
  change and its line in the audit log are in the same one.
- Each entry is on the disk before the caller is told so (`synchronous = FULL`).
- Migrations are numbered files. Each applies as a whole or not at all, and a backup
  is written before the first. A database of a newer version is not opened.
- Going back means the older program and that backup. There are no migrations
  backwards, because nobody would test them.
- A backup holds no sign-ins, and is readable by the owner only. A restore also removes
  the tokens, or one that was removed since would open the door again. Accounts come
  back as they were, and `sdrctl` says so.
- Of the backups before migrations three are kept. The one just made is never deleted,
  and older ones only once the migration has succeeded.
- Signals and results will go into a second file with lighter rules, so that a busy
  band does not wear the disk. They are kept for a limited age and size.

This has to be looked at again when more than one machine must write, or when results
come faster than about a thousand a second for hours. Neither is planned.

### Consequences

- Good: nothing to install, and a backup is one file.
- Good: a killed process loses nothing that was confirmed. A test kills one.
- Bad / trade-off: all writing waits in one queue. A slow disk is felt everywhere.
- Bad / trade-off: the folder must be on a local disk. The locks of SQLite do not hold
  on many network shares.
- Security impact: only one program can read the accounts, and it has no port.

## More information

- [SQLite: write-ahead log](https://www.sqlite.org/wal.html)
- [API reference](../../sdr/API_REFERENCE.md#10-on-the-machine-itself)
