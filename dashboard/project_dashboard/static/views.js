// The sections that are lists of records.

import { card, facts, h, joined, link, para, pill, plural, pullLink, rows, tally, titled, when, wordOf } from "./ui.js";
import { recordList } from "./list.js";
import { activityChart } from "./overview.js";
import { store } from "./store.js";

const head = (title, lead) => h("div", {}, [titled(1, title), para(lead, "muted")]);
const code = (text) => h("code", { text });
const PRIORITY = ["critical", "high", "medium", "low"];
const rankOf = (list, value) => String(list.indexOf(value) + 1 || 9);

function related(text) {
  const number = /^#(\d+)$/.exec(text);
  if (!number) return h("span", { text });
  const d = store().data;
  return d.issues.some((i) => i.number === Number(number[1])) ? link(text, "#/issues?open=" + number[1]) : pullLink(number[1]);
}

// --- In progress ---------------------------------------------------------------------

export function workView() {
  const d = store().data;
  return [
    head("In progress", "What is being worked on now. “Confirmed” means that a source shows the work itself; the rest is what a document or a branch suggests."),
    recordList({
      name: "work items", rows: d.work, id: (r) => r.id,
      text: (r) => [r.title, r.owner, r.branch, r.status, r.next_action].join(" "),
      date: (r) => r.last_activity,
      empty: "Nothing is in progress.",
      columns: [
        { key: "title", label: "Work", value: (r) => (r.pull ? `#${r.pull} ` : "") + r.title },
        { key: "status", label: "Status", value: (r) => r.status, cell: (r) => pill(r.status) },
        { key: "confirmed", label: "Evidence", value: (r) => (r.confirmed ? "confirmed" : "inferred"), cell: (r) => pill(r.confirmed ? "verified" : "inferred", r.confirmed ? "confirmed" : "inferred") },
        { key: "owner", label: "Owner", value: (r) => r.owner },
        { key: "ci", label: "Checks", value: (r) => r.ci, cell: (r) => (r.ci ? pill(r.ci) : "") },
        { key: "at", label: "Last activity", value: (r) => r.last_activity, cell: (r) => (r.last_activity ? when(r.last_activity) : "") },
      ],
      filters: [
        { key: "status", label: "Status", of: (r) => r.status },
        { key: "evidence", label: "Evidence", of: (r) => (r.confirmed ? "confirmed" : "inferred") },
        { key: "owner", label: "Owner", of: (r) => r.owner },
      ],
      detail: (r) => facts([
        ["Why it is listed", r.basis],
        ["Next expected action", r.next_action || "None is known."],
        ["Has to wait for", r.prerequisites.length ? h("ul", {}, r.prerequisites.map((x) => h("li", { text: x }))) : "Nothing that is known."],
        ["Blockers", r.blockers.length ? r.blockers.join(" ") : "None is known."],
        ["Branch", r.branch ? code(r.branch) : ""],
        ["Pull request", r.pull ? pullLink(r.pull) : ""],
      ]),
    }),
  ];
}

// --- The two queues -------------------------------------------------------------------

