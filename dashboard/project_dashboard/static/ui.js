// Building blocks. The rules of the app's own interface hold here too
// (bridge/biscuit_bridge/webui_app/static/ui.js): elements are made with
// createElement and textContent only, so text from a pull request or an issue can
// never become markup, and a link is a route of this page or an https address.

/** props: {text, class, id, href, attrs, on}. */
export function h(tag, props = {}, children = []) {
  const el = document.createElement(tag);
  if (props.class) el.className = props.class;
  if (props.id) el.id = props.id;
  if (props.text !== undefined) el.textContent = String(props.text);
  for (const [k, v] of Object.entries(props.attrs || {})) {
    if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const [k, v] of Object.entries(props.on || {})) el.addEventListener(k, v);
  if (props.href !== undefined && safeHref(props.href)) el.setAttribute("href", props.href);
  add(el, children);
  return el;
}

export function safeHref(href) {
  return typeof href === "string" && (href.startsWith("#/") || href.startsWith("https://"));
}

export function add(el, children) {
  for (const kid of [children].flat(3)) {
    if (kid === null || kid === undefined || kid === false || kid === "") continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

const SVG = "http://www.w3.org/2000/svg";
export function s(tag, attrs = {}, children = []) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  add(el, children);
  return el;
}

/** A link that says where it leads when it leaves the page. */
export function link(text, href) {
  if (!safeHref(href)) return h("span", { text });
  return h("a", { text, href, attrs: href.startsWith("#") ? {} : { rel: "noreferrer" } });
}

export const pullLink = (n) => link("#" + n, "#/pulls?open=" + n);
export const titled = (level, text) => h("h" + level, { text });
export const para = (text, cls = "") => h("p", { text, class: cls });

export function card(title, children, cls = "") {
  return h("section", { class: "card " + cls, attrs: { "aria-label": title } }, [titled(2, title), children]);
}

export function rows(items, empty) {
  if (!items.length) return para(empty, "muted");
  return h("ul", { class: "rows" }, items.map((i) => h("li", {}, i)));
}

export function facts(pairs) {
  const shown = pairs.filter(([, v]) => v !== null && v !== undefined && v !== "" && !(Array.isArray(v) && !v.length));
  return h("dl", { class: "facts" }, shown.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", {}, v)]));
}

export function joined(nodes, by = ", ") {
  return nodes.flatMap((n, i) => (i ? [by, n] : [n]));
}

// --- States: a mark, a word and a tone -----------------------------------------

const TONES = {
  ok: ["passing", "pass", "clean", "current", "verified", "ok", "on", "done", "ready", "approved", "yes", "live", "local", "merged", "completed", "permanent", "actionable"],
  bad: ["failing", "fail", "findings", "critical", "high", "unsupported", "conflicts", "changes requested", "CI failing", "merge conflicts", "off", "unavailable"],
  warn: ["warn", "pending", "outdated", "stale", "medium", "approval required", "incomplete", "partial", "cached", "CI awaiting approval", "CI pending", "CI incomplete", "blocked", "leftover", "inferred", "awaiting human review", "needs clarification", "unlinked"],
  info: ["in progress", "running", "draft", "active", "awaiting Claude", "committed", "next", "waiting", "recently merged", "ready for review", "open decision", "planned", "accepted"],
};
const MARKS = { ok: "✓", bad: "✕", warn: "!", info: "•", none: "–" };
const WORDS = {
  approval_required: "approval required", not_scanned: "not scanned", clean: "none known", pass: "pass",
  warn: "needs a look", fail: "fail", unknown: "not known", none: "none", not_configured: "not set up",
  changes_requested: "changes requested", unlinked: "no pull request",
};

export function toneOf(state) {
  const word = WORDS[state] || state;
  for (const [tone, words] of Object.entries(TONES)) {
    if (words.includes(state) || words.includes(word)) return tone;
  }
  return "none";
}

export function wordOf(state) {
  return WORDS[state] || String(state);
}

export function pill(state, text) {
  const tone = toneOf(state);
  return h("span", { class: "pill " + tone }, [
    h("span", { text: MARKS[tone], attrs: { "aria-hidden": "true" } }),
    text || wordOf(state),
  ]);
}

// --- Times ------------------------------------------------------------------------

const DAY = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const TIME = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

export function when(text, clock = true) {
  const at = new Date(text || NaN);
  if (Number.isNaN(at.getTime())) return h("span", { class: "muted", text: "not known" });
  return h("time", { text: DAY.format(at) + (clock ? ", " + TIME.format(at) + " UTC" : ""), attrs: { datetime: text } });
}

export function ago(text, from) {
  const minutes = Math.max(0, Math.round((from - new Date(text)) / 60000));
  if (!Number.isFinite(minutes)) return "at an unknown time";
  if (minutes < 60) return minutes + (minutes === 1 ? " minute ago" : " minutes ago");
  const hours = Math.round(minutes / 60);
  if (hours < 48) return hours + (hours === 1 ? " hour ago" : " hours ago");
  return Math.round(hours / 24) + " days ago";
}

export function plural(n, one, many = one + "s") {
  return n + " " + (n === 1 ? one : many);
}

export function tally(list, key) {
  const result = {};
  for (const item of list) result[key(item)] = (result[key(item)] || 0) + 1;
  return result;
}
