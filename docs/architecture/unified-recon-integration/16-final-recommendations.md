# 16 — Critical review and final recommendations

## 1. Review of the plan against the brief's questions

### Architecture

| Question | Finding | Action taken |
| --- | --- | --- |
| Does the target fit the repository? | Yes. It keeps ADR-0006/0007/0011 boundaries, reuses the receiver's SQLite store, archive, retention and exports, the MQTT discovery pattern and the interlocks in the shared core | — |
| Existing capabilities reused? | Receiver store and canonical model (instead of the research's new Storage Engine), `LineAssembler`, `ParamSpec` (#82), MQTT profiles, ingress guards, `restore_archive_sync` | — |
| Responsibilities separated? | Device I/O in the bridge, data in the receiver, proxied BLE in the integration | — |
| Unnecessary abstractions? | Event bus challenged: kept, because three sinks with different failure modes need bounded, independent queues; capability ids challenged: kept, because buttons, MQTT and surveys must address different firmwares the same way. A plugin SDK and HTTP transport were rejected | Rejected SDK/HTTP; bus kept minimal |
| New modules duplicating current ones? | Risk spotted: surveys vs the existing map-session grouping (`map_sessions_sync`). Different concept (operator-declared, location-fixed, multi-device) but must be named clearly in UI and docs | Glossary requirement added to PR-07 |
| Add-on vs integration clear? | Yes (ADR-P01) and contrary to the research's §10.2, with reasons | — |

### PR programme

| Question | Finding | Action taken |
| --- | --- | --- |
| Distinct purpose per PR? | Yes; PR-08 is small but independent and user-visible | — |
| Independently reviewable / mergeable? | Yes; every PR leaves `dev` releasable. PR-01 changes no runtime behaviour | — |
| Dependencies correct? | Checked against file overlap; manifest edits in PR-04 and PR-05 sequenced | — |
| Oversized PRs? | PR-02 and PR-05 are L. Fallback split for PR-05: PR-05a serial transport + port API (with a PTY-emulated "echo" adapter used only in tests) and PR-05b Marauder adapter — use if review of PR-05 exceeds one sitting | Fallback documented |
| Over-fragmented? | No PR is trivial; PR-09 could fold into PR-11 but carries separate privacy logic | Kept |
| Parallelism? | Two lanes (device core, data) after PR-01 | 07 §3 |

### Home Assistant

- Compatible with current HAOS using only documented manifest keys; rating
  unaffected (verified in Supervisor source).
- Hardware permissions justified (`uart`, `udev` only) with a binding rule
  that protects other apps' serial devices.
- Bluetooth proxies: realistic use only (integration, ≤ slot budget); no
  proxy-backbone claim.
- Reconnect, upgrade, backup and restore covered (09 §3), with one verified
  defect to fix (downgrade schema rewrite, PR-04).

### Security

- Least privilege kept; no capability, network or role escalation.
- Observations minimised before leaving the bridge; persistence off by
  default; retention covers new data; location precision policy.
- Command boundaries explicit: dispatcher + `commands.plan`; MQTT passive
  only; new adapters passive only; no raw console.
- No new network listener.

### Delivery

- Acceptance criteria are numeric or binary (56 in the matrix).
- Progress is objective: issue per task, criterion per PR, HIL records.
- Disruption minimised: everything additive; one opt-in flag; manifest
  change explained in release notes.

### Corrections made during this review

1. Found that the receiver rewrites `schema_version` downwards on an older
   build; added the newer-schema guard and idempotent migrations to PR-04.
2. Found that CSV-injection neutralisation already exists in
   `exports._value`; PR-08 reuses it instead of adding it.
3. Removed a contradictory `409` response from the live-batch contract.
4. Marked the survey switch entity (PR-10) as a soft dependency on PR-07 so
   PR-10 is not blocked.
5. Corrected the research's Marauder assessment: upstream `master`
   (v1.21.2) has a framed machine protocol for part of the CLI; the plan uses
   it for identification and keeps human-text decoding for scan output.
6. Applied owner decision D1 (2026-12-16): new adapters map intrusive verbs
   behind the three interlocks. PR-05 and PR-06 each split into WP-A
   (passive, mergeable first) and WP-B (intrusive, gated, audited,
   MQTT-refused, with its own interlock-matrix test and legal-compliance
   note). The research's §11.2 recommendation to exclude intrusive verbs is
   therefore **not** adopted for these adapters; the owner carries that
   trade-off, which the existing interlock and terms machinery already
   support.
7. Applied owner decision D6 (2026-12-16): no firmware is excluded on
   capability grounds. Added the spike-gated **PR-13** managed-adapter track
   (Bruce, Evil-M5, Piglet, M5PORKCHOP) and ADR-P15, which keeps the three
   interlocks implicit, adds transport-layer safety and an operator
   own-equipment attestation, and records plainly that software cannot verify
   target ownership — accountability rests on the attestation, interlocks,
   audit and MQTT refusal, not a technical control. Import (PR-08) is retained
   as an additional capability per firmware.
8. Applied owner decision D4 (2026-12-16): added Bluetooth Classic (BR/EDR)
   observation as the `bt.classic.scan` capability (ADR-P16), sourced via
   serial adapters and an optional host BlueZ path, with the HA proxy transport
   explicitly unable to carry it.

## 2. Owner decisions (all answered 2026-12-16)

All decisions below were **answered by the owner on 2026-12-16** (D1 on its own
card; D2–D7 in one message). The plan has been updated to each answer.

| # | Decision | Owner answer (2026-12-16) | Consequence in the plan |
| --- | --- | --- | --- |
| D1 | New adapters passive-only in v1, or map attacks too? | **Map attacks too, behind the three interlocks** | ADR-P05; PR-05/06 split WP-A (passive) + WP-B (intrusive, gated, audited, MQTT-refused); R-23 active |
| D2 | `persist_live_observations` default | **Off, toggleable** | ADR-P09/P11; option default `false`, operator-switchable; UK GDPR minimisation |
| D3 | Add `uart: true` + `udev: true` to the manifest (PR-05) | **Yes, explicitly** | ADR-P06 manifest keys with the port-binding rule; no rating penalty (verified) |
| D4 | Support Bluetooth Classic (BR/EDR)? | **Yes, where possible build and allow BT Classic** | ADR-P16: new `bt.classic.scan` capability via serial adapters (`sniffbt`/`btwardrive`) + optional host BlueZ over `host_dbus`; proxy transport declared BLE-only and refuses BT Classic routing. `biscuit_recon` stays proxy-only; managed-device entities via MQTT discovery (ADR-0011/P07/P10) |
| D5 | Start sequence relative to the alpha.6 queue | **PR-01 queued after #88**; spikes now | PR-01 after B0; spikes S1 (Marauder transcripts), S2 (serial in HAOS container) run on owner hardware in parallel |
| D6 | Exclude firmwares with no verified interface / import-only? | **No — "an import-only design just hinders a certain subsection of devices"** | No capability-based exclusion. New **PR-13** spike-gated managed-adapter track (Bruce, Evil-M5, Piglet, M5PORKCHOP), each gated on spike S4; import retained as an *additional* capability. ADR-P15 adds the own-equipment attestation, keeps the three gates implicit, and records the honest caveat that software cannot verify target ownership |
| D7 | Planning package in the repository | **Yes — land it under `docs/architecture/unified-recon-integration/` inside the relevant PR** | PR-01 scope now commits this package to that path (owner wrote `{PR-%%}`); this thread remains planning-only and does not commit it |

## 3. Recommendation

Start with **PR-01 (contracts + ADRs)**, and run spikes **S1** (Marauder
transcripts) and **S2** (serial inside the app container on a real HAOS
host) on owner hardware at the same time. PR-01 is cheap, changes no
behaviour, and lands the contracts, ADRs (now incorporating owner decisions
D1–D7) and this planning package while they are still cheap to
change. S1/S2 are the two findings that could invalidate the serial design,
and both need hardware, so they gate the critical path if left late. Then run
the device-core lane (PR-02 → PR-03) and the data lane (PR-04 → PR-07) in
parallel.
