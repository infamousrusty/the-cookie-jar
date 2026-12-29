// The Dashboard makes a damaged index anew: run by test_nodes_page.py.

import assert from "node:assert/strict";
import { all, press, visible } from "./dom.mjs";

const stats = {
  uploads: 3, observations: 9, mapped_observations: 0, integrity_warnings: 0, retention_days: 14,
  archive_bytes: 2 ** 20, index_bytes: 2 ** 21, max_archive_bytes: 2 ** 33, latest_upload: null,
  radio_types: {}, detection_categories: {},
};
const health = {
  integrity: { ok: false, results: ["a page is wrong"], schema_version: 10, foreign_key_violations: 0 },
};
const failing = (code) => ({ ok: false, status: 502, json: async () => ({ error: code }) });
const giving = (data) => ({ ok: true, status: 200, json: async () => data });
let index = failing("index_damaged");
let rebuild = { state: "none", needed_bytes: 5 * 2 ** 30, free_bytes: 7 * 2 ** 30 };
let began = giving({ state: "running", uploads: 0, done: 0 });
let answers = true; // Whether the receiver says how far a rebuild is.
const asked = [];
globalThis.fetch = async (path, init) => {
  asked.push(init.method + " " + path);
  if (path === "api/data/stats") return index;
  if (path === "api/data/health") return giving(health);
  assert.equal(path, "api/data/rebuild");
  if (init.method === "GET") return answers ? giving(rebuild) : failing("receiver_unavailable");
  assert.deepEqual(JSON.parse(init.body), { confirm: "rebuild" });
  return began;
};
const timers = [];
const wait = globalThis.setTimeout;
globalThis.setTimeout = (what, ms) => { timers.push([what, ms]); return timers.length; };
globalThis.clearTimeout = () => {};
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise((done) => wait(done, 0)); };
const later = async () => {
  for (const [what, ms] of timers.splice(0)) if (ms === 2000) what();
  await settle();
};

const { DATA_VIEWS } = await import("./data.js");
let page;
const show = async () => {
  page = document.createElement("main");
  document.body.replaceChildren(page);
  await DATA_VIEWS.dashboard(page, new URLSearchParams());
  await settle();
};
const offered = () => all(document.body, (e) => e.tagName === "BUTTON" && visible(e)).map((e) => e.textContent);
const says = (...words) => { for (const some of words) assert.ok(page.textContent.includes(some), some + " in: " + page.textContent); };
const START = "Make the index anew";
const CONFIRM = "Confirm: make it anew";
const posts = () => asked.filter((one) => one.startsWith("POST")).length;
const start = async () => { press(START); press(CONFIRM); await settle(); };

// Damaged: the page says so, what making it anew can lose and needs, and offers that.
await show();
says("The index of the uploads is damaged", "what cannot be read of it is lost", "uploads that are deleted in that time");
says("Needs 5.00 GiB free", "7.00 GiB are free");
assert.deepEqual(offered(), [START]);
press(START);
await settle();
assert.equal(posts(), 0, "asks first");

// No room for it: said, and it can be tried again.
began = failing("not_enough_disk_space");
press(CONFIRM);
await settle();
says("too little room on the disk");
assert.deepEqual(offered(), [START]);

// Under way: how far it is, looked at now and then, and nothing to press.
began = giving({ state: "running", uploads: 0, done: 0 });
rebuild = { state: "running", uploads: 3000, done: 1 };
await start();
says("1 of " + (3000).toLocaleString() + " uploads");
assert.deepEqual(offered(), []);
rebuild.done = 2;
await later();
says("2 of ");

// An answer that does not come ends nothing, and nobody is asked to start again.
answers = false;
await later();
says("Nobody can say now how far it is");
assert.deepEqual(offered(), []);
answers = true;
rebuild.done = 3;
await later();
says("3 of ");
assert.ok(!page.textContent.includes("Nobody can say"));

// Somebody who comes to the page meanwhile sees the same, also when the two answers
// that the page is made of are not of the same moment.
index = failing("index_being_rebuilt");
await show();
says("3 of ");
assert.deepEqual(offered(), []);
answers = false;
await show();
says("The index is being made anew");
assert.deepEqual(offered(), []);
answers = true;
asked.length = 0;
await later();
assert.deepEqual(asked, ["GET api/data/rebuild"], "only the page that is shown asks, and once");
says("3 of ");

// It failed: said once, and offered again.
rebuild = { state: "failed", error: "rebuild_failed", finished_at: "2026-12-27T01:00:00+00:00" };
index = failing("index_damaged");
await later();
says("could not be made anew", "The index of the uploads is damaged");
assert.ok(!page.textContent.includes("The index is being made anew"));
assert.deepEqual(offered(), ["Hide", START]);

// It is there: the figures, and what came of it.
rebuild = {
  state: "done", finished_at: "2026-12-27T02:00:00+00:00",
  uploads: 3, failed: 1, unreadable: 2, annotations: 4, audit_rows: 5, not_taken_over: 6, observations_unread: 8, parts_unread: 1, uploads_lost: 7,
};
index = giving(stats);
await start();
const RESULT = ["The index was made anew on ", ": 3 uploads", "on 4 of their observations", "5 lines of the audit log",
  "1 files could not be indexed", "2 files could not be read. They stay in the archive",
  "6 notes or lines of the audit log could not be taken over", "8 observations of the old index could not be read", "7 uploads of the old index are not in the new one",
  "Parts of the old index"];
says(...RESULT, "3.0 MiB of 8.00 GiB");
assert.ok(!page.textContent.includes("Nothing was lost"));
assert.ok(!offered().includes(START));

// Whoever was elsewhere when it finished is told as well, until somebody has seen it.
await show();
says(...RESULT);
press("Hide");
assert.ok(!page.textContent.includes("made anew on"));
await show();
assert.ok(!page.textContent.includes("made anew on"));

// A sound index is not offered to be made anew, until a check finds something wrong.
assert.ok(!offered().includes(START));
press("Check index health");
await settle();
says("a page is wrong");
assert.ok(offered().includes(START));

// The app did not get the question across, or not the answer: that is found out first.
began = failing("receiver_unavailable");
rebuild = { ...rebuild, finished_at: "2026-12-27T03:00:00+00:00", failed: 0, unreadable: 0, not_taken_over: 0, observations_unread: 0, parts_unread: 0, uploads_lost: 0 };
const before = posts();
await start();
assert.equal(posts(), before + 1);
says("made anew on ", "Nothing was lost.");
