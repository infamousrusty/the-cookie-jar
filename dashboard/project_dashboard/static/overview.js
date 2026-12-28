// The first page: what is next, whether anything is wrong, and where the numbers lead.

import { ago, card, facts, h, joined, link, para, pill, plural, pullLink, rows, s, tally, titled, when } from "./ui.js";
import { originLine } from "./list.js";
import { store } from "./store.js";

const isOpen = (p) => p.state === "open";

function tile(label, value, note, href, state) {
  return h("a", { class: "tile", href }, [
    h("span", { class: "tile-label", text: label }),
    h("span", { class: "tile-value", text: value }),
    h("span", { class: "tile-note" }, state ? pill(state, note) : h("span", { class: "muted", text: note })),
  ]);
}

export function overviewView() {
  const d = store().data;
  const p = d.project;
  const newest = d.commits[0];
  const release = d.releases.find((r) => !r.draft);
  const opened = d.pulls.filter(isOpen);
  const mine = d.tasks.filter((t) => t.owner === "me" && t.status !== "completed");
  const claudes = d.tasks.filter((t) => t.owner === "claude" && t.status !== "completed");
  const results = tally(d.health, (c) => c.result);
  const shipped = d.dependencies.filter((x) => x.shipped && x.ecosystem === "PyPI" && x.resolved);
  const behind = d.dependencies.filter((x) => x.update === "outdated");
  const found = tally(d.findings.filter((f) => f.status !== "accepted"), (f) => f.severity);
  const next = d.steps.find((x) => !x.done && !x.waiting_for.length);
  const waiting = d.steps.filter((x) => !x.done && x.waiting_for.length);
  const trunk = p.ci[p.trunk];
  const scans = tally(shipped, (x) => x.scan);

  return [
    h("div", {}, [titled(1, "Overview"), para(p.description, "muted")]),
    card("Next step", next
      ? [
          h("p", {}, h("strong", { text: next.title })),
          para(next.todo),
          h("p", { class: "line" }, [next.pull ? pullLink(next.pull) : null, link("Order of work", p.order_url)]),
        ]
      : para(p.order_problem || "The order of work has no open step.", "muted"), "next"),
    h("div", { class: "tiles" }, [
      tile("Pull requests open", opened.length, plural(opened.filter((x) => x.draft).length, "draft"), "#/pulls?group=open"),
      tile("Waiting for you", mine.filter((t) => t.readiness === "actionable").length, `of ${plural(mine.length, "task")}`, "#/me"),
      tile("For Claude", claudes.filter((t) => t.readiness === "actionable").length, `of ${plural(claudes.length, "task")}`, "#/claude"),
      tile("Issues open", d.issues.filter(isOpen).length, plural(d.issues.filter((i) => !isOpen(i)).length, "closed", "closed"), "#/issues"),
      tile(`Checks on ${p.trunk}`, trunk.passed, trunk.state === "passing" ? "passed" : `${trunk.failed} failed, ${trunk.pending} pending`, "#/ci", trunk.state),
      tile("Packages that ship", shipped.length, scans.clean === shipped.length ? "none in an advisory" : `${scans.clean || 0} looked up clean`, "#/dependencies?shipped=yes", scans.clean === shipped.length ? "ok" : scans.findings ? "fail" : "unknown"),
      tile("Newer version out", behind.length, `of ${plural(d.dependencies.length, "dependency", "dependencies")}`, "#/dependencies?update=outdated"),
      tile("Findings", d.findings.length, `${found.high || 0} high, ${found.medium || 0} medium`, "#/security", found.critical || found.high ? "fail" : null),
    ]),
    h("div", { class: "grid two" }, [
      h("div", { class: "stack" }, [
      card("Where the project is", facts([
        ["Published", release ? [link(release.tag, release.origin.url), " ", when(release.published_at)] : "nothing yet"],
        ["In preparation", p.next_release || "not named"],
        ["Development branch", [h("code", { text: p.trunk }), " ", newest ? [when(newest.at)] : null]],
        ["Newest commit", newest ? link(newest.title, newest.origin.url) : "not known"],
        ["Release branch", [h("code", { text: p.release_branch }), notPromoted(d)]],
        ["Pull requests", `${opened.length} open, ${d.pulls.filter((x) => x.state === "merged").length} merged, ${d.pulls.filter((x) => x.state === "closed").length} closed without merging`],
        ["Licence", p.licence],
        ["Repository", [link(p.repository, p.url), ` (${p.visibility})`]],
      ])),
      card("Waiting for something else", rows(waiting.map((w) => [
        h("div", { class: "line" }, [h("strong", { text: w.title }), w.pull ? pullLink(w.pull) : null]),
        para("After: " + w.waiting_for.map((x) => (d.steps.find((y) => y.id === x) || { title: x }).title).join("; "), "small muted"),
      ]), "Nothing in the order of work waits for another step.")),
      ]),
      h("div", { class: "stack" }, [
      card("Health checks", [
        para(`${results.pass || 0} pass, ${results.warn || 0} need a look, ${results.fail || 0} fail, ${results.unknown || 0} not known. There is no overall mark: these are unlike things, and one failure can matter more than nine passes.`, "small muted"),
        rows(d.health.map((c) => [
          h("div", { class: "line" }, [pill(c.result), link(c.label, c.link)]),
          h("details", {}, [h("summary", { text: c.evidence }), para(c.rule, "small muted"), originLine(c)]),
        ]), "No check could be made."),
      ]),
      card("Recent activity", [
        activityChart(d),
        rows(d.commits.slice(0, 6).map((c) => [
          link(c.title, c.origin.url),
          h("span", { class: "small muted" }, [c.author, ", ", when(c.at)]),
        ]), "No commit could be read."),
        link("All branches and commits", "#/branches"),
      ]),
      ]),
    ]),
  ];
}