export function tasksView(owner) {
  const d = store().data;
  const mine = owner === "me";
  const list = d.tasks.filter((t) => t.owner === owner);
  const ready = tally(list, (t) => t.readiness);
  return [
    head(mine ? "To do: me" : "To do: Claude", mine
      ? "Decisions, approvals, settings, sign-offs and tests on a device: what needs you and cannot be done for you."
      : "Everything that can be done in the repository without you. It is here however hard it is."),
    h("div", { class: "pills" }, [
      pill("actionable", `${ready.actionable || 0} can be done now`),
      pill("waiting", `${ready.waiting || 0} wait for something`),
      pill("needs clarification", `${ready["needs clarification"] || 0} need a decision or a closer look first`),
    ]),
    recordList({
      name: "tasks", rows: list, id: (r) => r.id,
      text: (r) => [r.id, r.title, r.description, r.reason, r.next_action].join(" "),
      date: (r) => r.origin.updated_at,
      dateLabel: "Source changed",
      empty: "There is nothing to do.",
      columns: [
        { key: "title", label: "Task", value: (r) => r.title },
        { key: "priority", label: "Priority", value: (r) => rankOf(PRIORITY, r.priority), cell: (r) => pill(r.priority) },
        { key: "status", label: "Status", value: (r) => r.status, cell: (r) => pill(r.status) },
        { key: "readiness", label: "Can it start?", value: (r) => r.readiness, cell: (r) => pill(r.readiness, { actionable: "now", waiting: "waits", "needs clarification": "unclear" }[r.readiness]) },
        { key: "next", label: "Next action", value: (r) => r.next_action, cell: (r) => h("span", { class: "small", text: r.next_action.length > 160 ? r.next_action.slice(0, 157) + "…" : r.next_action }) },
      ],
      filters: [
        { key: "priority", label: "Priority", of: (r) => r.priority, order: PRIORITY },
        { key: "status", label: "Status", of: (r) => r.status },
        { key: "readiness", label: "Can it start?", of: (r) => r.readiness },
        { key: "from", label: "Comes from", of: (r) => r.id.split("-")[0], word: (v) => ({ ORDER: "Order of work", ROAD: "Roadmap", FIND: "Findings", PR: "Pull requests", ISSUE: "Issues", HARDWARE: "Device tests", ASK: "Questions" }[v] || v) },
      ].map((f) => (f.key === "from" ? { ...f, key: "source" } : f)),
      detail: (r) => facts([
        ["What", r.description],
        ["Why", r.reason],
        ["Next action", r.next_action],
        ["Done when", [r.acceptance, r.acceptance_stated ? "" : h("span", { class: "muted small", text: " (The source states no criteria. These are the dashboard's.)" })]],
        ["Priority", `${r.priority}. ${r.priority_reason}`],
        ["Depends on", r.depends_on.map((x) => {
          const other = d.tasks.find((t) => t.id === x);
          return h("div", {}, other ? link(other.title, `#/${other.owner}?open=${x}`) : related(x));
        })],
        ["Related", joined(r.related.map(related))],
        ["Reference", code(r.id)],
      ]),
    }),
  ];
}

// --- Pull requests ---------------------------------------------------------------------

const PULL_GROUPS = ["open", "draft", "ready for review", "awaiting human review", "awaiting Claude", "approved", "changes requested", "CI failing", "CI pending", "CI awaiting approval", "CI incomplete", "merge conflicts", "stale", "recently merged", "merged", "closed without merging"];

export function pullsView() {
  const d = store().data;
  const urgent = d.pulls.filter((p) => p.attention);
  const count = tally(d.pulls.flatMap((p) => p.groups), (g) => g);
  return [
    head("Pull requests", "Every pull request of the repository, by what has to happen next."),
    card("Need attention", rows(urgent.map((p) => [
      h("div", { class: "line" }, [pullLink(p.number), h("strong", { text: p.title })]),
      para(p.attention + "."),
      h("ul", {}, p.actions.map((a) => h("li", { text: a }))),
    ]), "No open pull request is stuck or waits for you.")),
    h("nav", { class: "pills", attrs: { "aria-label": "Pull requests by group" } }, PULL_GROUPS.map((g) =>
      link(`${g} (${count[g] || 0})`, "#/pulls?group=" + encodeURIComponent(g)))),
    recordList({
      name: "pull requests", rows: d.pulls, id: (r) => r.number,
      text: (r) => [`#${r.number}`, r.title, r.author, r.source_branch, r.labels.join(" "), r.components.join(" ")].join(" "),
      date: (r) => r.updated_at,
      empty: "There is no pull request, or they could not be read.",
      columns: [
        { key: "number", label: "Pull request", value: (r) => `#${r.number} ${r.title}` },
        { key: "groups", label: "Groups", value: (r) => r.groups.join(" "), cell: (r) => h("span", { class: "pills" }, r.groups.filter((g) => g !== "open" && !(g === "merged" && r.groups.length > 1)).map((g) => pill(g))) },
        { key: "ci", label: "Checks", value: (r) => (r.state === "open" ? r.ci.state : ""), cell: (r) => (r.state === "open" ? pill(r.ci.state) : "") },
        { key: "author", label: "Author", value: (r) => r.author },
        { key: "at", label: "Last activity", value: (r) => r.updated_at, cell: (r) => when(r.updated_at) },
      ],
      filters: [
        { key: "group", label: "Group", of: (r) => r.groups, order: PULL_GROUPS },
        { key: "author", label: "Author", of: (r) => r.author },
        { key: "label", label: "Label", of: (r) => r.labels },
      ],
      detail: (r) => [
        r.summary ? para(r.summary) : null,
        r.actions.length ? h("div", {}, [titled(3, "Outstanding"), h("ul", {}, r.actions.map((a) => h("li", { text: a })))]) : null,
        facts([
          ["Branches", [code(r.source_branch), " into ", code(r.target_branch)]],
          ["Opened", when(r.created_at)],
          [r.state === "merged" ? "Merged" : "Closed", r.ended_at ? when(r.ended_at) : ""],
          ["Review", r.state === "open" ? wordOf(r.review) : "Not read for a pull request that has ended."],
          ["Can be merged", r.state === "open" ? wordOf(r.mergeable) : ""],
          ["Checks", r.state === "open" ? ciText(r.ci) : ""],
          ["Failed", r.ci.failing.map((c) => h("div", {}, link(c.name, c.url)))],
          ["Labels", r.labels.join(", ") || "none"],
          ["Closes", joined(r.issues.map((n) => related("#" + n)))],
          ["Components", r.components.join(", ")],
          ["Files", r.files.length ? h("details", {}, [h("summary", { text: plural(r.file_count ?? r.files.length, "file") }), h("ul", {}, r.files.map((f) => h("li", {}, code(f))))]) : ""],
        ]),
      ],
    }),
  ];
}

