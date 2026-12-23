# 14 — Risk register

Probability / impact: L, M, H. Risks that can invalidate the architecture are
marked **★** and must be retired first (spikes or the first PR that meets
them).

| ID | Risk | P | I | Affected PRs | Mitigation | Validation |
| --- | --- | --- | --- | --- | --- | --- |
| R-01 ★ | `runner.py` refactor changes BLE behaviour (existing architecture conflict) | M | H | PR-02, PR-03 | Compat publish snapshot; golden frames; HIL before merge | PR-02 acceptance (b); RP-01 on hardware |
| R-02 ★ | Serial access in the container differs from docs (by-id missing, exclusive lock ineffective, permissions) | M | H | PR-05, PR-06, PR-11 | Spike S2 on a real HAOS host before PR-05 starts | S2 record |
| R-03 ★ | Marauder output unstable across versions (firmware protocol instability) | H | M | PR-05 | Corpus per version; support only corpus versions; unknown lines counted; machine framing used where offered | Corpus tests; S1 |
| R-04 | GhostESP pre-release churn / unverified `wdstream` format | H | M | PR-06 | Conditional PR; tagged releases only | S3 |
| R-05 | HAOS lifecycle changes (app/add-on rename, Marketplace, Supervisor API) | M | M | all | Use only documented manifest keys; nightly HA test env | `home-assistant.yml` |
| R-06 | BLE proxy slot limits make proxied Biscuits unreliable at scale | H | M | PR-10 docs | Document slot budget; host adapter recommended for fleets; no proxy-backbone design | HIL with 3+ Biscuits (optional) |
| R-07 | USB identity collisions (CH340/CYD without serial; identical by-id) — hardware variation | H | M | PR-05 | by-path fallback with warning; re-bind flow on VID/PID match | Fake sysfs tests; CYD HIL |
| R-08 | Accidental writes to unrelated serial devices (Zigbee coordinator) — privilege escalation of impact | L | H | PR-05 | Never open unbound ports; exclusive open; identify is read-only request | Negative test with filesystem spy |
| R-09 | Incompatible firmware versions mis-identified | M | M | PR-05, PR-06 | Minimum version table; `SER-05`; offered = verified ∩ policy | Corpus incl. old versions |
| R-10 ★ | Admin-socket throughput insufficient for live persistence (data volume) | L | H | PR-04, PR-07 | Batching; measure in PR-04; fallback JSONL spool | PR-04 acceptance (b) |
| R-11 | SQLite write amplification / SD wear from aggregates and live rows (storage exhaustion) | M | M | PR-04, PR-07, PR-12 | Batch transactions; retention; disk floor; measure bytes/hour | PR-12 perf test |
| R-12 | DB migration failure or silent downgrade corruption | M | H | PR-04, PR-07 | Idempotent steps; newer-schema guard (verified gap); resumable migrations; backup advice | Upgrade fixture; interrupted-migration test |
| R-13 | Adapter crash or decoder hang stalls the event loop | M | H | PR-02, PR-05 | Per-line exception containment; budgets; decoders pure and bounded; fuzzing | Chaos + fuzz |
| R-14 | Backup hooks behave differently than documented (WAL inconsistency) | M | M | PR-12 | Verify hook semantics on current Supervisor; integrity check at start; archive rebuild | Backup-during-load test |
| R-15 | Event duplication (replayed batches, reconnect overlap, multi-device same AP) | M | M | PR-04, PR-07 | Batch idempotency; session-scoped dedup aggregates; raw rows kept separately | Replay and overlap tests |
| R-16 | Timestamp inconsistency (device clocks, no RTC, `TIME:SYNC` absent) | H | M | PR-04, PR-07 | `rx_ts` authoritative; `dev_ts` used only within ±300 s; skew stored | Skew tests |
| R-17 | Concurrent lanes editing the same UI/server files | H | M | PR-02, PR-05, PR-11 | Lane ownership table (07 §3); start from B0; merge-second-resolves rule | Process |
| R-18 | Location privacy (operator premises, neighbours' devices over time) | M | H | PR-04, PR-07, PR-09 | Persistence off by default; precision policy; retention; share-safe exports; DPIA | Legal review; tests on export transforms |
| R-19 | HACS validation action / `hacs.json` obsolete after Marketplace | M | L | CI | Re-check the action against current Marketplace docs; adjust job | `home-assistant.yml` |
| R-20 | WiGLE 1.6 header mismatch (spec not reachable from this session) | M | L | PR-08 | Check spec text in PR; fixture from a real WiGLE-accepted file | PR-08 acceptance (b) |
| R-21 | CI cannot exercise real hardware (CI limitations) | H | M | PR-05, PR-06, PR-09 | PTY emulation from real transcripts; manual HIL records; never claim compatibility from mocks | Review checklist |
| R-22 | Regression in untouched features from shared-file edits (`mqtt_publisher.py`, `server.py`) | M | M | PR-03, PR-10, PR-11 | Snapshot tests RP-05/06/13 | CI |
| R-23 | Legal exposure from intrusive verbs mapped for new adapters (CMA 1990, WTA 2006, IPA 2016) — **active** (owner D1: map attacks behind interlocks) | M | H | PR-05 WP-B, PR-06 WP-B | Three interlocks + audit + MQTT refusal (ADR-0005/P05); passive default; authorised-testing posture and terms interlock in `legal-compliance.md`; intrusive verbs never in surveys or scheduled tasks; per-verb review and transcript corpus | Interlock matrix test; legal-compliance note reviewed per adapter; owner sign-off on the terms templates (existing roadmap row) |
| R-24 | AppArmor profile (other lane) blocks serial or socket paths | M | M | PR-05, PR-12 | Coordinate profile rules; smoke runs with profile | Image smoke |
| R-25 | Scope creep from research breadth (HTTP/WebUI transports, GhostLink, OTA, plugin SDK) | M | M | all | These remain explicitly deferred (03 §3, ADR-P12); owner D6 admits firmware *adapters* but not new transport surfaces | Owner review |
| R-26 | Licence constraints on managed adapters (Bruce AGPL-3.0; M5PORKCHOP has no licence file) | M | M | PR-13 | Clean-room adapters from documented commands at a pinned upstream commit; copy no firmware source; licence review per WP; M5PORKCHOP needs an owner waiver before its WP starts | Licence review record; adapter header provenance |
| R-27 | Maintenance load of many spike-gated adapters (per-version corpora, churn) | M | M | PR-13 | Cap supported versions to the committed corpus; a WP that cannot stabilise its interface stays import-only (acceptable fallback); adapters are independent, scheduled at P3 | Corpus versioning; owner review |
| R-28 | M5PORKCHOP instability / offensive-by-default behaviour | M | H | PR-13d | Owner licence/stability waiver gate; conservative declared-capability set; passive WP-A before any intrusive WP-B; all intrusive behind the three interlocks + attestation | Waiver record; interlock matrix; HIL |
| R-29 | Operators treat the own-equipment attestation as a blanket licence, or test on third-party equipment | M | H | PR-13, PR-05 WP-B, PR-06 WP-B | Attestation is per-arm, timestamped, versioned, fail-closed (#78 ledger); audit trail; plain-language legal note; **honest caveat recorded that software cannot verify ownership** — enforcement is accountability, not technical restriction | Ledger tests; legal-compliance note; owner sign-off |
| R-30 | BT Classic path misrouted to a BLE-only proxy device (capability/transport mismatch) | L | M | PR-03, PR-05 | Dispatcher refuses `bt.classic.scan` on proxy-only transports with `capability_unavailable_on_transport` (ADR-P16); capability set is per-transport | Dispatcher routing test |

Order of retirement: R-01 (PR-02), R-02 and R-03 (spikes S1/S2, before
PR-05), R-10 (PR-04), R-12 (PR-04). R-26–R-28 gate each PR-13 work package
(spike S4 + licence/waiver) and are retired per firmware as its adapter lands
or is confirmed import-only.
