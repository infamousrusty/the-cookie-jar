---
status: proposed
date: 2026-12-28
deciders: infamousrusty
---

# 0090. A read-only dashboard over the project's own sources

## Context and problem statement

Where the project stands is spread over pull requests, workflow runs, the roadmap, a
planning backlog, the order of work in issue #89, locks and settings. Nobody sees at a
glance what is next, what waits for the owner, or where two sources contradict each other.
The owner asked for one page that shows it, from real data only.

The number leaves room for records that are written on other branches, as 0080 does.

## Decision drivers

- Nothing shown that no source says, and every record traceable to its source.
- Read-only, with the least access to GitHub.
- No new framework, service or build step, and nothing added to what ships.
- One maintainer looks after it.

## Considered options

1. A separate small program in this repository: Python collectors, one snapshot, a page
   without a framework.
2. A page in the app's own interface.
3. A static page that a scheduled workflow builds and publishes on GitHub Pages.
4. An existing product (GitHub Projects, Backstage, Grafana).

## Decision outcome

Chosen option: 1.

- **Not in the app (2).** Every install would carry a tool for its maintainer, with a way out
  to GitHub that the app has no other need for.
- **Not published by a workflow (3), for now.** It would put findings and settings that only a
  credential can read on a public page. `export` makes the same file by hand when it is wanted.
- **Not a product (4).** None of them reads the roadmap, the order of work or the locks, and
  each is more to run than this.

It reuses aiohttp, the tokens and the rules of the app's interface, and PyYAML and packaging,
which the development tools already bring. There is no container: see
[Project dashboard](../../project-dashboard.md#run-it-as-a-service).

There is no score. Ten checks are listed with their evidence and counted.

### Consequences

- Good: one place, and disagreement between sources becomes visible.
- Bad / trade-off: some knowledge of the project is in `project.toml` and in a few rules. A
  test fails when a line they rely on moves.
- Bad / trade-off: it depends on the formats of issue #89 and the roadmap's tables. If they
  change the Sources page says that nothing could be read.
- Security impact: a new holder of a GitHub credential, read-only, for one repository. A new
  listener, on loopback. The controls are on the
  [dashboard's page](../../project-dashboard.md#security).

## More information

- [Project dashboard](../../project-dashboard.md), `dashboard/`
- [ADR-0033](0033-one-layout-for-every-screen.md): the layout rules that the page follows
