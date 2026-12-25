"""The map's own code in the browser: its maths, and when it asks for more.

The shipped modules run in Node. Their maths needs no browser, and the part
that decides when to ask the receiver gets a stand-in for the drawing. The
drawing gets a canvas that writes down what it is told, which shows where a
line goes and not how it looks. That, and the gestures, need a real browser and
are not tested here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")

import biscuit_bridge.webui_app as webui_app

_STATIC = Path(webui_app.__file__).parent / "static"
_NODE = shutil.which("node")


def _run(tmp_path: Path, script: str, zone: str = "UTC") -> None:
    if _NODE is None:
        # As in test_webui_confirm_button.py: GitHub's runners have Node, and
        # there this must never pass by being skipped.
        assert os.environ.get("GITHUB_ACTIONS") != "true", "Node is missing: not tested"
        pytest.skip("Node is not installed")
    for module in _STATIC.glob("*.js"):
        shutil.copyfile(module, tmp_path / module.name)
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    test = tmp_path / "test.js"
    test.write_text(
        'import assert from "node:assert/strict";\n'
        'import * as map from "./map.js";\n'
        'import { layer } from "./mapview.js";\n'
        'import { dayEdge, dayOf, daysAgo, pick } from "./data.js";\n'
        "const near = (a, b, by) => assert.ok(Math.abs(a - b) <= by, `${a} is not ${b}`);\n"
        + script,
        encoding="utf-8",
    )
    done = subprocess.run(
        [_NODE, str(test)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "TZ": zone},
    )
    assert done.returncode == 0, done.stderr


def test_the_area_in_view(tmp_path):
    _run(
        tmp_path,
        """
        const view = map.viewArea({ lat: 10, lon: -30 }, 10, 800, 600);
        near((view.south + view.north) / 2, 10, 0.01);
        near((view.west + view.east) / 2, -30, 1e-9);
        // 800 of the 262,144 pixels round the world at zoom 10.
        near(view.east - view.west, (360 * 800) / 262144, 1e-9);
        const wider = map.viewArea({ lat: 10, lon: -30 }, 10, 800, 600, 0.3);
        near(wider.east - wider.west, 1.6 * (view.east - view.west), 1e-9);
        assert.ok(map.contains(wider, view) && !map.contains(view, wider));

        // Across the 180th meridian the west is the greater number.
        const across = map.viewArea({ lat: 0, lon: 180 }, 10, 800, 600);
        assert.ok(across.west > 179 && across.east < -179);
        assert.ok(map.contains(map.viewArea({ lat: 0, lon: -179.9 }, 10, 800, 600, 1), across));
        assert.ok(!map.contains(view, across) && !map.contains(across, view));

        // A view wider than the world is the world, once.
        const world = map.viewArea({ lat: 0, lon: 100 }, 2, 1200, 1100);
        assert.deepEqual([world.west, world.east, world.south, world.north], [-180, 180, -90, 90]);
        assert.ok(map.contains(world, across) && map.contains(world, world));
        assert.ok(!map.contains(across, world));
        """,
    )


def test_the_area_as_it_is_asked_for_covers_the_area_in_view(tmp_path):
    _run(
        tmp_path,
        r"""
        for (let i = 0; i < 2000; i++) {
          const center = { lat: Math.sin(i) * 80, lon: ((i * 7.123456789) % 360) - 180 };
          const area = map.viewArea(center, 2 + (i % 18), 300 + i, 900 - (i % 500), 0.3);
          const sent = map.areaParams(area);
          for (const value of Object.values(sent)) assert.match(value, /^-?\d{1,3}\.\d{6}$/);
          const asked = Object.fromEntries(Object.entries(sent).map(([k, v]) => [k, Number(v)]));
          assert.ok(asked.south < asked.north && asked.west !== asked.east, JSON.stringify(sent));
          assert.ok(asked.south >= -90 && asked.north <= 90);
          assert.ok(asked.west >= -180 && asked.east <= 180);
          assert.ok(map.contains(asked, area), JSON.stringify([asked, area]));
        }
        """,
    )


def test_fitting_shows_all_of_it_as_close_as_it_can(tmp_path):
    _run(
        tmp_path,
        """
        for (const bounds of [
          { south: 9, west: -31, north: 11, east: -29 },
          { south: -1, west: 179.5, north: 1, east: -179.5 },
          { south: 9.9999, west: -30.0001, north: 10, east: -30 },
        ]) {
          const { center, zoom } = map.fitArea(bounds, 800, 600);
          const fits = (z) => map.contains(map.viewArea(center, z, 740, 540), bounds);
          assert.ok(fits(zoom), JSON.stringify([bounds, zoom, center]));
          assert.ok(zoom === 17 || !fits(zoom + 1));
        }
        // One place: close, but with something round it.
        const place = { south: 10, west: -30, north: 10, east: -30 };
        assert.equal(map.fitArea(place, 800, 600).zoom, 17);
        // The world: as far out as the map goes, one step further on a phone.
        const world = { south: -80, west: -180, north: 80, east: 180 };
        assert.equal(map.fitArea(world, 300, 300).zoom, map.MIN_ZOOM);
        assert.equal(map.fitArea(world, 900, 600).zoom, map.MIN_ZOOM + 1);
        for (const width of [256, 326, 512, 513, 884, 960]) {
          const world = 256 * 2 ** map.lowestZoom(width);
          assert.ok(world >= width);
          assert.ok(map.lowestZoom(width) === map.MIN_ZOOM || world < 4 * width);
        }
        // Two far places are both in view on a phone, whichever way is shorter.
        for (const bounds of [
          { south: 34, west: -118.2, north: 51.5, east: -0.1 },
          { south: -33.9, west: -0.1, north: 51.5, east: 151.2 },
          { south: -36.8, west: 174.8, north: 37.8, east: -122.4 },
        ]) {
          const { center, zoom } = map.fitArea(bounds, 326, 506);
          const seen = map.viewArea(center, zoom, 326, 506);
          assert.ok(map.contains(seen, bounds), JSON.stringify(bounds));
        }

        const drive = map.boundsOf([[[1, 179.9], [2, -179.9]], [[0.5, -179.8], [1, 179.95]]]);
        near(drive.west, 179.9, 1e-9);
        near(drive.east, -179.8, 1e-9);
        assert.deepEqual([drive.south, drive.north], [0.5, 2]);
        """,
    )


def test_what_is_held_is_asked_for_again_only_when_it_must_be(tmp_path):
    _run(
        tmp_path,
        """
        const at = (zoom, lon = -30, margin = 0) =>
          map.viewArea({ lat: 10, lon }, zoom, 800, 600, margin);
        const all = { area: at(12, -30, 0.3), zoom: 12, complete: true };
        const counts = { ...all, complete: false };
        assert.ok(!map.stillCovers(null, at(12), 12));
        assert.ok(map.stillCovers(all, at(12), 12) && map.stillCovers(counts, at(12), 12));
        // A little further on is inside the margin; much further is not.
        assert.ok(map.stillCovers(counts, at(12, -29.95), 12));
        assert.ok(!map.stillCovers(all, at(12, -29.8), 12));
        // Closer in, every observation is already here; counts belong to a zoom.
        assert.ok(map.stillCovers(all, at(14), 14) && !map.stillCovers(counts, at(14), 14));
        assert.ok(!map.stillCovers(all, at(11), 11));
        """,
    )


def test_a_wheel_notch_is_one_step_and_a_swipe_is_a_few(tmp_path):
    _run(
        tmp_path,
        """
        // A mouse: one event of 100 or 120 pixels, or of 3 lines, for a notch.
        for (const [delta, mode] of [[100, 0], [120, 0], [3, 1]]) {
          const wheel = new map.WheelSteps();
          assert.equal(wheel.take(-delta, mode, 1000), 1);
          assert.equal(wheel.take(-delta, mode, 1300), 1);
          assert.equal(wheel.take(delta, mode, 1600), -1);
        }
        // A trackpad: sixty small events in a second.
        const swipe = new map.WheelSteps();
        let steps = 0;
        for (let i = 0; i < 60; i++) steps += swipe.take(-14, 0, 1000 + i * 16);
        assert.ok(steps >= 3 && steps <= 7, String(steps));
        // A free-spinning wheel is held back too.
        const spin = new map.WheelSteps();
        steps = 0;
        for (let i = 0; i < 100; i++) steps += spin.take(-120, 0, 1000 + i * 10);
        assert.ok(steps <= 8, String(steps));
        // Fingers spread on a trackpad: small events with Ctrl held, 100 pixels
        // times the logarithm of how much further apart the fingers are.
        for (const [scale, levels] of [[1.2, 0], [1.7, 1], [2, 1], [3, 2], [0.5, -1]]) {
          const pinch = new map.WheelSteps();
          steps = 0;
          const each = (-100 * Math.log(scale)) / 40;
          for (let i = 0; i < 40; i++) steps += pinch.take(each, 0, 1000 + i * 16, true);
          assert.equal(steps, levels, `${scale} times apart`);
        }
        // Small movements a long time apart add up to nothing.
        const rest = new map.WheelSteps();
        for (let i = 0; i < 50; i++) assert.equal(rest.take(-20, 0, 1000 + i * 1000), 0);
        """,
    )


def test_counts_are_short_enough_for_a_marker(tmp_path):
    _run(
        tmp_path,
        """
        for (const [count, text] of [
          [0, "0"], [7, "7"], [999, "999"], [1000, "1k"], [1240, "1.2k"], [9949, "9.9k"],
          [9950, "10k"], [34400, "34k"], [999499, "999k"], [999500, "1M"], [5600000, "5.6M"],
          [12345678, "12M"],
        ]) assert.equal(map.shortCount(count), text);
        assert.equal(map.commonest({ BLE: 2, WIFI: 5, CELLULAR: 5 }), "WIFI");
        assert.equal(map.commonest({}), "");
        """,
    )


def test_drives_in_one_answer_never_share_a_colour(tmp_path):
    _run(
        tmp_path,
        """
        const ids = (from, count) => Array.from({ length: count }, (_, i) => "drive" + (from + i));
        assert.equal(new Set(map.DRIVE_COLOURS).size, map.DRIVE_COLOURS.length);
        let colours = new Map();
        for (const [from, count] of [[0, 10], [4, 10], [12, 3], [0, 7], [5, 10], [90, 0], [3, 2]]) {
          const next = map.assignColours(ids(from, count), colours);
          assert.equal(new Set(next.values()).size, count);
          // What was there before keeps its colour.
          for (const [id, colour] of next) {
            if (colours.has(id)) assert.equal(colour, colours.get(id));
          }
          colours = next;
        }
        // The first is the first, and more drives than colours all have one.
        assert.deepEqual([...map.assignColours(["a", "b"], new Map()).values()], [0, 1]);
        for (const colour of map.assignColours(ids(0, 25), new Map()).values()) {
          assert.ok(map.DRIVE_COLOURS[colour]);
        }
        """,
    )


def test_a_line_is_in_view_if_a_part_of_it_is(tmp_path):
    _run(
        tmp_path,
        """
        const crosses = (x1, y1, x2, y2) =>
          map.crosses({ x: x1, y: y1 }, { x: x2, y: y2 }, 100, 50);
        assert.ok(crosses(10, 10, 20, 20) && crosses(-10, 25, 10, 25));
        // Right across, with both ends outside, also cutting a corner.
        assert.ok(crosses(-50, 25, 150, 25) && crosses(50, -500, 50, 500));
        assert.ok(crosses(-10, 15, 15, -10));
        // Beside it, past a corner, in line with it but short of it.
        assert.ok(!crosses(-50, -1, 150, -1) && !crosses(-10, 5, 5, -10));
        assert.ok(!crosses(-50, 25, -1, 25));
        const box = (x, y, halfWidth, halfHeight) => ({ x, y, halfWidth, halfHeight });
        const number = box(50, 50, 10, 6);
        assert.ok(map.overlap(number, box(65, 58, 10, 10)) && map.overlap(number, number));
        assert.ok(map.overlap(box(50, 50, 1, 1), box(0, 0, 200, 200)));
        assert.ok(!map.overlap(number, box(70, 50, 10, 6)));
        assert.ok(!map.overlap(number, box(50, 66, 10, 10)));
        assert.ok(!crosses(101, -10, 101, 60) && !crosses(110, 20, 110, 20) && crosses(5, 5, 5, 5));
        """,
    )


@pytest.mark.parametrize(
    "zone", ["UTC", "Europe/London", "America/Los_Angeles", "Asia/Tokyo", "Pacific/Auckland"]
)
def test_a_day_in_the_filters_is_a_day_where_the_operator_is(tmp_path, zone):
    _run(
        tmp_path,
        """
        // Every hour of two winter days and two summer days, clock changes among them.
        for (const day of ["2026-03-29", "2026-07-01", "2026-11-01", "2026-12-25", "2027-01-01"]) {
          for (let hour = 0; hour < 48; hour++) {
            const now = new Date(new Date(day + "T00:00:00Z").getTime() + hour * 3600000);
            const today = daysAgo(0, now);
            const [from, to] = [dayEdge(today), dayEdge(today, true)];
            const moment = now.toISOString().slice(0, 19);
            // As the index compares: as text, with and without a zone.
            for (const stored of [moment, moment + "+00:00"]) {
              assert.ok(from <= stored && stored <= to, stored);
            }
            assert.equal(new Date(from + "Z").getHours(), 0);
            assert.equal(new Date(to.slice(0, 19) + "Z").getSeconds(), 59);
            // The form shows the day that was chosen, whichever edge it reads.
            assert.deepEqual([dayOf(from), dayOf(to)], [today, today]);
            const week = (now - new Date(dayEdge(daysAgo(6, now)) + "Z")) / 86400000;
            assert.ok(week >= 5.95 && week < 7.05, String(week));
          }
        }
        // An address made by hand may have a plain date; nonsense is no day.
        assert.deepEqual(["2026-12-25", "", null, "nonsense-date"].map(dayOf), [
          "2026-12-25", "", "", "",
        ]);
        assert.deepEqual([dayEdge(""), dayEdge("", true)], ["", ""]);
        // A search saved with plain dates means the days it shows.
        const old = new URLSearchParams("since=2026-12-23&until=2026-12-24&query=2026-12-23&page=");
        const read = Object.fromEntries(pick(old, ["since", "until", "query", "page"]));
        assert.deepEqual(read, {
          since: dayEdge("2026-12-23"), until: dayEdge("2026-12-24", true), query: "2026-12-23",
        });
        // The ends of the calendar, and a day that is on none: the receiver refuses that.
        const edges = (day) => [...pick(new URLSearchParams({ since: day, until: day }),
          ["since", "until"]).values()];
        for (const day of ["0001-01-01", "0099-12-31", "2024-02-29", "9999-12-31"]) {
          const [first, last] = edges(day);
          assert.match(first, /^\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d$/);
          assert.match(last, /^\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\d\\.9{6}$/);
          assert.ok(first < last);
          assert.deepEqual([dayOf(first), dayOf(last)], [day, day]);
        }
        for (const day of ["2026-02-30", "2025-02-29", "2026-13-01", "2026-00-10"]) {
          assert.deepEqual(edges(day), [day, day]);
        }
        // And one saved since then is left as it is.
        const names = ["since", "until", "query"];
        assert.deepEqual(Object.fromEntries(pick(new URLSearchParams(read), names)), read);
        """,
        zone,
    )


_FAKE_MAP = """
        // A map that can be moved, and a receiver that answers when it is told to.
        const fake = {
          canvas: { isConnected: true }, pinch: null, zoom: 10, center: { lat: 10, lon: -30 },
          area(margin = 0) { return map.viewArea(this.center, this.zoom, 800, 600, margin); },
        };
        const waiting = [];
        globalThis.fetch = (path) => new Promise((resolve) => waiting.push({ path, resolve }));
        const settled = () => new Promise((resolve) => setImmediate(resolve));
        async function answer(data, status = 200) {
          waiting.shift().resolve(new Response(JSON.stringify(data), { status }));
          for (let i = 0; i < 5; i++) await settled();
        }
        const taken = [];
        const parameters = (zoom) => ({ radio_type: "BLE", zoom: String(zoom) });
        const points = layer(fake, "api/data/map/view", parameters, (r) => taken.push(r));
        const cells = { cells: [], in_view: 0 };
        const items = { items: [], in_view: 0, truncated: false };
