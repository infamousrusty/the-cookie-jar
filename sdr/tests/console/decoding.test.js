import assert from "node:assert/strict";
import test from "node:test";

import { Things, areaText, decoderReason, decoderState, fieldName, fieldTexts, nameOf, placeName, readArea, receptionText, strengthText, tellsPlaces, thingOf, whereText, wordsOf } from "./decoding.js";

const SHIP = {
  result_id: "r_2", decoder_id: "x_1", subject_kind: "ship", subject: "235012345", id_mode: "plain",
  heard_at: "2026-12-27T10:00:00Z", fields: { latitude: 50.1, longitude: -1.25, speed_kn: 12.3 },
};
const TYRE = { result_id: "r_9", decoder_id: "x_2", subject_kind: "device", subject: "", id_mode: "none", heard_at: "2026-12-27T10:00:00Z", fields: { model: "Tyre" } };

test("the name of a field says what it is and in which unit", () => {
  const read = (...names) => names.map((name) => fieldName(name).join(" | "));
  assert.deepEqual(read("temperature_c", "humidity_percent", "wind_m_s", "gust_m_s", "wind_from_deg", "rain_mm", "rain_mm_h"), [
    "Temperature | °C", "Humidity | %", "Wind | m/s", "Gust | m/s", "Wind from | °", "Rain | mm", "Rain | mm/h",
  ]);
  assert.deepEqual(read("uv_index", "co2_ppm", "pm2_5_ug_m3", "pm10_ug_m3", "climb_ft_min", "altitude_ft", "length_m", "battery_ok"), [
    "UV index | ", "CO₂ | ppm", "PM2.5 | µg/m³", "PM10 | µg/m³", "Climb | ft/min", "Altitude | ft", "Length | m", "Battery OK | ",
  ]);
  assert.deepEqual(read("model", "call_sign", "spreading_factor", "c", "bandwidth_hz"), ["Model | ", "Call sign | ", "Spreading factor | ", "C | ", "Bandwidth | Hz"]);
  assert.equal(wordsOf("weather_station"), "Weather station");
});

test("what is told is read as pairs, and a position is one of them", () => {
  assert.deepEqual(fieldTexts({ temperature_c: -4.2, battery_ok: true, name: "EXAMPLE_ONE" }), [["Temperature", "−4.2 °C"], ["Battery OK", "yes"], ["Name", "EXAMPLE ONE"]]);
  assert.deepEqual(fieldTexts({ latitude: 51.5, longitude: -0.1416, course_deg: 88.5, moving: false }), [
    ["Position", "51.5000° N, 0.1416° W"], ["Course", "88.5°"], ["Moving", "no"],
  ]);
  assert.deepEqual(fieldTexts({ latitude: 51.5 }), [["Latitude", "51.5"]]);
  assert.equal(whereText(-33.9, 151.2), "33.9000° S, 151.2000° E");
});

test("a decoder in words", () => {
  assert.deepEqual(decoderState({ state: "running" }), ["works", "ok"]);
  assert.match(decoderReason({ enabled: true, reason: "taken_by_person", error: null }), /goes on by itself/);
  assert.match(decoderReason({ enabled: true, reason: null, error: "radio_lost" }), /plug/);
  assert.equal(decoderReason({ enabled: true, reason: null, error: null }), "");
  // Whoever switches one off knows why it does nothing.
  assert.equal(decoderReason({ enabled: false, reason: "no_decoder" }), "");
  const kind = { places: [{ name: "433.92 MHz, Europe", frequency_hz: 433_920_000 }] };
  assert.equal(placeName(kind, 433_920_000), "433.92 MHz, Europe");
  assert.equal(placeName(undefined, 433_920_000), "433.920 MHz");
});

test("a thing is called by what it sends, or by its model and a part of its code", () => {
  assert.equal(nameOf(SHIP), "235012345");
  assert.equal(nameOf({ ...SHIP, fields: { name: "EXAMPLE_ONE" } }), "EXAMPLE ONE");
  assert.equal(nameOf({ subject_kind: "aircraft", subject: "4ca123", id_mode: "plain", fields: { call_sign: "" } }), "4CA123");
  assert.equal(nameOf({ subject_kind: "sensor", subject: "0a1b2c3d4e5f6071", id_mode: "hashed", fields: { model: "Nexus-TH" } }), "Nexus-TH · 0a1b");
  assert.equal(nameOf(TYRE), "Tyre");
  assert.equal(nameOf({ ...TYRE, fields: {} }), "Device");
});

