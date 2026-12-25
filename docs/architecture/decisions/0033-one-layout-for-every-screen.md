---
status: accepted
date: 2026-12-25
deciders: infamousrusty
---

# 0033. One interface that fits every screen, asked by each part of the page

## Context and problem statement

The interface was drawn for a laptop. On a phone, most tables had to be
scrolled sideways by more than the width of the screen, 299 of the 310 things
to press were under 44 pixels, and choosing any of the 63 fields made an iPhone
zoom into the page. Text had fixed sizes, so a reader who had set a larger one
got nothing, and a wide window was left half empty. The map had about one pixel
for each of the screen's, but its lines and tiles were not placed on them, so
they were blurred at fractional densities. It was not redrawn when the window
moved to another screen, and did not know of a page zoom.

The owner asked (2026-12-25) for a modern interface on any screen: sharp on
high-density ones, scaling by itself, with richer colours where a screen has
them.

Home Assistant shows this page in a frame, beside its own sidebar or in its
phone app. The window's width therefore says little about the room there is.

## Decision drivers

- Everything is usable with a finger, at 200% text and at the 200 pixels that
  are left on a phone when the app's page zoom is at its highest.
- WCAG 2.2 AA, whatever the screen.
- No library, no build step and nothing fetched from outside, as everywhere in
  this interface.
- What a browser does not know must cost it a refinement, never the page.

## Considered options

1. **One set of pages whose parts ask how much room they have.**
2. **A component library** with a responsive grid.
3. **A page of its own for phones.**

## Decision outcome

Chosen option: 1.

**Room.** The shell (header, navigation) asks the window, and so does the one
question of whether the filters of a list start folded away. What is on a page
asks the page, or the box it is in, with container queries. A table asks its own
box whether its columns fit; where they do not, each row becomes a block of
named values. `table()` in `ui.js` writes the names, says which column heads the
block, and keeps the roles that a screen reader needs. A browser without
container queries (before Chrome 105, Safari 16 and Firefox 110) shows the table
and scrolls it, except for the live results, which change every second and are
stacked there by the window's width.

**Size.** Text, spacing and targets are in `rem`, so all of it follows the
reader's own text size: that of the browser, of Android (`text-scale`) and of
iOS (its body font, on touch screens). On windows over 1600 pixels all of it
grows a little, to 112.5% at 2560. A finger gets targets of at least 44 pixels
and slightly larger text; that depends on the pointer, not on the width. A field
has at least 16 pixels of text on a touch screen, below which an iPhone zooms.

**Colour.** On a screen that shows more colours than sRGB the accents are given
in Display P3. The contrast stays above the same minimum (4.5:1 for text, 3:1
for marks), which a test works out for both sets. There is no high dynamic
range: a browser offers it for pictures and
video, and lists and forms that are brighter than the reader's white are harder
to read, not easier.

**The map's pixels.** The canvas has exactly as many pixels as it covers on the
screen. The browser says how many (`device-pixel-content-box`); Safari does not,
and there it is worked out from the density. Lines and tiles are placed between
two of those pixels. A pinch and the page zoom of Home Assistant's phone apps
are not part of the density a page is told, so they are read from the outermost
page, which has the same address. Where the size is worked out it stops at 16.8
million pixels: with more than that an iPhone before iOS 18 draws nothing. A
tile template may contain `{r}`, which becomes `@2x` on a high-density screen.
What is written on the map follows the reader's text size too; from 120% on,
counts by area are drawn as fewer, larger ones, so that they do not hide each
other.

### Why not the others

- **A component library** is third-party code and a build step, and solves the
  window's width, which is not the question here.
- **A page for phones** is every page twice, and one of them out of date.

### Consequences

- Good: measured over 16 pages, in windows from 206 to 2560 pixels wide and at
  100% and 200% text, nothing is wider than its page, no table scrolls sideways,
  and no button, field or link that stands alone is under 44 pixels high on a
  touch screen.
- Good: one stylesheet, with the main sizes and colours named once.
- Trade-off: a tall list on a phone is longer than the table was.
- Trade-off: a map drawn at the full density of a phone has nine times the
  pixels of a plain one, as before. It is drawn only when something changed.
- Trade-off: a map that is moved to a screen with more colours shows them once
  it is opened again. The canvas for them is slower to draw, so an ordinary
  screen does not get it.
- Trade-off: the safe areas round a notch are left to Home Assistant, which pads
  its panels. An iPhone reports the same insets inside the frame, so padding for
  them here would come on top.
- Residual risk: this was tested in Chromium. The behaviour of Safari and of the
  phone apps is taken from their documentation and source code.

## More information

- [ADR-0008](0008-web-component-admin-ui.md) is the interface this belongs to,
  [ADR-0029](0029-show-everything-recorded-on-the-map.md) the map.
- Tests: `bridge/tests/test_interface_style.py`, `test_webui_table.py`,
  `test_map_page.py`, `test_map_tiles.py`.