"""


def test_one_request_at_a_time_and_the_newest_view_last(tmp_path):
    _run(
        tmp_path,
        _FAKE_MAP
        + """
        points.update();
        assert.ok(waiting[0].path.startsWith("api/data/map/view?radio_type=BLE&zoom=10&south=9."));
        // Three moves while the first request is on its way are one request more.
        for (const lon of [-20, -10, 0]) { fake.center = { lat: 10, lon }; points.update(); }
        assert.equal(waiting.length, 1);
        await answer(cells);
        assert.equal(waiting.length, 1);
        assert.match(waiting[0].path, /&west=-0\\.\\d{6}&/);
        await answer(cells);
        assert.deepEqual([waiting.length, taken.length], [0, 2]);

        // Nothing new for the same view, or for one inside the margin.
        points.update();
        fake.center = { lat: 10, lon: 0.1 };
        points.update();
        assert.equal(waiting.length, 0);
        // Counts are asked for again at another zoom ...
        fake.zoom = 12;
        points.update();
        assert.equal(waiting.length, 1);
        await answer(items);
        // ... single observations are not, going closer.
        fake.zoom = 15;
        points.update();
        assert.equal(waiting.length, 0);
        fake.zoom = 11;
        points.update();
        assert.equal(waiting.length, 1);
        await answer(items);

        // The page is told when it asks, so it can take back "could not be loaded".
        const said = [];
        const told = layer(fake, "x", () => ({}), (r) => said.push(r.ok), () => said.push("ask"));
        told.refresh();
        assert.deepEqual(said, ["ask"]);
        await answer({ error: "receiver_unavailable" }, 503);
        told.update();
        told.update();
        await answer({ items: [], in_view: 0 });
        assert.deepEqual(said, ["ask", false, "ask", true]);

        // Drives: "the newest ten" may leave out older ones a closer view has.
        fake.zoom = 10;
        const drives = layer(fake, "api/data/map/tracks", () => ({}), () => {});
        for (const more of [true, false]) {
          drives.refresh();
          await answer({ items: [], more });
          assert.ok(drives.covers());
          fake.zoom += 2;
          assert.equal(drives.covers(), !more);
          drives.update();
          assert.equal(waiting.length, more ? 1 : 0);
          if (more) await answer({ items: [], more });
        }

        // While two fingers are down the view is not settled.
        fake.pinch = {};
        fake.zoom = 5;
        points.update();
        assert.equal(waiting.length, 0);
        """,
    )


def test_a_change_to_the_records_is_never_hidden_by_an_older_answer(tmp_path):
    _run(
        tmp_path,
        _FAKE_MAP
        + """
        assert.ok(!points.covers());
        points.update();
        // The operator saves a review while the first answer is on its way.
        points.refresh();
        assert.equal(waiting.length, 1);
        await answer(items);
        assert.equal(waiting.length, 1);
        await answer(items);
        points.update();
        assert.equal(waiting.length, 0);
        points.refresh();
        assert.equal(waiting.length, 1);

        // A failure is reported once and not repeated until the map moves.
        await answer({ error: "receiver_unavailable" }, 503);
        assert.equal(waiting.length, 0);
        assert.ok(!points.covers());
        assert.equal(taken.at(-1).code, "receiver_unavailable");
        points.update();
        assert.equal(waiting.length, 1);

        // An answer for a page that was left is dropped.
        const before = taken.length;
        fake.canvas.isConnected = false;
        await answer(items);
        assert.equal(taken.length, before);
        points.update();
        assert.equal(waiting.length, 0);
        """,
    )


def test_the_canvas_has_one_pixel_for_each_of_the_screens(tmp_path):
    _run(
        tmp_path,
        """
        const size = (...given) => Object.values(map.canvasPixels(...given));
        assert.deepEqual(size(345.75, 481.75, 1), [346, 482]);
        assert.deepEqual(size(345.75, 481.75, 2.625), [908, 1265]);
        // The browser knows better by a pixel: it decides how an edge is rounded.
        assert.deepEqual(size(345.75, 481.75, 2.625, { width: 907, height: 1265 }), [907, 1265]);
        // What it said before the page was zoomed, or moved to another screen.
        for (const old of [{ width: 346, height: 482 }, { width: 908, height: 482 }]) {
          assert.deepEqual(size(345.75, 481.75, 2.625, old), [908, 1265]);
        }
        // Never more than an iPhone can draw, whatever the zoom; still in proportion.
        for (const [width, height, ratio] of [[400, 700, 15], [3840, 2000, 4], [5000, 5000, 1]]) {
          const [across, down] = size(width, height, ratio);
          assert.ok(across * down <= 4096 * 4096, `${across} x ${down}`);
          assert.ok(across * down > 0.99 * 4096 * 4096);
          near(across / down, width / height, 0.002);
        }
        assert.deepEqual(size(0.2, 300, 1), [1, 300]);
        """,
    )


def test_a_line_lies_on_whole_pixels(tmp_path):
    _run(
        tmp_path,
        """
        for (const scale of [1, 1.25, 1.5, 2, 2.625, 3.5]) {
          for (let i = 0; i < 200; i++) {
            const value = i * 1.37 - 20;
            for (const pixels of [0, 1, 2, 3]) {
              const edge = map.crisp(value, scale, pixels) * scale - pixels / 2;
              near(edge, Math.round(edge), 1e-6);
              near(map.crisp(value, scale, pixels), value, 0.5 / scale + 1e-9);
            }
          }
        }
        """,
    )


def test_a_colour_for_a_screen_that_shows_more_of_them(tmp_path):
    _run(
        tmp_path,
        """
        assert.equal(map.richer("#ff8000"), "color(display-p3 1.000 0.502 0.000)");
        """,
    )


# A browser with a canvas of 345.75 by 481.75 on a phone's screen of 2.625 pixels
# to one of the page's, which writes down what is drawn.
_FAKE_BROWSER = """
        const screen_ = { ratio: 2.625, pinched: 1, wide: false, text: 12 };
        const box = { width: 345.75, height: 481.75, left: 0, top: 0 };
        const calls = [], images = [], heard = [], watching = new Set();
        const listener = (where) => ({
          addEventListener: (name, act) => heard.push([where, name, act]),
          removeEventListener: (name, act) => {
            const same = (one) => one[0] === where && one[1] === name && one[2] === act;
            if (heard.some(same)) heard.splice(heard.findIndex(same), 1);
          },
        });
        globalThis.window = {
          get devicePixelRatio() { return screen_.ratio; },
          matchMedia: (query) => ({
            matches: query.includes("p3") && screen_.wide, ...listener("media"),
          }),
          top: { visualViewport: {
            get scale() { return screen_.pinched; }, ...listener("outside"),
          } },
          ...listener("window"),
        };
        globalThis.CSS = { supports: () => screen_.knowsWide !== false };
        globalThis.ResizeObserver = class {
          constructor(act) { this.act = act; }
          observe() { watching.add(this); }
          disconnect() { watching.delete(this); }
        };
        globalThis.requestAnimationFrame = () => 1;
        globalThis.getComputedStyle = () => ({
          fontSize: screen_.text + "px", fontFamily: "x", color: "#000", backgroundColor: "#fff",
        });
        globalThis.Image = class {
          addEventListener(name, act) { if (name === "load") this.load = act; }
          set src(url) { this.url = url; images.push(this); }
        };
        const wide = (text) => (text.length * screen_.text) / 2;
        const context = (space) => new Proxy({}, {
          get(set, name) {
            if (name in set) return set[name];
            if (name === "getContextAttributes") return () => ({ colorSpace: space });
            if (name === "measureText") return (text) => ({ width: wide(text) });
            if (name === "createRadialGradient") return () => ({ addColorStop() {} });
            return (...given) => calls.push([name, ...given]);
          },
          set(set, name, value) { set[name] = value; return true; },
        });
        const canvas = {
          isConnected: true, parentElement: { children: [] }, width: 0, height: 0,
          getContext: (kind, wish) => context((wish && wish.colorSpace) || "srgb"),
          addEventListener() {}, getBoundingClientRect: () => box,
        };
        function open(options = {}, zoom = 12) {
          const opened = new map.MapCanvas(canvas, options);
          opened.center = { lat: 10.013, lon: -30.017 };
          opened.zoom = zoom;
          return opened;
        }
        function drawn(opened) {
          calls.length = 0;
          opened.draw();
          return (name) => calls.filter((call) => call[0] === name).map((call) => call.slice(1));
        }
        const whole = (value) => near(value, Math.round(value), 1e-6);
