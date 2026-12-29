---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0041. The upload receiver keeps running with a full disk or a damaged index, and holds still for a backup

## Context and problem statement

The upload receiver has every upload twice on the disk: as it arrived, in the archive, and
taken apart, in an SQLite index that is about twelve times as large. The archive is the
source. The index can be made from it again, except for what people did: review states,
notes, what they took off the map, and the audit trail.

Three things happen to such a file sooner or later:

- The disk fills up. It is shared with Home Assistant, its database and its backups.
- The index is damaged, by a card that wears out or a power cut that the disk did not
  survive as it promised.
- A backup is made. The Supervisor copies the files of a running app one after the other,
  and an index that is written to meanwhile is copied half before and half after a change.

What should the receiver do then, who decides, and what is lost?

## Decision drivers

- A node that is told "stored" can delete its file, so nothing is lost after that answer.
- What retention has to delete is deleted, whatever else does not work.
- The receiver never takes the last room from the system that it runs on.
- An administrator sees what is wrong and what to do about it, in the app and in Home
  Assistant, and does not need a terminal.
- Nothing that somebody may still want is thrown away without a question.

## Considered options

For a damaged index:

1. **Start without it, say so, and make it anew when an administrator asks.**
2. Make it anew at once.
3. Do not start.

For a backup:

1. **Hold every change while the files are copied**, with the Supervisor's `backup_pre` and
   `backup_post`.
2. Have the Supervisor stop the app for the backup (`backup: cold`).
3. Leave the index out of the backup, and make it anew after a restore.
4. Copy the index first, and put the copy into the backup.

## Decision outcome

Chosen: option 1 for both.

**A receiver without an index is a state, not a crash.** It starts, serves its
administration socket and refuses uploads with a code that says why (`errors.Refusal`).
The upload nodes are shown. The app's Overview has a finding for it (`STO-04` for the disk,
`STO-06` for the index), with what to do. In Home Assistant the receiver's entities are
unavailable while there is no index to count in. A change that has several steps, such as a new
node and the line about it in the audit trail, is finished before the index is given up.

**Damage is looked for, and met.** After the start, the receiver reads the whole index once
in the background (`quick_check`), in a thread of its own. An upload does not wait for that, and
a deletion of many rows ends it, to begin again afterwards: as long as somebody reads, the
write-ahead log cannot be emptied. When SQLite reports
damage at any time later, all of it is looked over again, and more thoroughly
(`integrity_check`). If something is wrong, the index is not used any more. Nothing is
repaired in place.

**An administrator has it made anew**, on the app's Dashboard page or on the command line
(`rebuild`). The new index is written beside the old one, in steps of
two seconds. It takes over from the old one what can still be read there of what people did
(`salvage.py`). Two things are not relied on there. The number of a row can be what is damaged, so
the rows are read in the order of the file, and an observation is known again by its upload, its
line and its address. And SQLite does not always notice that something is missing, so what was read
is counted and compared with what the uploads and the counters say should be there. The answer
says how much that was. An upload whose file cannot be read is passed over and stays in the
archive. Only when the new index has been looked over and is on the disk does it get
the name of the old one, in one rename. The old one goes into the quarantine and is deleted
after its period. A power cut at any point leaves one of the two in place, and the next
start finishes the rest.

**Retention does not need the index.** Each upload in the archive says itself when it was
received. Without an index, retention goes by that.

**Two gigabytes of the disk are left alone.** The Supervisor makes no backup and installs no
update with less than that. An upload is refused with `507 not_enough_disk_space` before its
body is read, if it would not leave them (`[storage] min_free_mib`), and a new index is given up.
If there is not even room to open the index, the receiver first deletes what is due, and then
tries again every minute. SQLite needs two small files beside an index, also to read. They stay
as long as the receiver runs, so a disk that fills up later does not get that far.

**The limit on what the receiver holds counts the index too** (`[storage] max_archive_mib`).
It counted the archive only, which is a small part. It is 8 GiB now, for both together. Pages
that a deletion left empty in the index are used again, so they are not counted.

