// Navigation, the bar that says how fresh the data is, and which view is shown.

import { ago, h, para, titled, when } from "./ui.js";
import { announce, readRoute } from "./route.js";
import { askRefresh, askStatus, loadSnapshot, store } from "./store.js";
import { overviewView, searchView, sourcesView } from "./overview.js";
import { branchesView, ciView, dependenciesView, issuesView, pullsView, roadmapView, securityView, tasksView, workView } from "./views.js";

const openTasks = (d, owner) => d.tasks.filter((t) => t.owner === owner && t.status !== "completed").length;

const SECTIONS = [
  ["overview", "Overview", overviewView, null],
  ["work", "In progress", workView, (d) => d.work.length],
  ["me", "To do: me", () => tasksView("me"), (d) => openTasks(d, "me")],
  ["claude", "To do: Claude", () => tasksView("claude"), (d) => openTasks(d, "claude")],
  ["pulls", "Pull requests", pullsView, (d) => d.pulls.filter((p) => p.state === "open").length],
  ["issues", "Issues", issuesView, (d) => d.issues.filter((i) => i.state === "open").length],
  ["branches", "Branches and activity", branchesView, (d) => d.branches.length],
  ["ci", "CI and quality", ciView, (d) => d.workflows.length],
  ["dependencies", "Dependencies", dependenciesView, (d) => d.dependencies.length],
  ["security", "Security and maintenance", securityView, (d) => d.findings.length],
  ["roadmap", "Roadmap", roadmapView, null],
  ["sources", "Sources", sourcesView, (d) => d.sources.length],
];
const FAILURES = {
  not_collected_yet: "The first collection is still running. This page tries again by itself.",
  collection_failed: "The last collection failed, and there is no earlier snapshot. The server's log says why.",
  sign_in: "You are not signed in.",
};

const main = document.getElementById("main");
const nav = document.getElementById("nav");
const toggle = document.getElementById("nav-toggle");
let shownRoute = "";

function closeMenu() {
  nav.classList.remove("open");
  toggle.setAttribute("aria-expanded", "false");
}

function drawNav(name) {
  const d = store().data;
  nav.replaceChildren(h("ul", {}, SECTIONS.map(([id, label, , count]) => h("li", {}, h("a", {
    href: "#/" + id, attrs: { "aria-current": id === name ? "page" : null },
  }, [label, count ? h("span", { class: "count", text: count(d) }) : null])))));
}

function draw(moveFocus) {
  if (!store().data) return;
  const { name, query } = readRoute();
  const section = SECTIONS.find(([id]) => id === name);
  const nodes = name === "search"
    ? searchView(query)
    : section
      ? section[2]()
      : [titled(1, "There is no such page"), para("Choose a section from the menu.")];
  main.replaceChildren(...[nodes].flat(3).filter((n) => n instanceof Node));
  drawNav(name);
  closeMenu();
  document.title = (name === "search" ? "Search" : section ? section[1] : "Not found") + " – The Cookie Jar: project dashboard";
  const wanted = main.querySelector("[data-wanted]");
  if (wanted) {
    wanted.scrollIntoView({ block: "start" });
    if (moveFocus) wanted.focus({ preventScroll: true });
  } else if (moveFocus) {
    main.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  shownRoute = location.hash;
}

function drawFreshness(note = "") {
  const { data: d, saved } = store();
  const bar = document.getElementById("freshness");
  const old = Date.now() - Date.parse(d.generated_at) > d.thresholds.stale_data_hours * 3600000;
  const missing = d.sources.filter((x) => x.status !== "ok").length;
  const button = h("button", { class: "btn", text: "Read again", attrs: { type: "button" }, on: { click: () => refresh(button) } });
  bar.replaceChildren(
    h("span", {}, ["Read ", when(d.generated_at), ` (${ago(d.generated_at, Date.now())})`]),
    ...(missing ? [h("a", { href: "#/sources", text: `${missing} of ${d.sources.length} sources incomplete` })] : []),
    ...(saved ? [h("span", { text: "A saved copy: it does not renew itself." })] : [button]),
    ...(old ? [h("p", { class: "banner warn", text: `This is more than ${d.thresholds.stale_data_hours} hours old. Things may have changed since.` })] : []),
    ...(note ? [h("p", { class: "banner bad", text: note })] : []),
  );
}

async function refresh(button) {
  button.disabled = true;
  button.textContent = "Reading…";
  announce("Reading the sources again.");
  try {
    const status = await askRefresh();
    if (status === 429) {
      announce("The sources were read a moment ago. Try again in a minute.");
      button.textContent = "Read a moment ago";
      setTimeout(() => drawFreshness(), 5000);
      return;
    }
    if (status !== 202) throw new Error("refused");
    for (;;) {
      await new Promise((done) => setTimeout(done, 1500));
      const now = await askStatus();
      if (now.collecting) continue;
      if (now.last_error) {
        drawFreshness("The sources could not be read again. This is still the earlier snapshot.");
        announce("The collection failed.");
        return;
      }
      break;
    }
    await loadSnapshot();
    draw(false);
    drawFreshness();
    announce("The snapshot is new.");
  } catch {
    drawFreshness("The dashboard's server does not answer. This is still the earlier snapshot.");
  }
}

async function start() {
  try {
    await loadSnapshot();
  } catch (error) {
    const known = FAILURES[error.message];
    main.replaceChildren(titled(1, "There is nothing to show yet"), h("p", { class: "banner warn", attrs: { role: "alert" }, text: known || "The snapshot could not be read. Is the dashboard's server running?" }));
    if (error.message === "not_collected_yet") setTimeout(start, 3000);
    return;
  }
  drawFreshness();
  draw(false);
}

toggle.addEventListener("click", () => {
  const open = nav.classList.toggle("open");
  toggle.setAttribute("aria-expanded", String(open));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && nav.classList.contains("open")) {
    closeMenu();
    toggle.focus();
  }
});
document.getElementById("skip").addEventListener("click", (event) => {
  // "#main" would be read as a route.
  event.preventDefault();
  main.focus();
});
document.getElementById("find").addEventListener("submit", (event) => {
  event.preventDefault();
  location.hash = "#/search?q=" + encodeURIComponent(document.getElementById("find-text").value.trim());
});
window.addEventListener("hashchange", () => {
  if (location.hash !== shownRoute) draw(true);
});
start();