"""


def test_the_map_is_drawn_from_pixel_to_pixel_of_the_screen(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        const plain = open();
        let all = drawn(plain);
        assert.deepEqual([canvas.width, canvas.height], [908, 1265]);
        const [[across, , , down]] = all("setTransform");
        near(across, 908 / 345.75, 1e-9);
        near(down, 1265 / 481.75, 1e-9);
        // The grid: each line from edge to edge, three of the screen's pixels wide.
        const from = all("moveTo"), to = all("lineTo");
        let upright = 0, level = 0;
        for (const [i, [x, y]] of from.entries()) {
          if (y === 0 && to[i][1] === box.height) { whole(x * across - 1.5); upright++; }
          if (x === 0 && to[i][0] === box.width) { whole(y * down - 1.5); level++; }
        }
        assert.ok(upright > 1 && level > 1, `${upright} and ${level} lines`);

        // What the browser says counts; and the pinch, which no density has in it.
        plain.exact = { width: 907, height: 1265 };
        drawn(plain);
        assert.equal(canvas.width, 907);
        plain.exact = null;
        screen_.pinched = 2;
        drawn(plain);
        assert.equal(canvas.width, Math.round(345.75 * 5.25));
        screen_.pinched = 1;

        const tiled = open({ tiles: { url: "https://t.example/{z}/{x}/{y}{r}.png" } });
        drawn(tiled);
        assert.ok(images.length && images.every(({ url }) => url.endsWith("@2x.png")));
        for (const image of images) image.load();
        all = drawn(tiled);
        assert.ok(all("drawImage").length > 1 && !all("lineTo").some(([, y]) => y === box.height));
        for (const [, left, top, width, height] of all("drawImage")) {
          for (const x of [left, left + width]) whole(x * across);
          for (const y of [top, top + height]) whole(y * down);
        }
        """,
    )


