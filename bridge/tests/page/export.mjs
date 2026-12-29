// What the export page asks for, and what it asks of the operator first: run by test_nodes_page.py.

import assert from "node:assert/strict";
import { all, choose, pick, tick, visible } from "./dom.mjs";

const SHA = "ab".repeat(32);
let file = { rows: "5", matched: "5", name: "cookie-jar-share-safe-20261227T090000Z.csv" };
const asked = [];
const json = (data) => ({ ok: true, status: 200, json: async () => data });
globalThis.fetch = async (path, init) => {
  if (path === "api/data/stats") return json({ radio_types: { WIFI: 5 }, detection_categories: {} });
  if (path.startsWith("api/data/observations?")) return json({ total: 5, items: [] });
  assert.equal(path, "api/data/export");
  asked.push(JSON.parse(init.body));
  const headers = {
    "Content-Disposition": `attachment; filename="${file.name}"`,
    "X-Export-Sha256": SHA, "X-Export-Rows": file.rows, "X-Export-Matched": file.matched,
  };
  return { ok: true, status: 200, headers: { get: (name) => headers[name] || null }, blob: async () => new Blob(["x"]) };
};
const saved = [];
URL.createObjectURL = () => "blob:x";
URL.revokeObjectURL = () => {};

const { DATA_VIEWS } = await import("./data.js");
const make = document.createElement;
document.createElement = (tag) => {
  const el = make(tag);
  if (tag === "a") el.click = () => saved.push(el.getAttribute("download"));
  return el;
};
const page = document.createElement("main");
document.body.replaceChildren(page);
await DATA_VIEWS.export(page, new URLSearchParams({ radio_type: "WIFI" }));

const [, form] = all(page, (el) => el.tagName === "FORM");
const [format, decimals] = all(form, (el) => el.tagName === "SELECT");
const [shareSafe, evidence] = all(form, (el) => el.getAttribute("type") === "radio");
const [go] = all(form, (el) => el.getAttribute("type") === "submit");
const changed = (change) => { change(); form.fire("change"); };
const submit = async () => {
  for (const listener of form.listeners.get("submit")) await listener({ preventDefault() {} });
};
const filters = { radio_type: "WIFI" };

// It begins with the file that may be handed on.
assert.ok(shareSafe.checked && visible(decimals) && !go.disabled);
await submit();
assert.deepEqual(asked.pop(), { format: "csv", profile: "share_safe", filters, coordinate_decimals: 2 });
assert.deepEqual(saved, [file.name]);
assert.ok(form.textContent.includes(`: 5 rows. SHA-256 ${SHA}`), form.textContent);

// One that leaves something out says so, also where the receiver did not count it as a match.
const others = `that match. The others are left out by this format or profile, or are older than what one file holds. SHA-256 ${SHA}`;
file = { ...file, rows: "4", matched: "4" };
await submit();
assert.ok(form.textContent.includes(`: 4 rows of the 5 ${others}`), form.textContent);
asked.pop();

// Evidence goes nowhere before it is confirmed.
changed(() => pick(evidence));
assert.ok(!visible(decimals) && go.disabled);
await submit();
assert.deepEqual(asked, []);
changed(() => tick("f-evidence-ack"));
changed(() => choose(format, "json"));
await submit();
assert.deepEqual(asked.pop(), { format: "json", profile: "evidence", filters, confirm: "evidence" });

// WiGLE's format is evidence and nothing else, and is confirmed for itself.
changed(() => choose(format, "wigle"));
assert.ok(evidence.checked && shareSafe.disabled && go.disabled);
assert.ok(form.textContent.includes("sends nothing to WiGLE"));
changed(() => tick("f-evidence-ack"));
file = { rows: "2", matched: "3", name: "cookie-jar-evidence-wigle-20261227T090000Z.csv" };
await submit();
assert.deepEqual(asked.pop(), { format: "wigle", profile: "evidence", filters, confirm: "evidence" });
assert.ok(form.textContent.includes(`: 2 rows of the 5 ${others}`), form.textContent);

// And back to the safe one with the next format.
changed(() => choose(format, "geojson"));
assert.ok(shareSafe.checked && !shareSafe.disabled && !evidence.checked && !go.disabled);
await submit();
assert.deepEqual(asked.pop(), { format: "geojson", profile: "share_safe", filters, coordinate_decimals: 2 });