function ciText(ci) {
  const text = `${ci.passed} passed or skipped, ${ci.failed} failed, ${ci.pending} running`;
  if (ci.state === "unknown") return "Not known: they could not be read.";
  if (ci.state === "none") return "No check has run.";
  if (ci.state === "approval_required") return "Their run waits for approval. No result yet.";
  return ci.missing_required.length ? `${text}. Required, but not reported: ${ci.missing_required.join(", ")}.` : text + ". Every required check has reported.";
}

// --- Issues --------------------------------------------------------------------------------

const ISSUE_GROUPS = ["open", "in progress", "blocked", "needs investigation", "awaiting human input", "ready for implementation", "bug", "feature request", "enhancement", "documentation", "security", "technical debt", "tracker", "closed"];

export function issuesView() {
  const d = store().data;
  const count = tally(d.issues.flatMap((i) => i.groups), (g) => g);
  return [
    head("Issues", "The groups come from labels and from linked pull requests. The dashboard never changes or closes an issue."),
    h("nav", { class: "pills", attrs: { "aria-label": "Issues by group" } }, ISSUE_GROUPS.map((g) => link(`${g} (${count[g] || 0})`, "#/issues?group=" + encodeURIComponent(g)))),
    recordList({
      name: "issues", rows: d.issues, id: (r) => r.number,
      text: (r) => [`#${r.number}`, r.title, r.author, r.labels.join(" "), r.notes.join(" ")].join(" "),
      date: (r) => r.updated_at,
      empty: "There is no issue, or they could not be read.",
      columns: [
        { key: "number", label: "Issue", value: (r) => `#${r.number} ${r.title}` },
        { key: "groups", label: "Groups", value: (r) => r.groups.join(" "), cell: (r) => h("span", { class: "pills" }, r.groups.map((g) => pill(g))) },
        { key: "priority", label: "Priority", value: (r) => r.priority },
        { key: "owner", label: "Owner", value: (r) => r.assignees.join(", ") || "nobody" },
        { key: "at", label: "Last activity", value: (r) => r.updated_at, cell: (r) => when(r.updated_at) },
      ],
      filters: [
        { key: "group", label: "Group", of: (r) => r.groups, order: ISSUE_GROUPS },
        { key: "priority", label: "Priority", of: (r) => r.priority, order: PRIORITY },
        { key: "owner", label: "Owner", of: (r) => (r.assignees.length ? r.assignees : ["nobody"]) },
      ],
      detail: (r) => [
        r.notes.length ? h("ul", {}, r.notes.map((n) => h("li", { text: n }))) : para("Nothing stands out."),
        facts([
          ["Opened", [when(r.created_at), ` by ${r.author}`]],
          ["Labels", r.labels.join(", ") || "none"],
          ["Pull requests", joined(r.pulls.map(pullLink))],
        ]),
      ],
    }),
  ];
}

