---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0043. What people wrote lies beside the upload, and the index can be made from the archive alone

## Context and problem statement

The upload receiver keeps each upload as it arrived, in the archive, and takes it apart into
an SQLite index. The index is meant to be expendable: whatever happens to it, it is made anew
from the archive ([ADR-0041](0041-a-full-disk-a-damaged-index-and-a-backup.md)). Three
things stand in the way of that.

- Review states, notes and what was taken off the map are only in the index. An index that
  is gone takes them along, and one that is damaged as much of them as cannot be read.
- The code that brings the index of an earlier release up to date had grown with each
  release: conditions on version numbers in one long function, statements that each took
  effect by themselves, and work to be done later in the background, for versions that no
  release ever had. Nothing showed that an index which a release really wrote comes out like
  a new one, or what is left if the app is stopped on the way.
- The database indexes were those that seemed useful once. A page of the list of observations
  read all that matched and sorted them, to show the newest fifty.

And one thing outlives everything else: the audit trail. It names the filters of each export,
and the text that somebody searched for can be an address or the name of a network. The
uploads with that address are deleted after some weeks. The trail was kept for ever.

Where does what people wrote belong, how does the index change from release to release, and
what may the audit trail keep, for how long?

## Decision drivers

- Whoever is told that a note is kept finds it again, also with another index.
- A note about one device is never put on another one.
- A deleted upload takes everything along that was written about it.
- An index is that of the earlier release or that of the new one, never something between.
- Nothing about a person is kept longer than what it is kept for (UK GDPR, Article 5(1)(e)).

## Considered options

For what people wrote:

1. **A file in the folder of the upload**, and a copy in the index.
2. A second database, only for what people wrote.
3. Only the index, as before, taken over from the old one as far as that can be read.

For the index of an earlier release:

1. **One step for each version, all of them in one transaction**, tested with the data of
   the releases.
2. Make the index anew from the archive with each new version.
3. An off-the-shelf tool for migrations, such as Alembic.

For the searched text in the audit trail:

1. **A keyed digest of it.**
2. The names of the filters only.
3. The text itself, but for a shorter time.

## Decision outcome

Chosen: option 1 for each.

### What people wrote

`annotations.json` lies beside the file of the upload and holds all that is written on its
observations (`notes.py`). It is there only where somebody wrote something.

**The file is written first**, whole and through to the disk, and then the index says the same.
If one of the two fails, the request fails, and the file is put back. If the app is stopped in
between, the file has what nobody was told of yet.

**At each start the two are compared.** What only one of them has is given to the other, and
where they differ the file counts. The first start of this release writes the files of
everything that an earlier release has in its index: that is the same case. It also means that
taking a note back, if the app is stopped at that very moment, may not have happened.

**The index counts where it was written to alone.** That happens while the folder of an upload
is away, and when an earlier release is put in the place of this one for a while: one from
before 1.0.0-alpha.11 opens whatever index it finds, and none of them knows the files. So the
index keeps whether the files have all that it has (`annotations_filed`). If they do not, an
observation that the audit trail has an entry about is as the index says. It says yes only
after a start that could write every file, and that then looked over the whole index and found
it sound. Until then a rebuild counts what it could not read as in doubt.

**Nothing goes from a file because a list does not name it.** The database index of what is
written on is as expendable as the rest, and can be damaged where the table is not. So for
what is in the file already, the observation itself is asked.

**An observation has no name.** Its number in the index is another one in the next index. The
file says which one is meant in the terms of the upload: its place among the observations, the
line it is from, and its address. All three have to fit. If the place does not, because a
newer release leaves out a line that stood before it, the line and the address decide. An
address is compared as this release stores it, without the white space that it had up to
alpha.9. If an earlier release found no address in a line, the line alone decides, if one
observation is of it.

What fits nothing any more stays in the file, and the log and the answer of a rebuild count it.
That can be a note on a recording with other line ends than usual, whose lines were counted in
another way up to alpha.9, or on a record of a JSON file without an address: JSON has no lines,
and the place alone is not enough to say that it is the same device.

**The page says which observation it means**, by its upload and its place there, when somebody
writes on one. An index that is made anew gives every observation another number, and a page
that was opened before is refused instead of writing on a stranger.

**A file that cannot be read is moved aside**, not written over and not deleted, also not by the
next one. It goes with its upload. The index still has what it said, and a new file is written
from that. If there is no index either, the notes on that one upload have to be taken out of
the file by hand.

### The index of an earlier release

`schema.py` has the tables, the database indexes, and `_STEPS`: for each version what the one
before it needs. A step adds or drops something. A released step is never changed. It looks
first whether it was done, wholly or in part: the releases up to alpha.13 change an index a
statement at a time, and one that was cut off, or put in the place of a newer one, leaves
some of it.

**All of it is one transaction**, with the number of the version at its end. SQLite undoes one
that was cut off, so the next start finds the earlier index and begins again.

**A step does not read the observations again.** What a newer release reads better shows in new
uploads, and in a new index if somebody asks for one.

