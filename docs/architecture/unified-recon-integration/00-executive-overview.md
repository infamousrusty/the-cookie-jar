# 00 — Executive overview: unified recon integration programme

**Repository:** `infamousrusty/the-cookie-jar`, inspected at `dev` `f046082`
(after `1.0.0-alpha.5`), with open GitHub PRs #81–#88 treated as the
programme baseline **B0**. **Date:** 16 December 2026. **Status:** plan for
review; no code, branch, commit or PR was created.

## Package contents

| File | Content |
| --- | --- |
| 01-existing-architecture.md | Repository map, runtime topology, current architecture and startup diagrams, dependency map, CI inventory |
| 02-existing-functionality.md | Feature inventory and the 22-item regression-protection inventory |
| 03-research-reconciliation.md | Corrections to the research, upstream verification, 37-row research-to-repository matrix |
| 04-target-architecture.md | End-state boundaries, new modules, domain model and the 10 sequence/state diagrams |
| 05-architecture-decisions.md | 16 proposed ADRs (P01–P16) |
| 06-pr-roadmap.md | The 13 PR specifications (17-section template each) |
| 07-pr-dependency-graph.md | Dependency graph, critical path, parallel lanes, merge order |
| 08-interface-contracts.md | Contract register, envelope, live observation, batch, command, adapter protocol, contract tests |
| 09-haos-integration-plan.md | Verified HA facts, manifest change plan, lifecycle scenarios, proxy realism |
| 10-regression-and-migration.md | Frozen contracts, breaking-change table, upgrade/downgrade |
| 11-security-and-threat-model.md | New assets and boundaries, privilege review, privacy controls |
| 12-testing-and-quality-gates.md | Gaps, minimum gate per PR category, hardware validation |
| 13-release-strategy.md | Branching, increments I-0 … I-4, release notes duties |
| 14-risk-register.md | 25 risks, architecture-invalidating ones marked |
| 15-development-backlog.md | Backlog summary; full detail in the CSVs |
| 16-final-recommendations.md | Critical review, corrections, owner decisions D1–D7, recommendation |
| implementation-backlog.csv | 93 tasks (4 spikes + 89 PR tasks), issue-ready |
| pr-dependency-matrix.csv | 12 × 12 hard/soft dependency matrix + external prerequisites |
| pr-acceptance-matrix.csv | 65 pass/fail acceptance criteria |

## Executive engineering summary

1. **Repository maturity: high.** A tested BLE↔MQTT bridge, an
   upload receiver with a hardened ingest boundary and a SQLite index, a
   proxy-transport HA integration, strict-CSP ingress UI, signed images,
   fast-forward promotion and a broad CI gate set. ~830 test functions across
   three suites. It is not a greenfield, and the research materially
   understated it (it could not read the internals).