// --- Branches and commits ----------------------------------------------------------------------

export function branchesView() {
  const d = store().data;
  return [
    head("Branches and activity", `Work merges into ${d.project.trunk} and is promoted by fast-forward: ${d.project.promotion.join(", then ")}.`),
    recordList({
      name: "branches", rows: d.branches, id: (r) => r.name,
      text: (r) => [r.name, r.last_message, r.last_author, r.note].join(" "),
      date: (r) => r.last_commit_at,
      empty: "The branches could not be read.",
      columns: [
        { key: "name", label: "Branch", value: (r) => r.name },
        { key: "state", label: "State", value: (r) => r.state, cell: (r) => pill(r.state) },
        { key: "ahead", label: "Ahead", value: (r) => r.ahead ?? "", cell: (r) => (r.ahead === null ? "not known" : String(r.ahead)) },
        { key: "behind", label: "Behind", value: (r) => r.behind ?? "", cell: (r) => (r.behind === null ? "not known" : String(r.behind)) },
        { key: "pull", label: "Pull request", value: (r) => r.pull ?? "", cell: (r) => (r.pull ? pullLink(r.pull) : "") },
        { key: "at", label: "Last commit", value: (r) => r.last_commit_at, cell: (r) => when(r.last_commit_at) },
      ],
      filters: [
        { key: "state", label: "State", of: (r) => r.state, word: wordOf },
        { key: "role", label: "Role", of: (r) => r.role },
      ],
      detail: (r) => [
        r.note ? para(r.note) : null,
        facts([
          ["Compared with", r.compared_with ? code(r.compared_with) : "nothing"],
          ["Commits not in it", r.ahead === null ? "not known" : String(r.ahead)],
          ["Newest commit", [r.last_message, " ", code(r.head.slice(0, 10))]],
          ["By", r.last_author],
          ["Role", r.role],
        ]),
      ],
    }),
    h("div", { class: "grid two" }, [
      card("Commits", [activityChart(d), h("details", {}, [
        h("summary", { text: `The newest ${Math.min(60, d.commits.length)} of ${d.commits.length} commits in 90 days` }),
        rows(d.commits.slice(0, 60).map((c) => [
          link(c.title, c.origin.url),
          h("span", { class: "small muted" }, [c.author, ", ", when(c.at), c.on_release_branch === false ? `, not on ${d.project.release_branch} yet` : ""]),
        ]), ""),
      ])]),
      card("Contributors", rows(d.contributors.map((c) => h("div", { class: "line" }, [h("strong", { text: c.name }), plural(c.commits, "commit"), c.automated ? pill("info", "automated") : null])), "They could not be read.")),
    ]),
    card("Local clone", [
      para(`On ${d.working_tree.branch}, with ${plural(d.working_tree.changed_count, "file")} changed and not committed.`),
      d.working_tree.changed_count ? h("details", {}, [h("summary", { text: "The files" }), h("ul", {}, d.working_tree.changed.map((f) => h("li", {}, [code(f.path), ` (${f.state})`])))]) : null,
    ]),
  ];
}

// --- CI ---------------------------------------------------------------------------------------------

