// The review form of an observation says which one it means: run by test_nodes_page.py.

import assert from "node:assert/strict";
import { all, choose, visible } from "./dom.mjs";

const UPLOAD = "ab".repeat(16);
const observation = {
  id: 7, upload_id: UPLOAD, source_row: 3, ssid: "Example", review_status: "new", note: "", map_excluded: 0, raw: {},
};
let answer = { ok: false, status: 409, json: async () => ({ error: "observation_changed" }) };
const sent = [];
globalThis.fetch = async (path, init) => {
  assert.equal(path, "api/data/observations/7");
  if (init.method === "GET") return { ok: true, status: 200, json: async () => observation };
  sent.push(JSON.parse(init.body));
  return answer;
};
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise((done) => setTimeout(done, 0)); };

const { observationPanel } = await import("./data.js");
const slot = document.createElement("div");
slot.scrollIntoView = () => {};
globalThis.getComputedStyle = () => ({ scrollPaddingTop: "0px" });
globalThis.window = { innerHeight: 100 };
const nav = document.createElement("nav");
nav.id = "nav";
document.body.replaceChildren(nav, slot);
const saved = [];
await observationPanel(slot, 7, (what) => saved.push(what));
const [form] = all(slot, (el) => el.tagName === "FORM" && visible(el));
const [note] = all(form, (el) => el.tagName === "TEXTAREA");
const [review] = all(form, (el) => el.tagName === "SELECT");
note.value = "Seen again";
choose(review, "interesting");
const submit = async () => {
  for (const listener of form.listeners.get("submit")) await listener({ preventDefault() {} });
  await settle();
};

// The number is that of another observation now: nothing is saved, and the text stays.
await submit();
assert.deepEqual(sent, [
  { note: "Seen again", review_status: "interesting", map_excluded: false, upload_id: UPLOAD, source_row: 3 },
]);
assert.ok(form.textContent.includes("Nothing was saved: the index has been made anew"), form.textContent);
assert.equal(note.value, "Seen again");
assert.deepEqual(saved, []);

answer = { ok: true, status: 200, json: async () => ({ id: 7, updated: true }) };
await submit();
assert.ok(form.textContent.includes("Saved."));
assert.deepEqual(saved, [{ id: 7, leftOff: false }]);
