import assert from "node:assert/strict";
import test from "node:test";

import {
  Unreadable, bandAt, bandsIn, channelText, countText, found, fromTable, placeInFile, placed, readBand, readFile, readTags, textOf, toTable, withBand, wrongTag,
} from "./catalogue.js";

const BEACON = {
  v: 1, bookmark_id: "b_01KFDMZ0000000000000000001", name: "Beacon", frequency_hz: 144_430_000, mode: "cw", bandwidth_hz: 500,
  squelch_dbfs: -90.5, tags: ["beacon", "2m"], note: "On all day", created_at: "2026-12-27T00:00:00Z", changed_at: "2026-12-27T00:00:00Z",
};
const STATION = { ...BEACON, bookmark_id: "b_01KFDMZ0000000000000000002", name: "Station", frequency_hz: 93_500_000, mode: "wfm", bandwidth_hz: 200_000, squelch_dbfs: null, tags: [], note: "" };
const BANDS = [
  { low_hz: 87_500_000, high_hz: 108_000_000, name: "Broadcasting" },
  { low_hz: 108_000_000, high_hz: 117_975_000, name: "Beacons" },
  { low_hz: 118_000_000, high_hz: 137_000_000, name: "Airband" },
];
const names = (shown) => shown.map(({ band, at }) => band.name + at);

test("bookmarks are found by every word, wherever it stands", () => {
  const all = [STATION, BEACON];
  assert.deepEqual(found(all, "  "), all);
  assert.deepEqual(found(all, "2M day"), [BEACON]);
  assert.deepEqual(found(all, "2m night"), []);
  assert.deepEqual(found(all, "93.500 mhz"), [STATION]);
  assert.deepEqual(found(all, "broadcast"), [STATION]);
  // A word does not reach from one field into the next.
  assert.deepEqual(found(all, "beaconbeacon"), []);
});

test("a frequency lies in one band, which ends before its end", () => {
  const at = (hz) => bandAt(BANDS, hz)?.name ?? null;
  assert.deepEqual([87_499_999, 87_500_000, 107_999_999, 108_000_000].map(at), [null, "Broadcasting", "Broadcasting", "Beacons"]);
  assert.deepEqual([117_975_000, 118_000_000, 137_000_000].map(at), [null, "Airband", null]);
  assert.equal(bandAt([], 1), null);
});

test("the bands of a view keep their place in the plan", () => {
  assert.deepEqual(names(bandsIn(BANDS, { centre: 100e6, span: 2e6 })), ["Broadcasting0"]);
  assert.deepEqual(names(bandsIn(BANDS, { centre: 113e6, span: 10e6 })), ["Beacons1"]);
  assert.deepEqual(names(bandsIn(BANDS, { centre: 113e6, span: 10.1e6 })), ["Broadcasting0", "Beacons1", "Airband2"]);
  assert.deepEqual(names(bandsIn(BANDS, { centre: 200e6, span: 10e6 })), []);
});

test("a band is put where it belongs, and not over another one", () => {
  const fresh = { low_hz: 117_975_000, high_hz: 118_000_000, name: "Gap" };
  assert.deepEqual(withBand(BANDS, fresh).bands.map((one) => one.name), ["Broadcasting", "Beacons", "Gap", "Airband"]);
  assert.equal(withBand(BANDS, { ...fresh, high_hz: 118_000_001 }).clash, BANDS[2]);
  assert.equal(withBand(BANDS, { ...fresh, low_hz: 117_974_999 }).clash, BANDS[1]);
  const longer = { ...BANDS[2], high_hz: 138_000_000 };
  assert.deepEqual(withBand(BANDS, longer, BANDS[2]).bands, [BANDS[0], BANDS[1], longer]);
});

