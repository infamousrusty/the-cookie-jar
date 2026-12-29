// SDR console: bookmarks, band plans and scan profiles as a file, and back.
//
// The file is made here from what everybody may read. What comes from a file is checked by
// the platform, which takes all of it or nothing.

"use strict";

import { button, h, once, render, saveBlob, setText } from "./ui.js";
import { Unreadable, countText, placeInFile, readFile, textOf, toTable } from "./catalogue.js";
import { tick, why } from "./controls.js";

/** The platform takes no more at once (interface/operations.py). */
const LARGEST = 8 * 1024 * 1024;
const PATIENCE_MS = 60_000;
/** What a refusal means here, where it says something else than usual. */
const REFUSALS = {
  newer_schema: "The file comes from a newer version of the platform.",
  not_found: "A scan profile needs a bookmark that is neither here nor in the file.",
};

/** All that a person has made, with the ids, so that another platform knows it again. */
async function everything(app) {
  const [{ bookmarks }, { plans }, { scan_profiles }] = await Promise.all(["/bookmarks", "/band-plans", "/scan-profiles"].map((path) => app.ask("GET", path)));
  // The plans that come with the platform are there on every other one, too.
  const own = plans.filter((plan) => !plan.built_in);
  const band_plans = await Promise.all(own.map((plan) => app.ask("GET", "/band-plans/" + plan.plan_id)));
  return { bookmarks, band_plans, scan_profiles };
}

const today = () => new Date().toISOString().slice(0, 10);

/** The card with the files. `after` runs when something was taken from one. */
export function filesCard(app, after) {
  const trouble = h("p", { class: "form-message", attrs: { role: "alert" } });
  const news = h("p", { class: "muted", attrs: { role: "status" } });
  const attempt = async (work) => {
    setText(trouble, "");
    setText(news, "");
    try {
      await work();
    } catch (refusal) {
      setText(trouble, why(refusal));
    }
  };
  const act = (label, work, cls = "secondary") => {
    const el = button(label, () => once(el, () => attempt(work)), cls);
    return el;
  };
  const save = [
    act("Save everything", async () => {
      const file = new Blob([JSON.stringify(await everything(app)) + "\n"], { type: "application/json" });
      saveBlob("sdr-" + today() + ".json", file);
      if (file.size > LARGEST) setText(news, "The file is saved, but it is larger than a platform takes back at once (8 MB). Whoever needs it there has to divide it.");
    }),
    act("Save the bookmarks as a table", async () => {
      const { bookmarks } = await app.ask("GET", "/bookmarks");
      saveBlob("sdr-bookmarks-" + today() + ".csv", new Blob([toTable(bookmarks)], { type: "text/csv" }));
    }),
  ];
  return h("section", { class: "card" }, [
    h("h2", { class: "card-title", text: "Files" }),
    h("p", { class: "muted", text: "Everything: bookmarks, scan profiles and your own band plans, for another platform or to keep. The table is for a spreadsheet, and can be taken back too." }),
    h("div", { class: "row" }, save),
    app.me.role === "viewer" ? null : taking(app, attempt, act, news, after),
    trouble,
    news,
  ]);
}

function taking(app, attempt, act, news, after) {
  const input = h("input", { attrs: { type: "file", accept: ".json,.csv,application/json,text/csv", "aria-label": "Take from a file" } });
  const within = h("div", { class: "stack" });
  let file = null;
  const over = tick("Put what is in the file in the place of what is here", false, () => {});
  const go = act("Take it", async () => {
    let taken;
    try {
      taken = await app.ask("POST", "/catalogue/import", { ...file, replace: over.box.checked }, PATIENCE_MS);
    } catch (refusal) {
      refusal.message = REFUSALS[refusal.code] ?? refusal.message;
      const place = placeInFile(refusal.detail);
      if (place) refusal.message += " The first that is wrong is " + place + ".";
      throw refusal;
    }
    const each = (word) => countText(Object.fromEntries(Object.entries(taken).map(([kind, counts]) => [kind, counts[word]])));
    const parts = [["added", "Added"], ["replaced", "Replaced"], ["left", "Left as they were"]].map(([word, said]) => [said, each(word)]);
    clear();
    setText(news, parts.filter(([, text]) => text !== "nothing").map(([said, text]) => said + ": " + text + ".").join(" ") || "The file had nothing in it.");
    await after();
  }, "");
  const clear = () => {
    // The button goes away with its question, so whoever pressed it goes on from the field.
    const pressed = within.contains(document.activeElement);
    empty();
    input.value = "";
    if (pressed) input.focus();
  };
  const empty = () => {
    file = null;
    // Each file is a question of its own whether it may write over what is here.
    over.box.checked = false;
    render(within, []);
  };
  const read = async () => {
    const [chosen] = input.files;
    empty();
    if (!chosen) return;
    if (chosen.size > LARGEST) throw new Unreadable("The file is larger than the platform takes at once (8 MB).");
    const found = readFile(textOf(await chosen.arrayBuffer()));
    // Another one can have been chosen while this one was read.
    if (input.files[0] !== chosen) return;
    file = found;
    const barred = file.band_plans.length > 0 && app.me.role !== "administrator";
    const said = [h("p", { text: "In this file: " + countText(Object.fromEntries(Object.entries(file).map(([kind, list]) => [kind, list.length]))) + "." })];
    if (barred) {
      file.band_plans = [];
      said.push(h("p", { class: "muted", text: "Only an administrator can take its band plans. They are left out." }));
    }
    render(within, [...said, over.row, h("div", { class: "row" }, [go])]);
  };
  input.addEventListener("change", () => attempt(read));
  return h("div", { class: "stack" }, [h("div", { class: "field" }, [h("span", { class: "muted", text: "Take from a file" }), input]), within]);
}