**A deletion is done in small steps.** Each writes no more than the write-ahead log has room
for on a nearly full disk, and gives the lock back in between. If the disk has no room for a
step, the step gets smaller, down to one observation.

**During a backup nothing is written** (`service/hold.py`). `backup_pre` runs
`wardrive-receiver backup-begin` in the app's container (`addon/backup.sh`). It lets the upload that is being
stored finish, empties the write-ahead log and holds every change until `backup_post` runs
`backup-end`. Uploads get `503 backup_running` and are sent again by the node. Reading goes
on. A change of several steps is in the backup as a whole or not at all. Two rules keep the hold from doing harm:

- The command always succeeds. The Supervisor gives up the whole backup of the app if it does
  not, and a backup with an index that has to be made anew is better than none.
- The hold ends by itself after half an hour, in case nobody ends it.

**A restore needs nothing new.** The Supervisor replaces the app's data and starts it. The
receiver then makes the index agree with the archive, as at every start.

### Consequences

- Good: the archive, the index and the list of nodes in a backup belong together, and each is
  whole. A test copies the files while uploads never stop coming, and opens every copy. A
  hundred of them in a row were whole.
- Good: a damaged index costs what is written in the damaged pages, and not the uploads.
- Good: a full disk stops uploads only. Retention, the app's page and the sensors go on. The
  exception is a start on a disk without a free byte and with nothing due: then there are no
  sensors until there is room for the two small files.
- Bad: uploads are refused while a backup copies the app's files, which takes about as long as
  reading them once.
- Bad: while the index is made anew it needs its room a second time, about twelve times that of
  the archive. If that is not there, the request is refused.
- Bad: a letter that changed in a note, and nothing else, is not noticed. SQLite keeps no
  checksums.
- Bad: the uploads of an install can now reach the limit earlier than before, because the
  index counts. It is an option of the receiver, but not yet one of the app.
- Neutral: what people wrote about uploads is still only in the index. Keeping it beside the
  upload in the archive would let an index be made anew without the old one. That is planned as a
  change of its own, because it changes the archive.
- Neutral: the numbers of observations are others in the new index. The audit trail names them by
  their new number, and says so where there is none (`"index": "replaced"`). Nothing outside the
  index keeps them.

## Pros and cons of the other options

### Make a damaged index anew at once

- Good: nobody has to do anything.
- Bad: a disk that is failing is written to for minutes or hours, at every start.
- Bad: notes that a better tool could still have read are given up without a question.

### Do not start

- Good: simple, and it was so before.
- Bad: retention stops as well, nothing in the app says why, and the only way out is a terminal.

### Stop the app for the backup

- Good: every file of the app is at rest, not only the receiver's.
- Bad: every backup, which most installs make each night, cuts the connection to a Biscuit and
  ends what it is doing.

### Leave the index out

- Good: a backup is about a tenth of the size.
- Bad: review states, notes and the audit trail are in no backup at all.
- Worth another look when they are kept in the archive.

### Copy the index first

- Bad: it needs the room of the index a second time for each backup, and the backup holds both
  unless the index itself is left out.
- Bad: the archive and the copy are then not of one moment.

## More information

- Follows [ADR-0007](0007-separate-ingest-boundary.md) and
  [ADR-0040](0040-reading-the-index-takes-no-lock.md).
- Since 1.0.0-alpha.11 what people wrote about uploads is in the archive too
  ([ADR-0043](0043-what-people-wrote-lies-beside-the-upload.md)).
- `receiver/README.md` has the refusals, the settings and what a rebuild answers.
- Home Assistant: [app configuration](https://developers.home-assistant.io/docs/apps/configuration)
  (`backup`, `backup_pre`, `backup_post`).
- SQLite: [How to corrupt an SQLite database file](https://www.sqlite.org/howtocorrupt.html),
  [Write-Ahead Logging](https://www.sqlite.org/wal.html).