test("how well a decoder receives, and when the gain is too high", () => {
  const good = { seconds: 60, messages: 1200, positions: 300, senders: 12, signal_dbfs: -18, noise_dbfs: -32.04, too_strong: 6 };
  assert.equal(receptionText(good), "1,200 messages in 60 s, 300 with a position; 12 senders; level −18.0 dBFS, 14 dB above the noise");
  assert.match(receptionText({ ...good, too_strong: 200 }), /; 17 % are too strong, and with a lower gain more may be heard$/);
  // Three of ten say nothing yet.
  assert.equal(receptionText({ ...good, messages: 10, senders: 1, signal_dbfs: null, too_strong: 3 }), "10 messages in 60 s, 300 with a position; 1 sender");
  assert.equal(receptionText({ ...good, messages: 0, positions: 0, senders: 0, signal_dbfs: null, too_strong: 0 }), "0 messages in 60 s, 0 with a position; 0 senders");
  assert.equal(receptionText(null), "");
  assert.equal(strengthText({ level_dbfs: -12, snr_db: 21.44 }), "−12.0 dBFS, 21.4 dB above the noise");
  assert.equal(strengthText({ level_dbfs: -12, snr_db: null }), "−12.0 dBFS");
  assert.equal(strengthText({ level_dbfs: null, snr_db: 3 }), "");
});

test("an area is three numbers, or none", () => {
  assert.deepEqual(readArea({ latitude: "51.5", longitude: " -0,14 ", radius: "50" }), { latitude: 51.5, longitude: -0.14, radius_km: 50 });
  assert.equal(readArea({ latitude: "", longitude: " ", radius: "" }), null);
  for (const [latitude, longitude, radius] of [["51", "0", ""], ["", "0", "5"], ["91", "0", "5"], ["51", "181", "5"], ["51", "0", "0"], ["51", "0", "1001"], ["north", "0", "5"]]) {
    assert.throws(() => readArea({ latitude, longitude, radius }), /needs a latitude/);
  }
  assert.equal(areaText({ latitude: 51.5, longitude: -0.14, radius_km: 50 }), "50 km round 51.5000° N, 0.1400° W");
  assert.equal(areaText(null), "");
  assert.equal(tellsPlaces({ subjects: [{ fields: ["name"] }, { fields: ["latitude", "longitude"] }] }), true);
  assert.equal(tellsPlaces({ subjects: [{ fields: ["model"] }] }), false);
  assert.equal(tellsPlaces(undefined), false);
});

test("each thing is there once, with the newest of what it said", () => {
  const things = new Things();
  const later = (id, seconds, fields) => ({ ...SHIP, result_id: id, heard_at: new Date(Date.parse(SHIP.heard_at) + seconds * 1000).toISOString(), fields });
  things.add([later("r_4", 20, { name: "EXAMPLE_ONE" }), SHIP]);
  assert.deepEqual(things.list().map(({ last, fields }) => [last.result_id, fields]), [["r_4", { ...SHIP.fields, name: "EXAMPLE_ONE" }]]);
  // One that comes twice, and one from before, change nothing that is newer.
  const before = things.list()[0];
  things.add([later("r_4", 20, { name: "EXAMPLE_ONE" })]);
  assert.equal(things.list()[0], before);
  things.add([later("r_1", -5, { speed_kn: 3, heading_deg: 7 })]);
  assert.deepEqual(things.list()[0].fields, { speed_kn: 12.3, heading_deg: 7, latitude: 50.1, longitude: -1.25, name: "EXAMPLE_ONE" });
  // What it said a while ago is not put beside what it says now.
  things.add([later("r_7", 3600, { speed_kn: 1 })]);
  assert.deepEqual(things.list()[0].fields, { speed_kn: 1 });
});

test("things without a name are told apart by what they say", () => {
  assert.equal(thingOf(TYRE), thingOf({ ...TYRE, result_id: "r_10" }));
  assert.notEqual(thingOf(TYRE), thingOf({ ...TYRE, fields: { model: "Door" } }));
  assert.notEqual(thingOf({ ...TYRE, fields: { bandwidth_hz: 1 } }), thingOf({ ...TYRE, fields: { bandwidth_hz: 2 } }));
  assert.notEqual(thingOf(TYRE), thingOf({ ...TYRE, decoder_id: "x_3" }));
});

test("there are never more things than a page can bear, and none of a decoder that is gone", () => {
  const things = new Things(3);
  things.add([5, 2, 4, 1, 3].map((at) => ({ ...SHIP, result_id: "r_" + at, subject: String(at) })));
  assert.deepEqual(things.list().map(({ last }) => last.subject), ["3", "4", "5"]);
  things.add([TYRE]);
  things.without((id) => id === "x_2");
  assert.deepEqual(things.list().map(({ last }) => last.subject_kind), ["device"]);
  things.clear();
  assert.deepEqual(things.list(), []);
});
