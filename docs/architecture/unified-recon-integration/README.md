# Unified recon integration programme (workplan)

Implementation-ready engineering plan for extending the-cookie-jar from the
Biscuit BLE platform into a multi-firmware wireless-reconnaissance platform
(serial transports, further firmware adapters, live persistence, static
surveys, interchange formats and per-device Home Assistant entities).

This is the **workplan**: the set of planned pull requests, architecture
decision records (ADRs) and tasks. It records intended design and sequencing;
it is not itself an implementation. Each programme PR lands separately against
`dev` under the normal review and CI gates. Owner decisions **D1–D7** were
answered on 2026-12-16 and are reflected throughout (see
[16-final-recommendations.md](16-final-recommendations.md) §2).

> The integration these pages call `biscuit_recon` is `the_cookie_jar` since
> 2026-12-25, and the app installs it
> ([ADR-0034](../decisions/0034-one-product-the-app-installs-its-integration.md)).
> The pages keep the names of the day they were written.
>
> These pages use Mermaid diagrams, which GitHub renders natively when you
> browse this folder. They are deliberately excluded from the MkDocs site
> build (`mkdocs.yml` → `exclude_docs`): the site has no Mermaid renderer, and
> this is internal planning documentation rather than an end-user page.

## Contents

| Doc | Subject |
| --- | --- |
| [00-executive-overview.md](00-executive-overview.md) | Scope, PR summary, decisions, deferrals |
| [01-existing-architecture.md](01-existing-architecture.md) | Repository baseline (read from source) |
| [02-existing-functionality.md](02-existing-functionality.md) | What ships today |
| [03-research-reconciliation.md](03-research-reconciliation.md) | Research vs repository reconciliation matrix |
| [04-target-architecture.md](04-target-architecture.md) | End-state architecture and component boundaries |
| [05-architecture-decisions.md](05-architecture-decisions.md) | Programme ADRs P01–P16 |
| [06-pr-roadmap.md](06-pr-roadmap.md) | The 13 PR specifications (17-section template) |
| [07-pr-dependency-graph.md](07-pr-dependency-graph.md) | Dependencies, critical path, lanes |
| [08-interface-contracts.md](08-interface-contracts.md) | Frozen interface contracts v1 |
| [09-haos-integration-plan.md](09-haos-integration-plan.md) | HAOS manifest, lifecycle, proxy realism |
| [10-regression-and-migration.md](10-regression-and-migration.md) | Regression and data-migration plan |
| [11-security-and-threat-model.md](11-security-and-threat-model.md) | Security and threat-model delta |
| [12-testing-and-quality-gates.md](12-testing-and-quality-gates.md) | Testing architecture and gates |
| [13-release-strategy.md](13-release-strategy.md) | Increments, versions, feature flags |
| [14-risk-register.md](14-risk-register.md) | Risk register |
| [15-development-backlog.md](15-development-backlog.md) | Backlog narrative + CSV import conventions |
| [16-final-recommendations.md](16-final-recommendations.md) | Critical review, corrections, owner decisions, recommendation |

Machine-readable companions (import-ready):

- [implementation-backlog.csv](implementation-backlog.csv) — 93 tasks (4 spikes + 89 PR tasks)
- [pr-dependency-matrix.csv](pr-dependency-matrix.csv) — PR prerequisite matrix
- [pr-acceptance-matrix.csv](pr-acceptance-matrix.csv) — 65 pass/fail acceptance criteria