export function ciView() {
  const d = store().data;
  return [
    head("CI and quality", "Each workflow and its last 100 runs. A check counts as passed only when GitHub reports it."),
    card("Permanent branches", rows(d.project.promotion.map((name) => {
      const ci = d.project.ci[name];
      return [h("div", { class: "line" }, [code(name), pill(ci.state)]), para(ciText(ci), "small muted")];
    }), "")),
    recordList({
      name: "workflows", rows: d.workflows, id: (r) => r.path,
      text: (r) => [r.name, r.path, r.jobs.join(" "), r.gates.join(" ")].join(" "),
      date: (r) => (r.latest ? r.latest.started_at : ""), dateLabel: "Last run",
      empty: "No workflow file was found.",
      columns: [
        { key: "name", label: "Workflow", value: (r) => r.name },
        { key: "latest", label: "Latest run", value: (r) => (r.latest ? r.latest.state : "never"), cell: (r) => (r.latest ? pill(r.latest.state) : pill("unknown", r.registered === false ? "never run" : "not known")) },
        { key: "trunk", label: "On a permanent branch", value: (r) => (r.latest_trunk ? r.latest_trunk.state : ""), cell: (r) => (r.latest_trunk ? pill(r.latest_trunk.state) : "") },
        { key: "failed", label: "Failed", value: (r) => r.counts.failing || 0, cell: (r) => (r.history.length ? `${r.counts.failing || 0} of ${r.history.length}` : "") },
        { key: "success", label: "Last success", value: (r) => r.last_success_at, cell: (r) => (r.last_success_at ? when(r.last_success_at) : "") },
      ],
      filters: [
        { key: "gate", label: "Gate", of: (r) => r.gates },
        { key: "state", label: "Latest run", of: (r) => (r.latest ? r.latest.state : "never"), word: wordOf },
      ],
      detail: (r) => [
        facts([
          ["Starts on", r.triggers.join(", ")],
          ["Jobs", h("ul", {}, r.jobs.map((j) => h("li", { text: j })))],
          ["Gates", r.gates.join(", ") || "none recognised"],
          ["Runs read", r.history.length ? Object.entries(r.counts).map(([k, v]) => `${v} ${wordOf(k)}`).join(", ") : "none"],
        ]),
        runsOf(r),
      ],
    }),
    card("Failures that came back", rows(d.recurring.map((r) => [
      h("div", { class: "line" }, [
        r.by_design ? pill("info", "by design") : pill(r.passed_since ? "ok" : "fail", r.passed_since ? "passed since" : "still failing"),
        h("strong", { text: `${r.workflow}: ${r.job}` }),
      ]),
      para(`${plural(r.count, "run")} failed at “${r.step}”.`),
      r.by_design ? para(r.by_design, "small muted") : null,
      h("details", {}, [h("summary", { text: "The runs" }), h("ul", {}, r.runs.map((x) => h("li", {}, [link(x.title, x.url), " ", when(x.at)])))]),
    ]), `No job failed at the same step in ${d.thresholds.recurring_failures} of the runs that were read.`)),
    card("Quality gates", [
      para("Which workflow does what, found by the names of its jobs and steps.", "small muted"),
      rows(d.gates.map((g) => h("div", { class: "line" }, [
        g.workflows.length ? pill("ok", "present") : pill("warn", "not found"), h("strong", { text: g.name }), h("span", { class: "muted", text: g.workflows.join(", ") }),
      ])), ""),
    ]),
  ];
}

function runsOf(workflow) {
  if (!workflow.history.length) return para("No run to show.");
  const failed = workflow.history.filter((r) => r.state === "failing").slice(0, 8);
  const line = (r) => [
    h("div", { class: "line" }, [pill(r.state), link(r.title || r.workflow, r.origin.url)]),
    h("span", { class: "small muted" }, [code(r.branch), ", ", r.event, ", ", when(r.started_at), r.pull ? [", ", pullLink(r.pull)] : null]),
    r.failed_jobs.map((j) => h("span", { class: "small" }, ["Failed: ", link(j.job, j.url), `, at “${j.step}”`])),
  ];
  return [
    h("details", {}, [h("summary", { text: "The newest 15 runs" }), rows(workflow.history.slice(0, 15).map(line), "")]),
    failed.length ? h("details", {}, [h("summary", { text: `The newest ${plural(failed.length, "failed run")}` }), rows(failed.map(line), "")]) : null,
  ];
}

// --- Dependencies --------------------------------------------------------------------------------------

const SCAN_WORDS = { clean: "none known", findings: "known vulnerabilities", not_scanned: "not scanned", unavailable: "could not be scanned", stale: "answer is old" };

