---
status: proposed
date: 2026-12-29
deciders: infamousrusty
---

# 0094. The index has one record for each device, and sorts everything into ten kinds

## Context and problem statement

Phones, boards, Biscuits, the radio and scripts can all send while they listen. That is
hundreds of thousands of observations a day, in more than ninety categories, since each
firmware and each detector has its own words. The operator asks about something else: which
trackers were here, since when, and how often.

The page of the devices put them together from all observations each time. In an index with
3.7 million observations that took 16 seconds, a search among them 29, and one device that is
always there 3. A device was also forgotten with its last upload, so to know for a year what
belongs here, somebody had to keep every observation for a year.

## Decision drivers

- It works on a small machine, with the disk and memory that Home Assistant leaves.
- What is deleted is gone, also from everything that was derived from it.
- Not more is kept about people's devices than somebody asked for.
- One database to back up, check and repair.

## Considered options

1. **A record for each device in the index, brought up to date in the transaction that stores
   or deletes its observations, with what each upload said of it in a row of its own.**
2. The same, in a database beside the index.
3. A summary that is made at intervals.
4. Another database that is made for such questions, such as DuckDB or TimescaleDB.

## Decision outcome

Option 1 (`receiver/wardrive_receiver/devices.py`, `categories.py`).

- `devices` has when, how often and how strongly a device was heard, its name and vendor, and
  what it is taken for. `heard` has the same for each upload that heard it. The record is all
  rows of its device put together, so an upload can be taken out again. A test stores and
  deletes at random and compares the result with a new index.
- A device is **remembered** for longer than its uploads if somebody says so
  (`receiver_remember_devices_days`, 0 by default). Then what an upload said is added to one
  row without an upload when its time is up. That has no position, and does not say who heard
  it. After so many days without the device it goes.
- Not remembered: a Bluetooth address that is not known to be fixed, a Wi-Fi address without a
  name that says of itself that it was made up, and a network whose name asks to be left
  alone. The first two would be endless, and none of them is heard again. At most 500,000
  devices are remembered, those heard last.
- An upload that an administrator deletes is forgotten at once, whatever that setting says.
- An index that is made anew takes over what is remembered from the old one, as far as that
  can be read.
- Each category belongs to one of **ten kinds**: trackers, cameras and surveillance, security
  tools, radio trouble, aircraft with drones and ships, mesh and amateur radio, smart home and
  sensors, Bluetooth devices, networks, unknown. That is looked up when somebody asks, so a
  later release can sort differently without touching the index.
- A device that was heard as several things is taken for what somebody named it, before what
  its radio alone says, also if the name is only a guess. The page says how sure it is: *a
  guess*, *likely*, or *says so itself, or a known signature*. What a phone app claims alone
  is a guess.

With option 2 a crash between the two would leave them apart. Option 3 is wrong between two
runs, and has what was deleted until the next one. Option 4 brings a second engine for one
page.

### Consequences

- Good: in that index the page takes 12 ms, a search 130 ms and one device under a second.
- Good: "new device" events know a device that is remembered.
- Bad: the records take about an eighth of the index where half of the Bluetooth addresses are
  made up. A database index that only the old page needed is gone, which gives back a third
  of that.
- Bad: the first start after the update makes the records of everything that is there. For
  3.7 million observations that took 80 seconds.
- Bad: the date filters of the page ask when a device was heard first and last. One that was
  away in between is listed too.
