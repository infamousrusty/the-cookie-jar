// One list of records for every section: search, filters, dates, sorting, and a panel
// of details under each row. A table where there is room; the same table as one block
// for each record where there is not. Roles are given in full, because a table that CSS
// lays out as blocks is no table to a screen reader without them.

import { h, link, para, pill, when } from "./ui.js";
import { announce, readRoute, writeQuery } from "./route.js";
import { sourceOf } from "./store.js";

const COLLATE = new Intl.Collator("en-GB", { numeric: true, sensitivity: "base" });

/**
 * options: {name, rows, id(row), columns, filters, date(row), dateLabel, text(row),
 *           detail(row), empty, sort}
 * column:  {key, label, value(row), cell(row)}
 * filter:  {key, label, of(row) -> text or list, order}
 */
export function recordList(options) {
  const { query } = readRoute();
  const { columns, rows: all, id } = options;
  const filters = (options.filters || []).filter((f) => new Set(all.flatMap((r) => f.of(r))).size > 1);
  const body = h("tbody", { attrs: { role: "rowgroup" } });
  const summary = para("", "muted small");
  const heads = {};
  const inputs = {};

  const changed = () => {
    for (const [key, input] of Object.entries(inputs)) query.set(key, input.value);
    query.delete("open");
    writeQuery(query);
    draw();
    announce(summary.textContent);
  };

  function control(key, label, input, cls = "") {
    inputs[key] = input;
    input.value = query.get(key) || "";
    input.addEventListener(input.type === "search" ? "input" : "change", changed);
    return h("label", { class: "field " + cls }, [label, input]);
  }

  const choice = (entries) => h("select", {}, entries.map(([v, t]) => h("option", { text: t, attrs: { value: v } })));
  const search = control("q", "Search in " + options.name, h("input", { attrs: { type: "search", autocomplete: "off", maxlength: 100 } }), "wide");
  const controls = h("div", { class: "controls", attrs: { role: "group", "aria-label": "Filter " + options.name } }, [
    filters.map((f) => {
      const found = [...new Set(all.flatMap((r) => f.of(r)))].filter(Boolean);
      const rank = (v) => ((f.order || []).indexOf(v) + 1 || 99);
      found.sort((a, b) => rank(a) - rank(b) || COLLATE.compare(a, b));
      return control(f.key, f.label, choice([["", "Any"], ...found.map((v) => [v, f.word ? f.word(v) : v])]));
    }),
    options.date
      ? [
          control("from", (options.dateLabel || "Active") + " from", h("input", { attrs: { type: "date" } })),
          control("to", (options.dateLabel || "Active") + " to", h("input", { attrs: { type: "date" } })),
        ]
      : null,
    control(
      "sort",
      "Sort by",
      choice([["", "Default order"], ...columns.flatMap((c) => [[c.key, c.label + ", ascending"], ["-" + c.key, c.label + ", descending"]])]),
      "sort-field",
    ),
    h("button", {
      class: "btn", text: "Clear filters", attrs: { type: "button" },
      on: { click: () => { for (const i of Object.values(inputs)) i.value = ""; changed(); } },
    }),
  ]);

  // On a phone the filters would push the records off the screen. They start folded
  // there, unless the address already sets one.
  const inUse = Object.keys(inputs).some((k) => k !== "q" && query.get(k));
  const folded = h("details", { class: "filters", attrs: { open: inUse || matchMedia("(min-width: 60rem)").matches } }, [
    h("summary", { text: "Filters and order" }), controls,
  ]);

  function matches(row) {
    const wanted = (query.get("q") || "").toLowerCase().split(/\s+/).filter(Boolean);
    const text = options.text(row).toLowerCase();
    if (!wanted.every((w) => text.includes(w))) return false;
    for (const f of filters) {
      const value = query.get(f.key);
      if (value && ![f.of(row)].flat().includes(value)) return false;
    }
    if (options.date) {
      const day = (options.date(row) || "").slice(0, 10);
      if (query.get("from") && day < query.get("from")) return false;
      if (query.get("to") && (!day || day > query.get("to"))) return false;
    }
    return true;
  }

  function sorted(list) {
    const key = query.get("sort") || "";
    const column = columns.find((c) => c.key === key.replace(/^-/, ""));
    if (!column) return list;
    const sign = key.startsWith("-") ? -1 : 1;
    // Records without a value stay at the end, whichever way the rest is sorted.
    return [...list].sort((a, b) => {
      const [x, y] = [String(column.value(a) ?? ""), String(column.value(b) ?? "")];
      if (!x || !y) return (x ? 0 : 1) - (y ? 0 : 1);
      return sign * COLLATE.compare(x, y);
    });
  }

  function draw() {
    const open = query.get("open");
    const wanted = all.find((r) => String(id(r)) === open);
    const shown = sorted(all.filter((r) => r === wanted || matches(r)));
    summary.textContent = shown.length === all.length
      ? `All ${all.length} ${options.name} shown.`
      : `${shown.length} of ${all.length} ${options.name} shown.`;
    body.replaceChildren(...shown.flatMap((r) => drawRow(r, r === wanted)));
    if (!shown.length) {
      body.append(h("tr", { attrs: { role: "row" } }, h("td", { attrs: { role: "cell", colspan: columns.length } },
        all.length ? "Nothing fits these filters. Clear one, or search for less." : options.empty)));
    }
    const sort = query.get("sort") || "";
    for (const c of columns) {
      const state = sort === c.key ? "ascending" : sort === "-" + c.key ? "descending" : null;
      if (state) heads[c.key].setAttribute("aria-sort", state);
      else heads[c.key].removeAttribute("aria-sort");
      heads[c.key].querySelector("span").textContent = state === "ascending" ? " ▲" : state === "descending" ? " ▼" : "";
    }
  }

  function drawRow(row, isOpen) {
    const panelId = "detail-" + options.name.replace(/\W/g, "-") + "-" + String(id(row)).replace(/[^\w-]/g, "_");
    const cell = h("td", { attrs: { role: "cell", colspan: columns.length } });
    const panel = h("tr", { class: "detail-row", id: panelId, attrs: { role: "row", hidden: !isOpen } }, cell);
    const fill = () => { if (!cell.firstChild) cell.append(h("div", { class: "detail" }, [options.detail(row), originLine(row)])); };
    if (isOpen) fill();
    const button = h("button", {
      class: "open-row", text: columns[0].value(row),
      attrs: { type: "button", "aria-expanded": String(isOpen), "aria-controls": panelId },
      on: {
        click: () => {
          const now = button.getAttribute("aria-expanded") !== "true";
          fill();
          button.setAttribute("aria-expanded", String(now));
          panel.hidden = !now;
          if (now) query.set("open", id(row));
          else query.delete("open");
          writeQuery(query);
        },
      },
    });
    if (isOpen) button.dataset.wanted = "yes";
    const main = h("tr", { attrs: { role: "row" } }, columns.map((c, i) => {
      const content = i ? (c.cell ? c.cell(row) : c.value(row)) : [button, c.cell ? c.cell(row) : null];
      const empty = i > 0 && (content === "" || content === null || content === undefined);
      return h("td", { class: empty ? "empty-cell" : "", attrs: { role: "cell", "data-label": c.label } }, empty ? "" : content);
    }));
    return [main, panel];
  }

  const table = h("table", { class: "records", attrs: { role: "table", "aria-label": options.name } }, [
    h("thead", { attrs: { role: "rowgroup" } }, h("tr", { attrs: { role: "row" } }, columns.map((c) => {
      const button = h("button", {
        text: c.label, attrs: { type: "button" },
        on: {
          click: () => {
            inputs.sort.value = query.get("sort") === c.key ? "-" + c.key : c.key;
            changed();
          },
        },
      }, h("span", { attrs: { "aria-hidden": "true" } }));
      heads[c.key] = h("th", { attrs: { role: "columnheader", scope: "col" } }, button);
      return heads[c.key];
    }))),
    body,
  ]);
  draw();
  return h("section", { class: "card", attrs: { "aria-label": options.name } }, h("div", { class: "records-box" }, [search, folded, summary, table]));
}

/** Where a record is from, how it was read and when: under every one of them. */
export function originLine(row) {
  if (!row.origin) return null;
  const source = sourceOf(row.origin.source);
  return h("div", { class: "origin line" }, [
    row.origin.url ? link(row.origin.url.includes("/blob/") ? "Open the file" : "Open at GitHub", row.origin.url) : null,
    h("span", { text: "Source: " + (source ? source.name : row.origin.source) }),
    source ? pill(source.freshness) : null,
    source && source.retrieved_at ? h("span", {}, ["read ", when(source.retrieved_at)]) : null,
    row.origin.updated_at ? h("span", {}, ["changed ", when(row.origin.updated_at)]) : null,
    pill(row.origin.verification),
  ]);
}