export function dependenciesView() {
  const d = store().data;
  const list = d.dependencies;
  const scans = tally(list, (x) => x.scan);
  return [
    head("Architecture and dependencies", "Everything that the software, its build and its checks need, from the files that say so."),
    card("What the advisory sources said", [
      rows(Object.entries(SCAN_WORDS).map(([k, words]) => h("div", { class: "line" }, [pill(k === "stale" ? "stale" : k, words), link(plural(scans[k] || 0, "dependency", "dependencies"), "#/dependencies?scan=" + k)])), ""),
      para("“None known” is a dated answer from an advisory source about one exact version. It is no proof that a package is safe. “Not scanned” and “could not be scanned” say nothing either way.", "small muted"),
      store().saved ? null : h("p", {}, h("a", { text: "Download the SBOM (CycloneDX 1.6)", attrs: { href: "api/sbom", download: true } })),
    ]),
    recordList({
      name: "dependencies", rows: list, id: (r) => r.id,
      text: (r) => [r.name, r.ecosystem, r.category, r.resolved, r.declared, r.usage, r.licence, r.parents.join(" "), r.vulnerabilities.map((v) => v.id + " " + v.aliases.join(" ")).join(" ")].join(" "),
      empty: "No manifest was found.",
      columns: [
        { key: "name", label: "Dependency", value: (r) => r.name, cell: (r) => h("span", { class: "where", text: r.parents.length > 1 && r.ecosystem !== "PyPI" ? plural(r.parents.length, "file") : r.id.split("@").slice(1).join("@") || r.parents[0] }) },
        { key: "version", label: "Version", value: (r) => r.resolved || r.declared },
        { key: "latest", label: "Newest", value: (r) => r.latest, cell: (r) => r.latest || "not known" },
        { key: "update", label: "Update", value: (r) => r.update, cell: (r) => pill(r.update) },
        { key: "scan", label: "Vulnerabilities", value: (r) => r.scan, cell: (r) => pill(r.scan, r.scan === "findings" ? String(r.vulnerabilities.length) : SCAN_WORDS[r.scan]) },
        { key: "category", label: "Category", value: (r) => r.category },
      ],
      filters: [
        { key: "category", label: "Category", of: (r) => r.category },
        { key: "kind", label: "Kind", of: (r) => r.ecosystem },
        { key: "direct", label: "Direct or not", of: (r) => (r.direct ? "direct" : "transitive") },
        { key: "shipped", label: "Ships to users", of: (r) => (r.shipped ? "yes" : "no") },
        { key: "update", label: "Update", of: (r) => r.update, word: wordOf },
        { key: "scan", label: "Vulnerabilities", of: (r) => r.scan, word: (v) => SCAN_WORDS[v] },
      ],
      detail: (r) => [
        r.notes.map((n) => para(n)),
        facts([
          ["Used for", [r.usage || "not stated", r.usage_source === "PyPI" ? h("span", { class: "muted small", text: " (its own summary on PyPI)" }) : ""]],
          ["Declared", r.declared],
          ["Resolved", r.resolved || "Not fixed in the repository."],
          ["Newest", r.latest ? [r.latest, r.latest_released_at ? [", ", when(r.latest_released_at, false)] : ""] : "Not known: the source could not be asked, or there is none for this kind."],
          ["Asked for by", joined(r.parents.map(code))],
          ["Direct or transitive", r.direct ? "direct" : "transitive"],
          ["Pinned by", r.pinned],
          ["Licence", r.licence || "not known"],
          ["Maintenance", r.maintenance === "unknown" ? "not known" : r.maintenance],
          ["Compatibility", r.compatibility || "Nothing stated."],
          ["Advisories", [pill(r.scan, SCAN_WORDS[r.scan]), " ", r.scan_detail]],
        ]),
        r.vulnerabilities.length ? rows(r.vulnerabilities.map((v) => [
          h("div", { class: "line" }, [pill(v.severity), link(v.id, v.url), v.aliases.join(", ")]),
          para(v.summary),
          para(`CVSS: ${v.cvss}. Corrected in: ${v.fixed_in.join(", ") || "no version named"}.`, "small muted"),
        ]), "") : null,
      ],
    }),
    h("div", { class: "grid two" }, [
      card("Who needs what", [
        para("Each file, the packages it names, and what those bring with them. Only a lock can say the latter; the others stop at what they name.", "small muted"),
        tree(list),
      ]),
      card("Single points of failure", rows(d.single_points.map((x) => [link(x.name, x.url), para(x.why, "small")]), "None is known.")),
    ]),
    h("div", { class: "grid two" }, [
      card("Asked for more than once", rows(d.overlaps.map((o) => [
        h("div", { class: "line" }, [pill(o.agree ? "ok" : "fail", o.agree ? "they agree" : "conflict"), h("strong", { text: o.name })]),
        para(o.note, "small"),
        h("ul", { class: "small" }, o.asked.map((a) => h("li", {}, [link(a.file, a.by), ": " + a.version]))),
      ]), "No package is asked for by two files.")),
      card("Licences of what ships", [
        rows(Object.entries(tally(list.filter((x) => x.shipped && x.ecosystem !== "Service"), (x) => (x.licence && x.licence !== "unknown" ? x.licence : "not known"))).sort((a, b) => b[1] - a[1]).map(([k, n]) => h("div", { class: "line" }, [h("strong", { text: k }), plural(n, "dependency", "dependencies")])), ""),
        para("As the publishers state them. This is a list and no legal assessment.", "small muted"),
      ]),
    ]),
  ];
}

