# 11 — Security and threat model delta

Extends `docs/security.md` (assets, trust boundaries, controls). Only the
changes the programme introduces are modelled here.

## 1. New assets

| Asset | Sensitivity | Where |
| --- | --- | --- |
| Live observation store (identifiers as minimised, positions) | Personal data (UK GDPR Art. 4(1): online identifiers, location) | Receiver SQLite + archive |
| Survey records (fixed location = operator premises, membership, aggregates) | Personal data (location of the operator; aggregate of neighbours' devices) | Receiver SQLite |
| Device registry (BLE addresses, USB serials of the operator's own tools) | Low–moderate; identifies the operator's equipment | `/data/devices.json` |
| Serial device handles (incl. unrelated host devices such as Zigbee coordinators) | Integrity/availability of other HA functions | `/dev/tty*` in the container |

## 2. New trust boundaries

| Boundary | Threat (STRIDE) | Control | PR |
| --- | --- | --- | --- |
| Serial device ↔ bridge | Tampering/DoS: malicious or buggy firmware floods, sends oversized or malformed lines, injects lookalike frames | `LineAssembler` caps, per-session line and error budgets, fuzzed decoders, no `eval`/format strings on device text, unknown lines counted not logged | PR-02, PR-05 |
| Bridge ↔ serial device | Elevation/Tampering: operator input composes a command that escapes the verb | Frames only from allow-listed verbs + validated args (`ParamSpec`-style), control characters rejected, no raw console | PR-03, PR-05 |
| Bridge ↔ host serial ports | Tampering/DoS of unrelated devices (e.g. writing to a Zigbee stick) | Never open unbound ports; exclusive open; identify uses read-only request; by-id shown to operator | PR-05 |
| Bridge ↔ receiver admin socket (live, surveys) | Spoofing: another process on the host posts fake batches | Socket 0600 in private dir (existing); only the app's processes can open it | PR-04, PR-07 |
| MQTT device subtree | Spoofing/Elevation: any broker client sends commands | Passive capabilities only over MQTT; dispatcher rate limit; attack refusal (existing) | PR-10 |
| BT Classic capability ↔ transport | Confused-deputy: a BT Classic verb routed to a BLE-only proxy | Capability sets are per-transport; dispatcher refuses `bt.classic.scan` on proxy-only devices (`capability_unavailable_on_transport`, ADR-P16); host BlueZ over existing `host_dbus` | PR-03, PR-05 |
| Browser ↔ new API routes | CSRF/XSS/authorisation | Existing guards: ingress allow-list, cross-site header, admin group check [B0], CSP + Trusted Types, safe DOM | PR-05, PR-07, PR-11 |
| HA Core API (home location) | Information disclosure | Read only on operator action; never published | PR-09 |

## 3. Privilege review

Net manifest change: `uart: true`, `udev: true` (+ backup hooks). No
capability, no host network, no Docker/full access, no Supervisor role
change. Rating unaffected (verified against `rating_security`). Residual
risk: a compromised bridge can open any mapped tty; mitigated by AppArmor
(other lane) and the bridge's own binding rule. Record in
`docs/security.md` §4 with a review trigger ("AppArmor profile merged").

## 4. Separation of risky wireless functions from passive survey

- All new adapters — Marauder and GhostESP (PR-05/06) and the spike-gated
  further firmwares Bruce, Evil-M5, Piglet and M5PORKCHOP (PR-13, owner D6) —
  map intrusive verbs behind the same three interlocks as the Biscuit path
  (owner D1, 2026-12-16). Intrusive capabilities are absent from a device's
  `offered` set until terms acceptance, the `attacks_enabled` master switch and
  a per-invocation confirmation all pass; the dispatcher refuses anything not in
  `offered`. No adapter may add its own gating or bypass.
- **Operator own-equipment attestation (owner D6, ADR-P15).** Arming
  `attacks_enabled` for a device requires a recorded, timestamped, versioned
  attestation that all testing is on equipment and devices the operator owns or
  is explicitly authorised to test, and that they accept the consequences
  otherwise. It is stored in the fail-closed acceptance ledger (#78) beside the
  terms acceptance and surfaced before the master switch can be set.
- **Honest caveat (recorded, not hidden).** Software cannot verify target
  ownership or authorisation. The attestation, interlocks, immutable audit and
  MQTT refusal enforce *accountability*, not a technical guarantee of lawful
  use. The plan states this plainly to the owner and in `docs/legal-compliance.md`
  rather than implying a control the platform does not have. "We don't make the
  rules, but we enforce it this time, for safety" (owner) is realised as
  enforced accountability, not enforced lawfulness.
- Surveys accept observations only; there is no "survey with deauth" or
  active-probing survey mode. Intrusive verbs are a separate, manually-armed
  operator action, never part of a survey or a scheduled task.
- Attack-class commands are refused over MQTT on every profile and adapter
  (existing rule, PR #79); the app UI, behind ingress, is the only place they
  can be issued, and every attempt is audited whether it is accepted or refused.
- **Transport-layer safety (owner D6, ADR-P15).** Each serial adapter validates
  inbound frames against its declared grammar, rejects control characters and
  over-length frames on encode (injection safety is control-character rejection,
  not length alone), holds an exclusive port lock (TIOCEXCL), enforces per-device
  rate/concurrency budgets, and performs a read-only `identify` before any write.

## 5. Privacy and compliance controls

| Control | Status | PR |
| --- | --- | --- |
| Minimise identifiers before leaving the bridge (`mac_mode`) | Existing for MQTT; applied to live batches | PR-04 |
| Live persistence off by default, operator-toggleable | New (owner D2) | PR-04 |
| Operator own-equipment attestation before arming attacks | New (owner D6, ADR-P15) | PR-05 WP-B, PR-06 WP-B, PR-13 |
| Retention covers live batches, survey rows, aggregates | New | PR-04, PR-07 |
| Share-safe export default; evidence export needs confirmation [B0] | Existing (#87) | PR-08 reuses |
| Location precision policy | New | PR-07, PR-09 |
| Data-subject rights (erase by MAC, suppress SSID) across all stores | Roadmap row (other lane) | Must cover PR-04/PR-07 data |
| DPIA, privacy notice, WTA 2006 s48 statement | Roadmap row, owner sign-off | PR-12 updates templates |
| References to the Information Commission (DUAA 2025) | New docs change; legal review required | PR-12 |

Legal statements in this plan are flags for qualified review, not advice.
Passive collection of beacon/advertisement metadata remains the posture;
payload capture (PCAP) and decryption are excluded.

## 6. Security tests added by the programme

- Fuzz: every adapter decoder, NMEA parser, live-batch validator.
- Property: encoder cannot produce a frame outside the allow-list.
- Negative: unbound port never opened (filesystem spy), busy port → no write,
  `/v1/live/*` unreachable on 8443, attack over device `cmd` topic refused,
  newer-schema DB refused.
- Route-walk: every route has ingress, cross-site and admin guards.
- Secrets/PII: transcripts and fixtures checked for non-synthetic MACs.