**The oldest version that is brought up to date is that of the first release (8).** An index
from before that, or a file with tables of somebody else, is treated like a damaged one: it is
not touched until an administrator has it made anew.

The database indexes are compared with the list at each start, by their definition. Which
networks the map leaves out is part of some of them, and can change without a new version.

This release makes version 10. It drops the table in which the work in the background was to
be recorded, and has these database indexes instead of single columns: technology, category or
upload together with the time. A page is then read in its order and not sorted. Measured on a
64-bit x86 machine with 100,000 observations, the page and its count together:

| Asked for | Before | Now |
| --- | --- | --- |
| Everything, newest first | 173 ms | 2 ms |
| Page 101 of it | 209 ms | 2 ms |
| One technology, 70,000 | 78 ms | 4 ms |
| One category, 70,000 | 132 ms | 4 ms |
| Both | 153 ms | 24 ms |
| One upload, 25,000 | 47 ms | 2 ms |
| A range of signal strengths, 22,000 | 62 ms | 20 ms |
| A review state that no observation has | 40 ms | 56 ms |
| A text, two observations | 139 ms | 155 ms |

The last two still read every observation. The index is as large as before.

### The audit trail

An export with a searched text has `query_hmac=<32 hexadecimal digits>` among its filters: an
HMAC-SHA256 under a key of this install (`audit_key.json`). The same text has the same digest,
so an administrator can still see that two exports asked for the same, and can compute it for a
text that they know. Entries of earlier releases are changed in the same way at the start. If
the key cannot be read, the filter says `unknown`.

**An entry is deleted after 12 months**, by the same run that deletes the uploads. That is as
long as the audit log of the commands is kept
([ADR-0039](0039-keep-what-grows-within-limits-and-say-when-the-app-hangs.md)). One with a time
that is still to come, from a clock that was wrong, goes with the first one after it.

### How it is tested

`receiver/tests/fixtures/released` has data folders that alpha.4, alpha.7 and alpha.9 wrote
themselves, one for each release whose index differs from the one before
(`scripts/released_data.py`). This release starts with each of them. The result is compared with
a new index, column by column and definition by definition, and an index made from the archive
alone has to say the same of every note. The program is killed at every statement of the way,
and the next start has to finish. A new version without the data of the release before it fails a
test. For each database index the tests ask the question that it is there for, and look at how
SQLite answers it.

### Consequences

- Good: the archive alone is enough. What an index is needed for that nothing else has is the
  audit trail.
- Good: a new index takes over what people wrote also where the old one cannot be read at all.
- Good: what people wrote is in a backup twice, and a restore works with either.
- Bad: each note writes the whole file again. A file with 1,000 notes has some 150 KB.
- Bad: a note is written twice, and the two have to be compared at each start. That reads the
  folder of every upload once.
- Bad: when a note is changed, its earlier text is not overwritten on the disk, but deleted
  with the earlier file, like the files of the archive.
- Bad: an older release that is put in the place of this one does not know the files. From
  alpha.11 on it leaves the index alone as well, because its version is higher. One from before
  that writes into it, and the next start of this release takes that over, notes and all. The
  way back that is meant is still a backup from before the update.
- Neutral: the digest does not hide a text from somebody who has the key and can guess it.
  Whoever can read the key can read the uploads too.

## Pros and cons of the other options

### A second database for what people wrote

- Good: one write for each note, however many there are.
- Bad: it can be damaged like the first one, and has to be copied, checked and brought up to
  date like it.
- Bad: a deletion of an upload has to be done in one more place, and can be cut off in between.

### Only the index

- Good: nothing to write twice.
- Bad: what cannot be read is lost. `salvage.py` still does this for the audit trail.

### A new index with each version

- Good: no steps at all, and everything is read as the newest release reads it.
- Bad: the first start takes minutes to hours on a small machine, needs the room of the index a
  second time, and refuses uploads meanwhile.
- Bad: the audit trail has to be taken over all the same.

### A tool for migrations

- Good: well known, with a way back.
- Bad: one more dependency, with SQLAlchemy, in the part of the app that reads files from the
  network, for two steps of a few lines. A way back is not wanted: a backup is that.

### Only the names of the filters

- Good: nothing about the text at all.
- Bad: the trail cannot answer whether somebody exported everything about one device, which is
  the question that it is there for.

### The text for a shorter time

- Bad: it has to go before the first upload that it can be about, which can be after one day.
  Then it is of no use as a trail.

## More information

- Follows [ADR-0041](0041-a-full-disk-a-damaged-index-and-a-backup.md), which planned this, and
  [ADR-0040](0040-reading-the-index-takes-no-lock.md).
- SQLite: [atomic commit](https://www.sqlite.org/atomiccommit.html),
  [the query planner and `ORDER BY`](https://www.sqlite.org/queryplanner.html#_sorting).
- `receiver/README.md` has where the files lie, and `docs/legal-compliance.md` how long each
  thing is kept.