function tree(list) {
  const files = {};
  for (const item of list) {
    if (item.ecosystem === "Service") continue;
    for (const file of item.parents.every((p) => /[/.]/.test(p) && !item.id.endsWith("addon/requirements.txt")) ? item.parents : [item.id.split("@").slice(1).join("@")]) {
      (files[file] ||= []).push(item);
    }
  }
  const label = (x) => link(x.name + (x.resolved ? " " + x.resolved : ""), "#/dependencies?open=" + encodeURIComponent(x.id));
  const branch = (item, all, seen) => {
    const below = all.filter((x) => x !== item && x.parents.includes(item.name) && !seen.includes(x.name));
    return h("li", {}, [label(item), below.length ? h("ul", {}, below.map((x) => branch(x, all, [...seen, item.name]))) : null]);
  };
  return h("ul", { class: "tree" }, Object.entries(files).sort().map(([file, all]) => h("li", {}, h("details", {}, [
    h("summary", {}, [code(file), h("span", { class: "muted", text: ` ${all.length}` })]),
    h("ul", {}, all.filter((x) => x.direct).map((x) => branch(x, all, []))),
  ]))));
}

// --- Security -------------------------------------------------------------------------------------------

const SEVERITY = ["critical", "high", "medium", "unknown", "low", "info"];

export function securityView() {
  const d = store().data;
  return [
    head("Security and maintenance", "Findings from evidence in the repository and at GitHub. A reference names guidance that the finding touches; it is no statement of compliance."),
    recordList({
      name: "findings", rows: d.findings, id: (r) => r.id,
      text: (r) => [r.id, r.title, r.evidence, r.component, r.remediation].join(" "),
      empty: "No rule found anything. See Sources for what could not be read.",
      columns: [
        { key: "title", label: "Finding", value: (r) => r.title },
        { key: "severity", label: "Severity", value: (r) => rankOf(SEVERITY, r.severity), cell: (r) => pill(r.severity) },
        { key: "status", label: "Status", value: (r) => r.status, cell: (r) => pill(r.status) },
        { key: "area", label: "Area", value: (r) => r.area },
        { key: "component", label: "Component", value: (r) => r.component, cell: (r) => code(r.component) },
        { key: "owner", label: "Owner", value: (r) => (r.owner === "me" ? "me" : "Claude") },
      ],
      filters: [
        { key: "severity", label: "Severity", of: (r) => r.severity, order: SEVERITY },
        { key: "area", label: "Area", of: (r) => r.area },
        { key: "status", label: "Status", of: (r) => r.status },
        { key: "owner", label: "Owner", of: (r) => (r.owner === "me" ? "me" : "Claude") },
      ],
      detail: (r) => facts([
        ["Evidence", r.evidence],
        ["What to do", r.remediation],
        ["Status", [r.status, r.status_note ? ". " + r.status_note : ""]],
        ["References", r.references.map((x) => h("div", {}, link(x.name, x.url)))],
        ["Reference", code(r.id)],
      ]),
    }),
    card("Protections at GitHub", rows(d.protections.map((p) => [
      h("div", { class: "line" }, [pill(p.state === "0 open" ? "ok" : p.state === "not known" ? "unknown" : p.state.endsWith("open") ? "fail" : p.state, p.state), link(p.name, p.url)]),
      p.detail ? para(p.detail, "small muted") : null,
    ]), "They could not be read.")),
    card("Risk register", [
      para("From the planning documents. The dashboard does not judge them again.", "small muted"),
      h("details", {}, [h("summary", { text: plural(d.risks.length, "risk") }), rows(d.risks.map((r) => [
        h("div", { class: "line" }, [link(r.id, r.url), r.retire_first ? pill("warn", "settle first") : null, h("span", { class: "muted small", text: `probability ${r.probability}, impact ${r.impact}` })]),
        para(r.risk), para(r.mitigation, "small muted"),
      ]), "The register could not be read.")]),
    ]),
  ];
}