def test_the_richer_colours_wait_for_a_screen_and_a_browser_that_have_them(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        const orange = () => open().colour("#ff8000");
        assert.equal(orange(), "#ff8000");
        screen_.wide = true;
        assert.equal(orange(), map.richer("#ff8000"));
        // Chrome before 111 has the canvas and not the colour: it would draw black.
        screen_.knowsWide = false;
        assert.equal(orange(), "#ff8000");
        """,
    )


def test_a_map_that_was_left_lets_go_of_everything(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        const outside = () => heard.filter(([where]) => where === "outside").length;
        open();
        assert.equal(watching.size, 2);
        assert.equal(outside(), 1);
        // Only the first observer tells in Safari, which has no second one.
        const [plain] = watching;
        canvas.isConnected = false;
        plain.act([{}]);
        assert.equal(watching.size, 0);
        assert.deepEqual(heard, []);

        // The page outside stays when the frame goes, with the map still in it.
        canvas.isConnected = true;
        open();
        const [, , hide] = heard.find(([where, name]) => where === "window" && name === "pagehide");
        // One that is kept for "Back" comes back with the map, which goes on listening.
        hide({ persisted: true });
        assert.equal(outside(), 1);
        hide({ persisted: false });
        assert.equal(outside(), 0);
        """,
    )


