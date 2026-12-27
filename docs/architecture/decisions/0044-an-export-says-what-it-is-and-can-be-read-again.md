---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0044. An export says what it is and can be read again, and each column has a rule for sharing

## Context and problem statement

Observations leave the app as CSV, JSON or KML. A file goes to somebody else, or stays
for years, and by then has to speak for itself. It did not:

- No file said which program had written it, in which version of its form, or whether
  addresses and positions were hidden or real.
- Nineteen columns of the index were in neither the CSV nor the JSON file, without a word
  about it.
- A CSV file that was uploaded again was read by guessing from the names of its columns,
  like one of any other program. A name that a spreadsheet would run as a formula came back
  with the apostrophe that the export had put before it.
- In KML the elements were not in the order that its schema gives.
- A new column of the index would have been in the share-safe file as it is, unless somebody
  remembered to add it to a list of what is hidden.

The programs that people use for such data read two more formats, GeoJSON and the CSV of
WiGLE.

What does a file say of itself, what is in it under each profile, and what is it when it
comes back?

## Decision drivers

- What is exported and uploaded again is the same, also where a name is made to do harm.
- The file that is meant to be handed on hides by rule. What has no rule is not in it.
- No program that opens a CSV file should have to know anything first.
- Nothing is sent anywhere. Who publishes other people's devices does so by hand.

## Considered options

For what a file says of itself:

1. **The version and the profile in the file**: for JSON around the list, for CSV in two last
   columns of every row.
2. A line above the names of the columns, as WiGLE has it.
3. A second file beside it, such as the metadata of CSV on the Web, or both in an archive.

For what may be handed on:

1. **One table of all columns, each with its rule.**
2. A list of the columns to hide, as before.

For the times in a share-safe file:

1. **Rounded down to the hour.**
2. As they are.
3. The day only.

For names in WiGLE's format that a spreadsheet would run:

1. **Such rows are left out, and counted.**
2. An apostrophe before the name, as in the other table.
3. The names as they are.

## Decision outcome

Chosen: option 1 for each.

### One form, in one table

`exchange.py` has every column of a file once, with how it is read and what becomes of it in
a share-safe file. The writers, the reader and the profile all go by it, and a test compares
it with the columns of the index: each is in the table, or on a short list of what stays
behind and why. Now all are in the files but the record as the source had it, which is in
the original file, and the number of a set of lookup lists, which says nothing elsewhere.

The form has a version, 2 now. Files from before had none. It rises when a column gets
another meaning, is added or goes, or when a rule of a profile changes. JSON, GeoJSON and KML
say format, version and profile once. A CSV file has them in the last two columns of every
row, because every program takes a column, and a line above the header breaks many.

### Read again

The receiver knows its own CSV and JSON files by what they say of themselves, and takes each
column as what it is: nothing is guessed, and what the record was classified as stands, since
the other install may have had a rule for it. The apostrophe is taken off again, and one that
a name had itself stays. Names of makers and services are looked up in the lists of this
install. What a share-safe file hides is stored as nothing, and not as a network that is
called `REDACTED`; the maker that it names stands, since there is no address to look up.

A file is refused rather than read half. One of another version is, with
`unsupported_export_version`. So is one that another program changed, with
`export_was_changed`: a spreadsheet that saves a table can write its times and numbers in the
way of its country, and all of them would be nothing here, or something else.

Such a file comes from outside like any other, also when it says that it is ours. The lists
that stand in it as text are read up to a length and a depth.

An upload is what was heard. So notes, review states, map settings and the numbers of rows
in a file are not taken over: they are about another index.

### The two profiles

*Evidence* is what is in the index. *Share-safe* hides addresses, names, the numbers of
mobile cells, and what a device or network says of itself byte for byte, because a serial
number, an address or a name can be anywhere in it. Of the services it has those that the
lookup lists have a name for, and of what an observation was taken for what the rules say
that come with the receiver. A rule that somebody wrote can be about one device and have its
owner's name.

Times keep the hour, because an exact time says more about a place than the rounded position
does. An hour still shows when an area was visited, and orders a day. The numbers that the
index gives stay behind for the same reason, and the rows are in the order of what they say,
not of when they were heard. So do the marks that people set: who leaves one network off the
map says that it matters to them.

None of this makes a file anonymous. The page and every KML file say that it is still
personal data.

### WiGLE and GeoJSON

GeoJSON (RFC 7946) has every column of the observations with a position, under both profiles.
WiGLE's CSV 1.6 is made of addresses and exact positions, so it has no share-safe form: it is
an evidence export with everything that belongs to one, the confirmation and the entry in
the audit trail. The format is one for a public map. So it holds only what the app's own map
shows: no networks whose name asks not to be mapped, and nothing that is marked "Leave off
the map".

It has no mark for a name that a spreadsheet would run: WiGLE would take an apostrophe for a
part of the name. Such rows are left out, and so are those without an address, a time or a
position. The page says how many of the matching observations are in the file. Nothing in the
app sends a file to WiGLE.

A spreadsheet runs what it finds at the beginning of a cell, and where cells begin depends on
how it splits a line. In many countries that is at a semicolon. So the rule holds behind a
semicolon, a tab and a line break inside a name as well as at its beginning, and also where
spaces come first, which a spreadsheet can be told to remove.

## Consequences

- Good: what leaves the app can come back without loss of what was heard, also from an
  install that is gone.
- Good: a column that is added later is hidden until somebody writes its rule, and a test
  asks for it.
- Bad: the JSON export is an object with the list in `observations`, not a list any more.
  Scripts that read it need a change. It was the time to do it: there was no version to raise.
- Bad: a share-safe file has fewer columns with something in them, and no longer the order in
  which things were heard.
- Bad: rows are longer. An export ends when the text of its rows reaches 32 Mi characters or
  the file 60 MiB, and says how many of the matching rows are in it. Ten thousand ordinary
  observations are about 5 MB as CSV and 9 MB as JSON or GeoJSON.
- Bad: a table that was saved by a spreadsheet may be refused. The export that it was made of
  is not.
- Neutral: files from releases up to 1.0.0-alpha.13 are read as before, like those of any
  other program.

## Confirmation

`receiver/tests/test_exports.py` writes records with every kind of value, reads the files
again and compares each column; `test_service_export_and_lookups.py` takes a file from one
receiver to another. The file for WiGLE is compared with a fixture that has the lines and
columns of WiGLE's own writer; an upload to WiGLE was not tried. A KML file of each profile,
with 10,000 observations, was valid against the schema of OGC KML 2.2 (by hand: the schema is
not in this repository). A test keeps the order of the elements.

## More information

- [What the receiver writes and reads](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#exports)
- [The page](../../unified-ui.md#export-lookup-lists-and-settings)
- [OGC KML 2.2](https://www.ogc.org/standard/kml/), [RFC 7946](https://www.rfc-editor.org/rfc/rfc7946),
  [RFC 4180](https://www.rfc-editor.org/rfc/rfc4180),
  [CSV injection (OWASP)](https://owasp.org/www-community/attacks/CSV_Injection)