// --- Roadmap ----------------------------------------------------------------------------------------------

const COMMITMENT = ["committed", "deferred", "proposed", "done"];

export function roadmapView() {
  const d = store().data;
  const count = tally(d.roadmap, (r) => r.commitment);
  const left = d.steps.filter((x) => !x.done && x.release && d.project.next_release.endsWith(x.release));
  return [
    head("Roadmap", "What the project says it will do. It names no dates, so neither does this page."),
    card("Release in hand: " + (d.project.next_release || "not named"), rows(left.map((x) => [
      h("div", { class: "line" }, [pill(x.waiting_for.length ? "waiting" : "next"), h("strong", { text: x.title }), x.pull ? pullLink(x.pull) : null]),
      para(x.todo, "small muted"),
    ]), d.project.order_problem || "Every step of it is done.")),
    h("div", { class: "pills" }, COMMITMENT.map((c) => link(`${c} (${count[c] || 0})`, "#/roadmap?commitment=" + c))),
    recordList({
      name: "roadmap rows", rows: d.roadmap, id: (r) => r.id,
      text: (r) => [r.id, r.title, r.detail, r.section, r.trigger].join(" "),
      empty: "The roadmap could not be read.",
      columns: [
        { key: "title", label: "Row", value: (r) => r.title },
        { key: "commitment", label: "Commitment", value: (r) => rankOf(COMMITMENT, r.commitment), cell: (r) => pill(r.commitment) },
        { key: "status", label: "The roadmap says", value: (r) => r.status, cell: (r) => pill(r.status) },
        { key: "checked", label: "Other sources", value: (r) => r.checked, cell: (r) => (r.checked ? pill(r.overtaken ? "warn" : "partial", r.overtaken ? "say it is done" : "say it is done in part") : "") },
        { key: "owner", label: "Owner", value: (r) => (r.owner === "me" ? "me" : "Claude") },
      ],
      filters: [
        { key: "commitment", label: "Commitment", of: (r) => r.commitment, order: COMMITMENT },
        { key: "status", label: "The roadmap says", of: (r) => r.status },
        { key: "section", label: "Part", of: (r) => r.section },
        { key: "owner", label: "Owner", of: (r) => (r.owner === "me" ? "me" : "Claude") },
      ],
      detail: (r) => facts([
        ["In full", r.detail], ["Checked against other sources", r.checked], ["Trigger", r.trigger],
        ["Part", r.section], ["Reference", code(r.id)],
      ]),
    }),
    card("Planning backlog", [
      para(`${plural(d.programme.length, "row")} of a plan made in December 2026. The file has no column for what is done, so none is claimed here. Where a row names files, the count of those that exist is a hint and no more.`, "small muted"),
      Object.entries(d.programme.reduce((all, r) => ({ ...all, [r.parent]: [...(all[r.parent] || []), r] }), {})).map(([parent, list]) => h("details", {}, [
        h("summary", { text: `${parent} (${list.length})` }),
        rows(list.map((r) => [
          h("div", { class: "line" }, [link(`${r.id} ${r.title}`, r.url), h("span", { class: "muted small", text: r.priority })]),
          para(r.description, "small"),
          r.paths_named ? para(`${r.paths_present} of ${plural(r.paths_named, "named path")} exist.`, "small muted") : null,
        ]), ""),
      ])),
    ]),
  ];
}