function notPromoted(d) {
  const trunk = d.branches.find((b) => b.role === "trunk");
  if (!trunk || trunk.ahead === null) return ", distance not known";
  return trunk.ahead ? `, ${plural(trunk.ahead, "commit")} behind ${trunk.name}` : `, level with ${trunk.name}`;
}

/** Commits a day for two weeks. The same numbers stand in a table below the bars. */
export function activityChart(d) {
  if (!d.commits.length) return null;
  const end = new Date(d.generated_at.slice(0, 10));
  const days = [...Array(14)].map((_, i) => new Date(end - (13 - i) * 86400000).toISOString().slice(0, 10));
  const count = tally(d.commits, (c) => c.at.slice(0, 10));
  const values = days.map((day) => count[day] || 0);
  const top = Math.max(...values, 1);
  const total = values.reduce((a, b) => a + b, 0);
  const label = `${plural(total, "commit")} on ${d.project.trunk} in 14 days, at most ${top} in one`;
  return h("div", {}, [
    para(label + ".", "small"),
    s("svg", { class: "chart", viewBox: "0 0 420 120", role: "img", "aria-label": label }, [
      s("line", { class: "axis", x1: 0, x2: 420, y1: 100.5, y2: 100.5 }),
      values.map((v, i) => {
        const tall = Math.round((v / top) * 78);
        const x = i * 30 + 5;
        return s("g", {}, [
          s("title", {}, `${days[i]}: ${plural(v, "commit")}`),
          s("rect", { x, y: 0, width: 20, height: 100, fill: "transparent" }),
          v ? s("rect", { class: "bar", x, y: 100 - tall, width: 20, height: tall, rx: 3 }) : null,
          v ? s("text", { class: "value", x: x + 10, y: 96 - tall }, v) : null,
          s("text", { x: x + 10, y: 115 }, String(Number(days[i].slice(8)))),
        ]);
      }),
    ]),
    h("details", { class: "small" }, [
      h("summary", { text: "The same as text" }),
      h("ul", {}, days.map((day, i) => h("li", {}, [when(day, false), ": " + values[i]]))),
    ]),
  ]);
}

