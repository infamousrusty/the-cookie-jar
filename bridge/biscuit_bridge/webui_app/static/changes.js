// "What's new": the release notes of the running version, and of the
// versions before it, from the changelog shipped in the image (api/changes).
//
// The server has already reduced the changelog to plain data; every string is
// set as text and every link goes through the shell's scheme-checked `h`
// helper, so nothing here can turn file content into markup. The helpers are
// passed in by app.js, which owns them, rather than copied here.

"use strict";

/**
 * Build the view. `dom` carries the shell's safe DOM helpers:
 * { h, render, viewHeader }.
 */
export function changesView(dom) {
  const { h, render, viewHeader } = dom;

  function parts(list) {
    return (Array.isArray(list) ? list : []).map((part) =>
      typeof part.url === "string"
        ? h("a", {
            href: part.url,
            text: String(part.text),
            attrs: { target: "_blank", rel: "noopener noreferrer" },
          })
        : String(part.text),
    );
  }

  function entry(item) {
    return h("li", { class: "change" }, [
      item.scope ? h("span", { class: "pill", text: String(item.scope) }) : null,
      h("span", { class: "change-text" }, parts(item.parts)),
    ]);
  }

  function sections(release) {
    return release.sections.map((section) =>
      h("section", { class: "change-section" }, [
        h("h3", { class: "change-section-title", text: String(section.title) }),
        h("ul", { class: "change-list" }, section.entries.map(entry)),
      ]),
    );
  }

  function title(release) {
    const name = typeof release.url === "string"
      ? h("a", {
          href: release.url,
          text: String(release.version),
          attrs: { target: "_blank", rel: "noopener noreferrer" },
        })
      : String(release.version);
    return [
      name,
      release.note ? h("span", { class: "muted", text: " (" + release.note + ")" }) : null,
    ];
  }

  function installedCard(release) {
    return h("div", { class: "card" }, [
      h("h2", { class: "card-title" }, [
        ...title(release),
        " ",
        h("span", { class: "pill ok", text: "running" }),
      ]),
      ...(release.sections.length
        ? sections(release)
        : [h("p", { class: "muted", text: "This release lists no changes." })]),
    ]);
  }

  function earlierCard(release) {
    return h("details", { class: "card change-earlier" }, [
      h("summary", {}, title(release)),
      ...sections(release),
    ]);
  }

  return async function view(main) {
    const body = h("div", {}, [
      h("div", { class: "card" }, [h("p", { class: "placeholder", text: "Loading…" })]),
    ]);
    render(main, [
      ...viewHeader(
        "What's new",
        "What changed in each version of this app. Home Assistant shows the same notes on the app's page (Changelog) and in its update dialog.",
      ),
      body,
    ]);
    let doc;
    try {
      const resp = await fetch("api/changes", { headers: { Accept: "application/json" } });
      if (!resp.ok) throw new Error("status " + resp.status);
      doc = await resp.json();
    } catch (err) {
      render(body, h("div", { class: "card" }, [
        h("p", { class: "placeholder", text: "Could not load the release notes (" + err.message + ")." }),
      ]));
      return;
    }
    const releases = Array.isArray(doc.releases) ? doc.releases : [];
    if (!doc.available || releases.length === 0) {
      render(body, h("div", { class: "card" }, [
        h("p", {
          class: "placeholder",
          text: "This build of the app (version " + String(doc.version) + ") carries no release notes. They are on the project's GitHub releases page.",
        }),
      ]));
      return;
    }
    const at = releases.findIndex((r) => r.installed);
    const cards = [];
    if (at === -1) {
      // A build between releases: its version is not in the changelog yet.
      cards.push(h("div", { class: "card" }, [
        h("p", {
          class: "notice",
          text: "This build (version " + String(doc.version) + ") is not a published release. The notes below are for the releases before it.",
        }),
      ]));
      releases.forEach((r) => cards.push(earlierCard(r)));
    } else {
      cards.push(installedCard(releases[at]));
      releases.slice(at + 1).forEach((r) => cards.push(earlierCard(r)));
    }
    render(body, cards);
  };
}