def test_the_world_is_on_the_widest_map_once(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        box.width = 1340;
        const wideMap = open({ tiles: { url: "https://t.example/{z}/{x}/{y}" } }, 2);
        drawn(wideMap);
        for (const image of images) image.load();
        const all = drawn(wideMap);
        assert.deepEqual(all("rect"), [[(1340 - 1024) / 2, 0, 1024, box.height]]);
        const order = calls.map(([name]) => name);
        const clip = order.indexOf("clip");
        assert.ok(order.indexOf("rect") < clip);
        // More tiles than the world has, and each of them drawn while it is cut out.
        assert.ok(all("drawImage").length > 4);
        assert.ok(clip < order.indexOf("drawImage"));
        assert.ok(order.lastIndexOf("drawImage") < order.indexOf("restore", clip));
        """,
    )


def test_large_text_on_the_map_can_be_read(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        // The names of the meridians have room between them, at any zoom.
        for (const text of [12, 18, 24]) {
          screen_.text = text;
          for (let zoom = 3; zoom <= 19; zoom++) {
            const names = drawn(open({}, zoom))("fillText")
              .filter(([name, , y]) => name.endsWith("°") && y === text);
            assert.ok(names.length, `none at ${zoom}`);
            for (let i = 1; i < names.length; i++) {
              const [before, start] = names[i - 1];
              assert.ok(names[i][1] >= start + wide(before) + 4, `${text}px, zoom ${zoom}`);
            }
          }
        }

        // Counts 40 pixels apart, for discs that are up to twice as wide.
        const cells = [];
        const at = map.project(10.013, -30.017, 12);
        for (let i = -3; i <= 3; i++) {
          for (let j = -3; j <= 3; j++) {
            const { lat, lon } = map.unproject(at.x + 40 * i, at.y + 40 * j, 12);
            const types = { BLE: 4, WIFI: 6 };
            cells.push({ latitude: lat, longitude: lon, count: 10, radio_types: types });
          }
        }
        const opened = open();
        opened.cells = cells;
        const shown = (text, mode = "markers") => {
          screen_.text = text;
          opened.mode = mode;
          drawn(opened);
          return opened.markers;
        };
        const sum = (markers) => markers.reduce((all, { count }) => all + count, 0);
        assert.equal(shown(12).length, 49);
        // A finger's slightly larger text changes nothing.
        assert.equal(shown(14).length, 49);
        const fewer = shown(24);
        assert.ok(fewer.length >= 9 && fewer.length <= 25, `${fewer.length}`);
        assert.equal(sum(fewer), 490);
        assert.equal(fewer.reduce((all, { radioTypes }) => all + radioTypes.BLE, 0), 196);
        for (const { x, y, place } of fewer) {
          const back = map.project(place.lat, place.lon, 12);
          near(back.x - at.x + box.width / 2, x, 1e-6);
          near(back.y - at.y + box.height / 2, y, 1e-6);
        }
        // Together they lie where the 49 do, around the middle; and each count
        // is where its own observations are.
        for (const [axis, middle] of [["x", box.width / 2], ["y", box.height / 2]]) {
          const all = fewer.reduce((sum, marker) => sum + marker[axis] * marker.count, 0);
          near(all / 490, middle, 1e-3);
        }
        const own = map.mergeCounts(cells.slice(0, 1), 80, 12)[0];
        near(own.latitude, cells[0].latitude, 1e-9);
        near(own.longitude, cells[0].longitude, 1e-9);
        assert.equal(shown(24, "heatmap").length, 49);
        // While two fingers are on the map they stay the same ones.
        const counts = () => shown(24).map(({ count, place }) => [count, place]);
        const before = counts();
        for (const zoom of [12.1, 12.27, 12.45]) {
          opened.zoom = zoom;
          assert.deepEqual(counts(), before);
        }
        """,
    )