export function sourcesView() {
  const d = store().data;
  const now = Date.parse(d.generated_at);
  return [
    h("div", {}, [titled(1, "Sources"), para("What the dashboard read, how, and what it could not. Everything on the other pages is only as good as this list.", "muted")]),
    card("Read for this snapshot", rows(d.sources.map((x) => [
      h("div", { class: "line" }, [
        pill(x.status), h("strong", { text: x.name }), pill(x.freshness === "none" ? "unknown" : x.freshness, x.freshness === "none" ? "no data" : x.freshness),
      ]),
      para(x.detail),
      h("div", { class: "line small muted" }, [
        x.method, x.retrieved_at ? h("span", {}, ["read ", when(x.retrieved_at), ` (${ago(x.retrieved_at, now)} at the time)`]) : null,
        x.url ? link("Open the source", x.url) : null,
      ]),
    ]), "No source was read.")),
    card("What the words mean", facts([
      ["live", "The source answered while the snapshot was made."],
      ["cached", "The source could not be reached. This is its last answer, with its time."],
      ["local", "Read from the clone that the dashboard runs in."],
      ["verified", "The source says it."],
      ["inferred", "A rule of the dashboard concludes it. The rule is in the documentation."],
      ["not known", "Nobody could be asked. It is never counted as good."],
    ])),
    card("This snapshot", facts([
      ["Made", when(d.generated_at)],
      ["From commit", h("code", { text: d.collector_commit.slice(0, 12) })],
      ["Counts as old after", plural(d.thresholds.stale_data_hours, "hour")],
      ["A pull request is stale after", plural(d.thresholds.stale_pull_days, "day")],
      ["A branch is stale after", plural(d.thresholds.stale_branch_days, "day")],
      ["A failure recurs from", plural(d.thresholds.recurring_failures, "run")],
    ])),
  ];
}

/** One search over every kind of record. */
export function searchView(query) {
  const d = store().data;
  const text = (query.get("q") || "").trim();
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  const kinds = [
    ["Pull requests", d.pulls, (x) => `#${x.number} ${x.title} ${x.source_branch} ${x.labels.join(" ")}`, (x) => "#/pulls?open=" + x.number],
    ["Issues", d.issues, (x) => `#${x.number} ${x.title} ${x.labels.join(" ")}`, (x) => "#/issues?open=" + x.number],
    ["Tasks for you", d.tasks.filter((t) => t.owner === "me"), (x) => `${x.title} ${x.id} ${x.description}`, (x) => "#/me?open=" + x.id],
    ["Tasks for Claude", d.tasks.filter((t) => t.owner === "claude"), (x) => `${x.title} ${x.id} ${x.description}`, (x) => "#/claude?open=" + x.id],
    ["Dependencies", d.dependencies, (x) => `${x.name} ${x.resolved} ${x.usage} ${x.parents.join(" ")}`, (x) => "#/dependencies?open=" + encodeURIComponent(x.id)],
    ["Findings", d.findings, (x) => `${x.title} ${x.evidence} ${x.component}`, (x) => "#/security?open=" + x.id],
    ["Roadmap", d.roadmap, (x) => `${x.title} ${x.detail}`, (x) => "#/roadmap?open=" + x.id],
    ["Workflows", d.workflows, (x) => `${x.name} ${x.path} ${x.jobs.join(" ")}`, (x) => "#/ci?open=" + encodeURIComponent(x.path)],
    ["Branches", d.branches, (x) => `${x.name} ${x.last_message}`, (x) => "#/branches?open=" + encodeURIComponent(x.name)],
    ["Commits", d.commits, (x) => `${x.title} ${x.sha} ${x.author}`, (x) => x.origin.url],
  ];
  const hits = words.length
    ? kinds.map(([name, list, of, href]) => [name, list.filter((x) => words.every((w) => of(x).toLowerCase().includes(w))), href]).filter(([, list]) => list.length)
    : [];
  const total = hits.reduce((n, [, list]) => n + list.length, 0);
  return [
    h("div", {}, [
      titled(1, "Search"),
      para(words.length ? `${plural(total, "record")} for “${text}”.` : "Type a word, a number or a name in the box at the top."),
    ]),
    hits.map(([name, list, href]) => card(`${name} (${list.length})`, [
      rows(list.slice(0, 12).map((x) => link(x.name || (x.number ? `#${x.number} ` : "") + x.title, href(x))), ""),
      list.length > 12 ? para(`And ${list.length - 12} more. Add a word to narrow it down.`, "small muted") : null,
    ])),
    words.length && !total ? card("Nothing found", para("No record holds all of these words. Try one of them alone.")) : null,
  ];
}
