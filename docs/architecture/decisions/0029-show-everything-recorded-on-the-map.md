---
status: accepted
date: 2026-12-25
deciders: infamousrusty
---

# 0029. Show everything recorded on the map, one area at a time

## Context and problem statement

The map drew the newest 5,000 observations that matched the filters. A single
drive through a town is more than that, so the map of a real collection was a
map of the last hour, and the counts on it were counts of what had been loaded.
A session's track was drawn from the same points, straight across pauses and
position errors. The owner asked (2026-12-24) for the maps of the older
wardrive interface in this app, usable with a real collection.

Positions are the most sensitive thing the receiver holds: a map of them shows
where the operator lives and travels, and where other people's networks are.

## Decision drivers

- Nothing is left out without saying so, however much there is.
- A page must stay quick on a phone, and a question about the map must not hold
  up an upload: the index has one lock.
- No third-party library and nothing fetched from outside, as everywhere in
  this interface.
- The published conventions by which a network's owner asks to be left off maps
  are followed.

## Considered options

1. **Ask for the area in view, and count on the server where there is much.**
2. **Raise the limit** and send all points to the browser.
3. **Build vector tiles** in the receiver, for a map library.
4. **Keep summary tables** of counts for each zoom, updated with each upload.

## Decision outcome

Chosen option: 1.

**Three questions** (`GET map/summary`, `map/view`, `map/tracks`). The summary
says how many observations the filters leave on the map and the rectangle they
lie in. A view names its rectangle and zoom and is answered with the single
observations if at most 2,000 are in it, and otherwise with counts for a grid of
about 40 screen pixels. Counts cover everything in view; a grid that would need
more than 4,000 cells is made coarser, never cut. At the closest zoom there is
nothing left to zoom into, so there the newest 2,000 are given and the page says
how many there are. The grid is fixed to the world, so moving the map does not
change the counts, and a count is drawn where its observations are on average.

**Drives.** One upload is one line: the newest ten with something in view, each
drawn whole, with its length. The receiver builds the line from every position
of the upload, not from the points on the screen. It breaks where nothing was
recorded for 30 minutes, where two positions are more than 5 km apart, or where
the speed between them could not have been driven; a single stray position is
dropped. A position counts once it is 25 m from the last one that did, because
a receiver standing still seems to wander, which would add length nobody drove.
An upload that stays within about 100 m is a place, not a drive, and gets no
line. At most 2,000 vertices are sent, the ones that matter least going first
(Visvalingam's method). The length is measured before that. This is the most
work of the three questions, so the receiver answers one at a time and skips
those whose asker has gone.

**Two partial indexes** hold only what a map may show, with the columns its
usual filters need, so that these questions never read the wide records. A
third, usually tiny, holds the records whose name asks not to be mapped. The
index of devices by technology and address is turned round, so that it also
answers for an address alone. The queries name the index. SQLite has no statistics here, and left to itself it
takes the index of whichever filter is an equality and then reads every match
in the collection.

**Names that ask not to be mapped.** A network whose name ends in `_nomap`, the
convention of Google and Mozilla, or contains `_optout`, Microsoft's, is on no
layer of the map, in no share-safe export and in no first-seen event. That holds
for every record of its address, whatever technology it was labelled with, and
not only for those that carry the name: the same network is also recorded with
its name hidden, or from before its owner changed it, and one such record would
put it back on the map. There is no switch. Such a
network stays in the lists and in an evidence export: they are the operator's
record of what was received, which is a different thing from publishing a map.
The rule is applied when a question is asked and not stored, so it holds for
what was recorded before it. Deleting the only upload that holds the name also
deletes what was known of the request.

**In the browser.** The page asks once the map has been still for a fifth of a
second, for the view and a margin, one request at a time. It asks for nothing
while what it holds still covers the view. Where the map was left is kept in the
page's memory only. An address is kept in the browser's history, and this one
would say where the operator has been.

### Why not the others

- **More points** move the limit, not the problem: 100,000 rows are 20 MB of
  JSON for a phone, and the next collection is larger.
- **Vector tiles** need an encoder here and a renderer there, both third-party
  or large, to draw dots.
- **Summary tables** would answer faster, but only for the filters they were
  built for, and every upload, review, deletion and retention run would have to
  keep them right.

### Consequences

- Good: a collection of any size is on the map whole, and says so.
- Good: measured on a million made-up records on a development machine, a street
  takes 10 ms, a town 45 ms and everything at once about 1 s; the summary 0.25 s and
  the drives in view 0.3 s, or 0.6 s if no upload matches.
- Trade-off: the indexes add about 12% to the database (160 MB to 1.3 GB in that
  measurement). They are built once, at the first start after the update, in
  about five seconds.
- Trade-off: a search in the free text reads the records themselves: 0.8 s for
  that collection as a whole, 60 ms for a town.
- Trade-off: the tracks and counts are worked out again for every view. Nothing
  is cached, so nothing can be out of date.
- Residual risk: the lines and counts of the map are as revealing as the
  observations. They are for administrators only, like every data view, are
  never stored by the browser, and are in no export.
- Residual risk: the area in view is part of the address of the requests, as
  searches and device addresses are on the other pages. The app writes no log of
  requests. A reverse proxy in front of Home Assistant that does so records
  which areas were looked at.

## More information

- [ADR-0008](0008-web-component-admin-ui.md) is the interface this belongs to.
- Tests: `receiver/tests/test_map_layers.py`,
  `test_service_map_and_searches.py`, `test_data_ui_contract.py`;
  `bridge/tests/test_receiver_data.py`, `test_map_page.py`,
  `test_map_tiles.py`.