def test_a_tap_means_what_is_drawn_on_top(tmp_path):
    _run(
        tmp_path,
        """
        const small = { x: 100, y: 100, r: 12, count: 5 };
        const large = { x: 115, y: 100, r: 20, count: 900 };
        const single = { x: 130, y: 100, r: 6, count: 1 };
        const all = [large, single, small];
        const at = (x, y = 100) => map.markerAt(all, { x, y }, 6);
        // Nearer to the middle of the small one, and yet on the large one.
        assert.equal(at(104), large);
        assert.equal(at(92), small);
        assert.equal(at(128), single);
        // Beside all of them, but near enough; and too far.
        assert.equal(at(84), small);
        assert.equal(at(139), single);
        assert.equal(at(60), null);
        // In a heatmap nothing lies on top: the nearest of all is meant.
        const flat = (x) => map.markerAt(all, { x, y: 100 }, 6, false);
        assert.equal(flat(104), small);
        assert.equal(flat(116), large);
        assert.equal(flat(128), single);
        assert.equal(flat(60), null);
        """,
    )


def test_a_tap_on_the_heatmap_means_the_nearest_place(tmp_path):
    _run(
        tmp_path,
        _FAKE_BROWSER
        + """
        // Many observations at one point, and a single one 12 pixels beside it.
        const at = map.project(10.013, -30.017, 16);
        const one = (dx) => {
          const { lat, lon } = map.unproject(at.x + dx, at.y, 16);
          return { latitude: lat, longitude: lon, radio_type: "BLE" };
        };
        const opened = open({}, 16);
        opened.observations = [...Array(50).fill(one(0)), one(12)];
        globalThis.setTimeout = (act) => act();
        let chosen;
        opened.choose = (marker) => (chosen = marker);
        const tapped = (mode, dx) => {
          opened.mode = mode;
          drawn(opened);
          opened.lastTap = null;
          opened.tap({ x: box.width / 2 + dx, y: box.height / 2 }, 0);
          return chosen.count;
        };
        assert.deepEqual([0, 12].map((dx) => tapped("heatmap", dx)), [50, 1]);
        // As discs the single one lies on top where they meet.
        assert.deepEqual([0, 7].map((dx) => tapped("markers", dx)), [50, 1]);
        """,
    )