test("a band as somebody types it", () => {
  const typed = { low: "118", high: "136.975 MHz", name: " Airband ", service: "", mode: "am", width: "8.33", reception: "private" };
  assert.deepEqual(readBand(typed), {
    low_hz: 118_000_000, high_hz: 136_975_000, name: "Airband", service: "", mode: "am", bandwidth_hz: 8330, reception: "private",
  });
  assert.deepEqual(Object.keys(readBand({ ...typed, mode: "", width: " " })), ["low_hz", "high_hz", "name", "service", "reception"]);
  for (const wrong of [{ low: "x" }, { high: "" }, { high: "118" }, { name: " " }, { width: "wide" }, { width: "0" }, { width: "-1" }]) {
    assert.throws(() => readBand({ ...typed, ...wrong }), Unreadable, JSON.stringify(wrong));
  }
});

test("tags as somebody types them", () => {
  assert.deepEqual(readTags(" 2m, Beacon ,,2M, two   words "), ["2m", "beacon", "two words"]);
  assert.equal(wrongTag(["2m", "two words", "a_b-c"]), null);
  assert.equal(wrongTag(["2m", "café"]), "café");
  assert.equal(wrongTag(["x".repeat(33)]), "x".repeat(33));
  assert.equal(wrongTag(Array.from({ length: 17 }, (_, n) => "t" + n)), "t16");
});

test("names stand beside each other or not at all", () => {
  const marks = [10, 40, 60, 100, 395].map((x) => ({ x, wide: 30 }));
  assert.deepEqual(placed(marks, 400), [0, null, 45, 85, 370]);
});

test("how a bookmark is received", () => {
  assert.equal(channelText(BEACON), "Morse, 500 Hz, squelch −90.5 dBFS");
  assert.equal(channelText(STATION), "Broadcast FM, 200 kHz");
  assert.equal(channelText({ mode: null, bandwidth_hz: null }), "");
});

const COMES_BACK = ({ v, created_at, changed_at, squelch_dbfs, ...rest }) => (squelch_dbfs === null ? rest : { ...rest, squelch_dbfs });

