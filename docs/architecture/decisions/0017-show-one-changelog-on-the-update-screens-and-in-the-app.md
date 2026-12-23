---
status: accepted
date: 2026-12-16
deciders: infamousrusty
---

# 0017. Show one changelog on the update screens and in the app

## Context and problem statement

Operators update the app from Home Assistant, not from GitHub, so the release
notes have to be where they update. The Supervisor shows an app's
`CHANGELOG.md` on the app's page (the Changelog tab) and in the update dialog,
but it reads that file from the app's own directory in the app repository
(`addon/`), and the repository's changelog is `CHANGELOG.md` at the root,
written by release-please. Until now `addon/` had none, so an operator saw "No
changelog found" while updating, and the app's own UI had no notes either.

## Decision drivers

- One changelog. Release-please writes it on every release PR; a second copy,
  by hand or by a sync job, drifts or needs a bot commit on the release PR.
- The notes reach both places an operator looks: the Supervisor's update
  screens and the app's own UI.
- The app UI's strict CSP and Trusted Types policy
  ([ADR-0008](0008-web-component-admin-ui.md)) hold: no Markdown or HTML
  renderer, no new dependency.
- The build-from-source bundle and the published image both carry the notes.

## Considered options

1. **`addon/CHANGELOG.md` as a relative symbolic link to `../CHANGELOG.md`**;
   the image carries a copy staged at build time.
2. Point release-please's `changelog-path` at `addon/CHANGELOG.md` and leave a
   pointer file at the root.
3. A generated copy in `addon/`, written by a workflow step on the release PR
   and checked for drift in CI.

## Decision outcome

Chosen option: 1, because it keeps the single file release-please already
writes and needs no workflow change.

- **Supervisor.** It reads repository files through
  `resolve_in_repository` / `read_in_repository`
  (`supervisor/apps/model.py`, checked against `home-assistant/supervisor` at
  `d866168`, 2026-12-15): a link is followed when it resolves inside the
  repository clone and outside `.git`, and refused (treated as absent, and
  reported) otherwise. `../CHANGELOG.md` resolves to the clone's root file.
  Supervisors from before that confinement read the path with an ordinary
  `open`, which follows the link the same way.
- **Update dialog.** Home Assistant Core's app update entity
  (`homeassistant/components/hassio/update.py`, `async_release_notes`) shows
  only the new release's section when a heading is exactly `## <version>`, and
  the whole file otherwise. Release-please's headings are
  `## [<version>](<compare link>) (<date>)`, so the dialog shows the whole
  changelog, newest release first. That is accepted rather than rewriting
  release-please's headings or keeping a second file.
- **The app's own UI.** `scripts/stage_addon.sh` copies `CHANGELOG.md` to
  `rootfs/biscuit_bridge/CHANGELOG.md`, which the Dockerfile's existing copy of
  the package brings to `/app/biscuit_bridge/`. `GET /app/api/changes`
  (`webui_app/changes.py`) reads it once (at most 1 MiB), reduces it to plain
  data (releases, sections, entries of text and link parts) and marks the
  release whose version is the running one. The "What's new" view sets every
  part as text; a link survives only as a plain `https://github.com/` address
  (no credentials, no port), anything else keeps its label as text. No
  changelog, an unreadable one or an oversized one gives "not available", not
  an error.
- **Bundle.** `git archive` would carry the link, which points at nothing
  outside the repository, so `stage_addon.sh --bundle` puts the file itself in
  its place.

### Consequences

- Good: release-please stays the only writer; the notes an operator sees on
  the update screen, in the app and on GitHub are the same bytes. The add-on
  smoke test checks the image's copy against the repository's file and that
  `api/changes` marks the running version.
- Bad / trade-off: the update dialog shows the full changelog rather than only
  the new release's section. A checkout on a system without symbolic link
  support (Git for Windows with `core.symlinks=false`) gets a text file
  holding the link's target; this affects only such a checkout, never the
  Supervisor (Linux) or the image.
- Security impact: one new read-only GET route under the UI's existing
  security headers and peer guard; the content is the image's own file, and
  it is still treated as untrusted on the way to the page (text-only
  rendering, link allow-list, size cap). Nothing about the operator or the
  install is in the response.

## More information

- Supervisor app files: <https://github.com/home-assistant/supervisor/blob/main/supervisor/apps/model.py>
- Core update entity: <https://github.com/home-assistant/core/blob/dev/homeassistant/components/hassio/update.py>
- Tests: `bridge/tests/test_webui_changes.py`,
  `bridge/tests/test_addon_packaging.py` (link, staging, bundle),
  `scripts/addon_smoke.sh` (image).
