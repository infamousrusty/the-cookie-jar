---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0008. Build the admin UI as dependency-free web components under a strict CSP

## Context and problem statement

The admin UI renders data that an attacker controls: SSIDs, Bluetooth device
names and uploaded files are all chosen by whoever is in radio range or holds a
node token. The legacy single-page view (`webui.py`) builds markup from strings
and has no Content-Security-Policy, and the wardrive integration's panel relied
on a hand-written escaping helper. The unified UI needs a frontend architecture in
which a cross-site scripting bug is hard to write and is contained if written.

## Decision drivers

- Attacker-controlled strings reach the DOM on almost every view.
- No third-party code at run time and nothing fetched from another origin.
- A Content-Security-Policy with no `unsafe-inline` and no `unsafe-eval`.
- A solo maintainer: the build and dependency burden has to stay small.

## Considered options

- A framework single-page app (React, Vue or Svelte) with an npm build.
- A Home Assistant custom panel built on Home Assistant's own frontend stack.
- Server-rendered templates with inline script.
- Hand-written web components with no runtime dependencies and no build step.

## Decision outcome

Chosen option: hand-written web components, served as static files from the
add-on (`bridge/biscuit_bridge/webui_app/`), with no runtime dependencies, no
CDN and no build step. Every response from the UI sub-app carries a strict CSP
(`default-src 'self'`, `object-src 'none'`, `base-uri 'none'`, no
`unsafe-inline`, no `unsafe-eval`) and `require-trusted-types-for 'script'`.
All DOM is built with `createElement`, `textContent` and `setAttribute`.

### Consequences

- Good: there is no frontend dependency tree to audit, pin or update, and no
  build output to verify against its source.
- Good: the CSP can stay strict because nothing needs an exception. Trusted
  Types turns a future HTML-string sink into a hard failure in the browser.
- Good: a source-level test (`bridge/tests/test_webui_unified.py`) rejects
  HTML-string sinks, `eval` and inline handlers before they ship.
- Bad / trade-off: more code is written by hand: routing, state and components
  that a framework would supply. There is no component ecosystem to draw on.
- Bad / trade-off: the UI does not inherit Home Assistant's look, theming or
  components; it is a separate design system served through ingress.
- Security impact: authorisation is enforced on the server behind ingress, not
  by hiding controls. Map tiles are off by default and `img-src` is derived
  from configured tile origins, so no third-party request is made without the
  operator choosing it.

## More information

- [Unified add-on UI](../../unified-ui.md) (posture, staging plan)
- `bridge/biscuit_bridge/webui_app/`, `bridge/tests/test_webui_unified.py`
- The legacy `webui.py` view is retired in the last UI stage; until then its
  routes keep their old behaviour and the strict headers apply to `/app/` only.
  (Done in 1.0.0-alpha.8: the page and its three routes are removed, `/`
  redirects to `app/`, and the strict headers are on every answer to a peer
  that may use the interface.)