test("a table gives back what it was made from", () => {
  const odd = [
    { ...BEACON, name: '=HYPERLINK("http://x","y")', note: "-1, or\n\"two\"; three\tfour" },
    { ...BEACON, name: "'=1+1", note: "'quoted'" },
    { ...BEACON, name: "@SUM(A1)", note: "＝1" },
    { ...BEACON, name: "+44", note: "'" },
    { ...BEACON, name: "see;=1+41;end", note: "a;'=1; b;\"=2\";''-3;; 5;" },
    { ...BEACON, name: ' "=1', note: "plain; and = simple" },
  ];
  const text = toTable([STATION, BEACON, ...odd]);
  assert.deepEqual(fromTable(text), [STATION, BEACON, ...odd].map(COMES_BACK));
  // What a spreadsheet would run begins with something else.
  const first = text.split("\r\n").slice(1).map((line) => line.replace(/^"/, "")[0]);
  assert.deepEqual(first.slice(2, 3), ["'"]);
  assert.ok(!/(^|,|\r\n)"?[=+@＝]/.test(text));
  assert.ok(text.includes("plain; and = simple"));
  // A level is a number, and stays one.
  assert.ok(text.includes(",-90.5,"));
});

test("no part of a table is a formula, whatever stands between its cells", () => {
  const evil = ["=1", ";=1", "x;=1+41;y", 'x;"=1', 'x";=1', "x;;+1", "x; =1", "＝1;－2", ";'=1", "x;\"\"=1", "-1;-1"];
  // This is how a spreadsheet divides a line at `between`: a cell with quotation marks ends
  // with them, and what follows up to the next mark belongs to it.
  const cells = (line, between) => {
    const found = [];
    for (let rest = line; rest !== null; ) {
      const [, quoted = "", plain] = /^((?:"(?:[^"]|"")*")?)([^]*)$/.exec(rest);
      const end = plain.indexOf(between);
      found.push(quoted.slice(1, -1).replaceAll('""', '"') + (end < 0 ? plain : plain.slice(0, end)));
      rest = end < 0 ? null : plain.slice(end + 1);
    }
    return found;
  };
  for (const text of evil) {
    const [, line] = toTable([{ ...STATION, name: text, note: text }]).split("\r\n");
    for (const between of [",", ";"]) {
      for (const one of cells(line, between)) assert.ok(!/^["\s]*[=+\-@＝＋－＠]/.test(one), JSON.stringify([text, between, one]));
    }
    assert.equal(fromTable(toTable([{ ...STATION, name: text }]))[0].name, text);
  }
});

test("a file in another alphabet is not guessed at", () => {
  const bytes = (...codes) => Uint8Array.from(codes).buffer;
  assert.equal(textOf(new TextEncoder().encode("\ufeffCafé").buffer), "Café");
  assert.throws(() => textOf(bytes(0x43, 0x61, 0x66, 0xe9)), (refusal) => refusal instanceof Unreadable && /UTF-8/.test(refusal.message));
  assert.throws(() => textOf(bytes(0xff, 0xfe, 0x41, 0)), Unreadable);
});

test("a table that a spreadsheet has written in its own way", () => {
  const cells = [["Note", "MODE", "frequency_hz", "Name", "colour"], ["", "Am", "118000000", '"Tower; ""north"""', "red"], ["", "", "", "", ""], ["x", "usb", "7100000", "Net"]];
  for (const between of [";", "\t", ","]) {
    for (const end of ["\n", "\r\n", "\r"]) {
      for (const last of ["", end]) {
        const text = cells.map((row) => row.join(between)).join(end) + last;
        assert.deepEqual(fromTable(text), [
          { name: 'Tower; "north"', frequency_hz: 118_000_000, mode: "am", bandwidth_hz: 9_000, tags: [], note: "" },
          { name: "Net", frequency_hz: 7_100_000, mode: "usb", bandwidth_hz: 2_800, tags: [], note: "x" },
        ]);
      }
    }
  }
});

test("a table that cannot be read says where it is wrong", () => {
  const head = "name,frequency_hz,mode,squelch_dbfs\n";
  const cases = [
    ["", /empty/],
    ["Beacon,144430000,cw", /Missing: name, frequency_hz, mode/],
    ["name,mode\nx,am", /Missing: frequency_hz\./],
    [head + '"x,1,am', /not closed/],
    [head + "a,1,am\nx,1,fm", /Row 3 has no mode that can be read: fm/],
    [head + "x,1.5,am", /Row 2 has no frequency_hz that can be read: 1.5/],
    [head + "x,,am", /Row 2 has no frequency_hz that can be read: nothing/],
    [head + ",1,am", /Row 2 has no name/],
    [head + 'x,1,am,"-60,5"', /Row 2 has no squelch_dbfs that can be read: -60,5/],
    [head + "x,1,constructor", /no mode/],
  ];
  for (const [text, why] of cases) assert.throws(() => fromTable(text), (refusal) => refusal instanceof Unreadable && why.test(refusal.message), text);
});

test("a file of either kind", () => {
  const all = { bookmarks: [BEACON], band_plans: [{ name: "x" }], scan_profiles: [] };
  assert.deepEqual(readFile("\ufeff" + JSON.stringify(all)), all);
  assert.deepEqual(readFile(JSON.stringify({ bookmarks: [BEACON], other: 1 })), { bookmarks: [BEACON], band_plans: [], scan_profiles: [] });
  assert.deepEqual(readFile(toTable([BEACON])).bookmarks, [COMES_BACK(BEACON)]);
  for (const text of ["{", "[]", "{}", "[1]", '{"bookmarks": 1}']) assert.throws(() => readFile(text), Unreadable, text);
});

test("what is in a file, and where something is wrong in it", () => {
  assert.equal(countText({ bookmarks: 1200, band_plans: 1, scan_profiles: 0 }), (1200).toLocaleString() + " bookmarks, 1 band plan");
  assert.equal(countText({}), "nothing");
  assert.equal(placeInFile("ImportRequest: Expected `int` - at `$.bookmarks[4].frequency_hz`"), "bookmark number 5");
  assert.equal(placeInFile("still something else"), "");
});
