---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0040. Reading the upload index takes no lock, and one file may cost only so much

## Context and problem statement

The upload receiver keeps what nodes sent in an SQLite index, in one process with a
few worker threads (ADR-0006, ADR-0007). One lock ordered every use of that index, so
a question waited for whatever was in front of it. Storing an upload of 30,000 records
takes seconds, and for that time the app's page, the map and Home Assistant's sensors
had no answer.

An upload comes from a node with a token, and its size is capped. Its size says little
about what it costs to take apart, though: a file of a few kilobytes can hold millions
of cells or lists. The receiver shares its machine with Home Assistant, often a small
one.

## Decision drivers

- A question is answered in about the time it takes when nothing else happens.
- What an answer says is true of one moment.
- A deleted observation goes from the disk, also when somebody was reading it.
- An upload that was accepted is never lost.
- What one file can take of memory and time is known, and does not depend on who wrote
  it.

## Considered options

1. **Read connections of their own, without the lock** (SQLite's write-ahead log keeps
   the last state for whoever reads), and explicit limits on a file's shape.
2. **Store an upload in many short transactions**, and give the lock back in between.
3. **Move the storing of uploads to a process of its own.**
4. **Answer from a copy** of the counters while an upload is stored.

## Decision outcome

Chosen option: 1.

**Whoever reads takes no lock.** Each read opens the index read-only and begins a
transaction (`WardriveDatabase._read`). It sees the index as it was at that moment,
whatever is written meanwhile. Only what writes takes the lock
(`_serialized_sync_operation`). A test holds a writer open and asks every question that
there is. A new method has to be put on one of the two lists there.

**Reads have worker threads of their own.** What waits for a writer runs on the other
pool, however small it is, because two such waits would take both readers
(`Receiver.read` and `Receiver.change`).

**The rows are made before the lock is taken.** That is most of the work. Another write,
such as a note on an observation or the entry that an export leaves in the audit trail,
waits only while finished rows are stored. An upload is still one transaction: it is
there whole or not at all. What has to be in order with uploads waits for all of one, as
before: another upload, a deletion, retention, a change to a lookup list, and making the
index anew.

**Rows that wait are kept compressed**, a thousand or a megabyte of them at a time. Most
of what is in one row is in the others too, such as the names of the columns.

**Threads take turns of half a millisecond**, not Python's five. A question gives way to
the thread that stores an upload many times before it is answered, and waits a turn each
time.

**Whoever changes something sees to it that the old version goes.** What is deleted or
replaced stays in the file until the write-ahead log is put into it. SQLite does that
when the last connection closes, but not if that one only reads, which now is the usual
case. So each change ends with it (`WardriveDatabase._empty_log`), without waiting. If
somebody is reading what was there before, the service tries again until it is done, and
once more when it stops (`Receiver._erase`). A deletion waits up to five seconds for that
before it answers, and holds up nobody meanwhile. After that the log says that it takes
longer.

**A file has limits on its shape** (`parser.ParserLimits`):

| | At most |
| --- | --- |
| Records | 100,000 |
| Columns, or fields of any object in a JSON document | 256 |
| Cells of a table, or values of a JSON document, where a list counts as two and an object as four | 2,000,000 |
| The names of a table's columns, counted once for each row | 64 Mi characters |
| One CSV record or stream line | 65,536 characters |
| JSON nesting | 64 levels |

They are checked while the file is read, and for JSON before any of it is built. The
largest known export has 14 columns, so 100,000 rows of it are within the others, and
about as much as fits into the default size of an upload. The answer names the limit
(`400 too_many_columns`). What is not a record is cut instead: of the services in one
record the first 64 are named, and what an export says about itself is kept beside the
payload up to 64 KiB for each part.

**What was accepted once stays accepted.** The index can be made anew out of the
archive, and that uses the limits of the time before, which had fewer
(`ARCHIVE_LIMITS`). Its rows are then stored as they are made, so that it does not matter
how much memory all of them would take.

**One late answer is no outage.** The bridge asks the receiver for its counters once a
minute. When an answer is late and the one before was not, the bridge asks again after
the short pause and says nothing yet. The second time it is an outage. A receiver that is
not running is one at once.

### Consequences

- Good: with an upload of 30,000 records on the test machine, the longest wait for an
  answer went from 6 seconds to 0.14.
- Good: storing an ordinary CSV export of up to 10 MiB, the default limit, takes about 30
  MiB of memory, where it took 260, and an ordinary JSON export about 60. Of 21 shapes
  made to take as much as they can, the worst took 160, and two of those at once 165.
- Bad: a file with more than 100,000 records or 256 columns is refused, though earlier
  releases took it. It can be split.
- Bad: an answer during an upload does not know of that upload yet.
- Bad: what is deleted is overwritten a moment after the answer when somebody reads for
  more than five seconds.
- Neutral: SQLite can leave a copy of a single entry, such as an address or a network
  name, in the unused part of a page of the index file, until that page is used again.
  That was so before.
- Neutral: a backup must not be restored into the running service, because nothing keeps
  readers away while it is. Nothing in the service does that.

## Pros and cons of the other options

### Many short transactions

- Bad: a crash leaves half an upload, which then has to be found and undone.
- Bad: a question still waits for each of them.

### A process of its own

- Good: Python's threads then do not share one interpreter lock.
- Bad: a second copy of the code in memory, about 45 MiB, and a protocol between the two.
- It stays possible: the split between what reads and what writes is the same.

### A copy of the counters

- Bad: it answers one question of twenty, and the map and the lists still wait.

## More information

- Follows [ADR-0006](0006-unified-add-on-platform.md)
  and [ADR-0007](0007-separate-ingest-boundary.md).
- `receiver/README.md` has the limits and what the service does with them.
- SQLite: [Write-Ahead Logging](https://www.sqlite.org/wal.html).
