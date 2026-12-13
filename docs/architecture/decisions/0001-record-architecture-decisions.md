---
status: accepted
date: 2026-12-13
deciders: infamousrusty
---

# 0001. Record architecture decisions

## Context and problem statement

This project makes architectural and security-relevant decisions (control-path
choice, transport pivots, distribution model, safety gating) that need to be
captured with their rationale so future contributors — and the single
maintainer, months later — understand *why*, not just *what*.

## Considered options

- Record decisions in commit messages and scattered docs only.
- Adopt a lightweight Architecture Decision Record (ADR) practice.

## Decision outcome

Chosen option: "Adopt ADRs", using the [MADR](https://adr.github.io/madr/)
format under `docs/architecture/decisions/`. Records are immutable once
accepted; a changed decision is a new ADR that supersedes the old one (the old
one's status becomes `superseded`). A small stdlib-only helper
(`scripts/adr.py`) creates records and regenerates the index, and CI checks the
index is current.

### Consequences

- Good: decisions are discoverable, versioned and reviewable alongside code.
- Good: no external dependency — the helper is pure Python.
- Bad / trade-off: contributors must remember to add an ADR for significant
  decisions; CONTRIBUTING.md and PR review are the backstop.
- Security impact: security-relevant trade-offs (e.g. the attack-command gating
  model) are now recorded with explicit rationale and consequences.

## More information

- MADR: <https://adr.github.io/madr/>
- Nygard, "Documenting Architecture Decisions" (2011).