2. **Reusable as is:** receiver store (WAL, migrations, archive-then-index,
   retention, quarantine), `CanonicalObservation`, WiGLE CSV import, exports
   and privacy transforms, `LineAssembler`, `ParamSpec` arguments (#82),
   attack interlocks and MQTT refusal, MQTT discovery pattern, ingress guards,
   set-up findings, image smoke harness.
3. **Significant deficiencies:** `runner.py` owns one connection and all
   state (bottleneck); no device registry or capability model; live
   observations are never persisted; serial access disabled in the manifest
   and read-only in code; no survey or location concept; the receiver silently
   rewrites a newer DB schema version on downgrade.
4. **Target architecture:** the app stays the single runtime and operator
   surface; the bridge gains a registry, session supervisor, transports,
   adapters, capability registry and dispatcher; the receiver gains live
   batches over its admin socket, surveys and two export formats; managed
   devices reach HA through MQTT discovery; `biscuit_recon` stays proxy-only.
5. **Major PRs: 13** (PR-13 is the spike-gated further-firmware adapter track
   added by owner decision D6).
6. **Titles and merge order:** PR-01 Contracts + ADRs → PR-08 WiGLE/GeoJSON
   → PR-02 Registry + sessions ∥ PR-04 Live persistence → PR-03 Capabilities +
   dispatcher + Biscuit adapter → PR-07 Survey engine → PR-05 Serial +
   Marauder → PR-10 HA entities → PR-09 HA zone + GNSS → PR-11 Control and
   survey views → PR-06 GhostESP (conditional) → PR-12 Hardening.
7. **Critical path:** PR-01 → PR-02 → PR-03 → PR-05 → PR-11 → PR-12, gated
   by hardware spikes S1 (Marauder transcripts) and S2 (serial inside the app
   container on HAOS).
8. **Parallel development:** device-core lane (PR-02/03/05/06) and data lane
   (PR-04/07/09) after PR-01; PR-08 any time after #87; PR-10 beside PR-05.
9. **Highest-risk areas:** the `runner.py` split (behaviour drift on the
   proven BLE path), serial behaviour inside HAOS, Marauder output stability,
   DB migration/downgrade, live-persistence throughput and location privacy.
10. **Owner decisions (all answered 2026-12-16, plan updated):** D1 new
    adapters map attacks behind the three interlocks; D2 live persistence off
    by default, toggleable; D3 add `uart`+`udev`; D4 **support BT Classic where
    possible** (serial + host BlueZ; proxy is BLE-only — ADR-P16); D5 start
    after the alpha.6 queue; D6 **no firmware exclusion** — spike-gated managed
    adapters for Bruce/Evil-M5/Piglet/M5PORKCHOP (PR-13) plus the own-equipment
    attestation (ADR-P15), import retained; D7 land the plan in the repo under
    `docs/architecture/unified-recon-integration/` inside PR-01 (16 §2).
11. **Recommended first PR:** PR-01, with S1 and S2 started at the same time
    on owner hardware.
12. **Initial functional release (I-2):** PR-01 … PR-05, PR-07, PR-08, PR-10:
    Biscuit plus Marauder over USB managed from the app, optional live
    persistence, fixed-location surveys, WiGLE/GeoJSON export, per-device HA
    entities.
13. **Production-ready release (I-4):** PR-01 … PR-12, HIL records for every
    supported board, chaos/performance suites green, AppArmor profile, DPIA
    signed — then the existing "leave alpha" trigger applies. PR-13 work
    packages land independently at P3, each after its own spike S4.
14. **Deliberately deferred (not excluded):** GhostESP HTTP/WebUI and any
    network device transport; passive HA proxy advertisement ingestion;
    ESP-NOW; firmware update or flashing; plugin SDK; PCAP; encryption at rest.
    (Intrusive verbs for new adapters are **in scope**, behind the three
    interlocks plus the own-equipment attestation — owner D1/D6. No firmware is
    excluded on capability grounds: Bruce, Evil-M5, Piglet and M5PORKCHOP get
    spike-gated managed adapters in PR-13, with import retained as an
    additional capability.)

## PR summary

| PR | Title | Primary outcome | Dependencies | Complexity | Priority |
| --- | --- | --- | --- | --- | --- |
| PR-01 | Platform contracts v1 and programme ADRs | Frozen ids, capabilities, envelope, observation, errors; ADRs accepted | #82 | M | P0 |
| PR-02 | Device registry and session supervisor | N device sessions; BLE path byte-identical | PR-01, B0 | L | P0 |
| PR-03 | Capabilities, dispatcher, Biscuit reference adapter | One command path for all devices; interlocks unchanged | PR-02 | L | P0 |
| PR-04 | Live observation persistence | Live scans stored with upload-grade guarantees (opt-in) | PR-01, B0 | L | P0 |
| PR-05 | Serial transport and Marauder adapter | First non-Biscuit device end to end | PR-03, S1, S2 | L | P1 |
| PR-06 | GhostESP adapter (conditional) | Second serial firmware | PR-05, S3 | M | P2 |
| PR-07 | Static survey engine | Restart-safe multi-device surveys with dedup | PR-02, PR-04 | L | P1 |
| PR-08 | WiGLE 1.6 / GeoJSON export, import provenance | Interchange with the wardriving ecosystem | B0 | S–M | P1 |
| PR-09 | HA home zone and device GNSS | Location without manual entry; mobile serial collection | PR-05, PR-07 | M | P2 |
| PR-10 | HA entities for managed devices | Dashboards/automations per device | PR-02, PR-03 | M | P1 |
| PR-11 | Control and survey views | One UI to add, run and survey | PR-03, PR-05, PR-07 | L | P1 |
| PR-12 | Resilience, backup, hardening | Unattended-safe; leave-alpha ready | PR-04, PR-05, PR-07 | L | P1 |
| PR-13 | Further firmware adapters (spike-gated) | Bruce/Evil-M5/Piglet/M5PORKCHOP managed where an interface exists; import retained | PR-05, PR-03, S4 | L/WP | P3 |

## Evidence base and limits

- Repository facts: read from source at `f046082` and from open PR
  descriptions held in project notes; [B0] items are as described by their
  PRs and must be re-checked when they merge.
- Upstream facts verified this session: HA app manifest keys and security
  rating code, ESPHome proxy slot limits, Marauder `master` CLI and machine
  framing, GhostESP README and command registration, HA 2026.11 Marketplace.
- Not verifiable from this session (network allow-list): WiGLE CSV spec
  page, GhostESP docs site, developers.home-assistant.io web pages (their
  GitHub sources were read instead). Each is a named PR blocker.
- No hardware was exercised and no test was run for this plan; every
  compatibility statement about Marauder/GhostESP is conditional on spikes
  S1–S3.
