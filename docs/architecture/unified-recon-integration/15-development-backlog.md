# 15 — Development backlog

The full backlog, ready for import as GitHub issues, is
[`implementation-backlog.csv`](implementation-backlog.csv) (93 tasks: 4
validation spikes and 89 PR tasks). Each row has parent PR, work package,
task id, title, description, repository paths (verified or marked
*proposed*), technical requirements, dependencies, acceptance criteria, test
requirements, security implications, priority (P0–P3), complexity (S–L) and
whether it can run in parallel without competing for shared files.

Companion matrices:

- [`pr-dependency-matrix.csv`](pr-dependency-matrix.csv): `H` = hard
  prerequisite, `S` = soft; plus external/spike prerequisites and downstream
  PRs.
- [`pr-acceptance-matrix.csv`](pr-acceptance-matrix.csv): 65 pass/fail
  criteria with method, evidence location and who verifies them (CI, review,
  owner hardware).

## Issue import conventions

- Title: `[<Task ID>] <Task title>`; labels: `programme:unified-recon`,
  `pr:<PR>`, `priority:<P>`, `size:<S|M|L>`; milestone = release increment
  from 13-release-strategy (I-0 … I-4).
- One issue per task; the PR body lists the task ids it closes.
- Spikes (`S1-01`, `S2-01`, `S3-01`) are owner-hardware tasks; their results
  are linked from the PR that depends on them.

## Parallel work without file contention

| Group | Tasks | Why they do not collide |
| --- | --- | --- |
| Contracts | PR01-01 … PR01-06 | Separate new files under `platform/` |
| Store vs device core | PR04-01 … PR04-07 alongside PR02-01 … PR02-07 | Receiver package vs new bridge modules; only `addon/config.yaml` overlaps (PR04-08 vs PR05-07, sequenced) |
| Adapters | PR03-04, PR05-04 … PR05-06, PR06-01 … PR06-02 | Pure modules, one file each |
| Formats | PR08-01 … PR08-04 | `exports.py`/`parser.py` only; schedule before PR07-07 |
| Tests first | PR03-01, PR03-02 | Written against B0 before the refactor |

## Task summary by PR

### Validation spikes (non-PR)

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| S1-01 | S | Capture Marauder transcripts on two boards | — | P0 | S | Yes |
| S2-01 | S | Verify serial mapping inside the app container on HAOS | — | P0 | S | Yes |
| S3-01 | S | Capture GhostESP transcripts | — | P2 | S | Yes |

### PR-01

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR01-01 | WP1 | Device id type | — | P0 | S | Yes |
| PR01-02 | WP1 | Capability registry v1 | PR01-01 | P0 | S | Yes |
| PR01-03 | WP1 | Event envelope v1 | PR01-01 | P0 | S | Yes |
| PR01-04 | WP1 | Live observation v1 | PR01-03 | P0 | M | Yes |
| PR01-05 | WP1 | Error code registry | — | P0 | S | Yes |
| PR01-06 | WP1 | Adapter protocol (provisional) | PR01-02..04 | P0 | S | Yes |
| PR01-07 | WP2 | Schema export and drift test | PR01-03..05 | P0 | S | No |
| PR01-08 | WP3 | Land ADRs P01-P16 + planning package (owner D7) | — | P0 | M | Yes |

### PR-02

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR02-01 | WP1 | Persistent device registry | PR-01 | P0 | M | Yes |
| PR02-02 | WP2 | Transport contract | PR-01 | P0 | S | Yes |
| PR02-03 | WP2 | BLE transport wrapper | PR02-02 | P0 | S | No |
| PR02-04 | WP2 | UART tap wrapper | PR02-02 | P1 | S | Yes |
| PR02-05 | WP3 | Session state machine and supervisor | PR02-02 | P0 | M | No |
| PR02-06 | WP3 | Session budgets | PR02-05 | P0 | M | No |
| PR02-07 | WP3 | Event bus | PR-01 | P0 | S | Yes |
| PR02-08 | WP4 | Runner recomposition | PR02-03,05,07 | P0 | L | No |
| PR02-09 | WP4 | Overview sessions projection | PR02-08 | P1 | S | No |
| PR02-10 | WP5 | HIL check of BLE path | PR02-08 | P0 | S | No |

### PR-03

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR03-01 | WP1 | Golden frame fixture at B0 | B0 | P0 | S | Yes |
| PR03-02 | WP1 | Interlock matrix test first | B0 | P0 | M | Yes |
| PR03-03 | WP2 | Command dispatcher | PR-02, PR03-02 | P0 | L | No |
| PR03-04 | WP2 | Biscuit reference adapter | PR-01 | P0 | M | Yes |
| PR03-05 | WP3 | Wire UI, MQTT and runner to dispatcher | PR03-03,04 | P0 | M | No |
| PR03-06 | WP3 | Audit line fields | PR03-03 | P1 | S | Yes |
| PR03-07 | WP4 | Docs: capability ids | PR03-05 | P1 | S | Yes |

### PR-04

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR04-01 | WP1 | DB v10 migration | PR-01 | P0 | M | Yes |
| PR04-02 | WP1 | Newer-schema guard | PR04-01 | P0 | S | Yes |
| PR04-03 | WP2 | live-v1 extractor | PR-01 | P0 | M | Yes |
| PR04-04 | WP2 | Admin route /v1/live/batch | PR04-01,03 | P0 | M | No |
| PR04-05 | WP2 | Ingest port excludes /v1/live | PR04-04 | P0 | S | No |
| PR04-06 | WP3 | Bridge live sink | PR-01 (PR-02 bus optional) | P0 | M | Yes |
| PR04-07 | WP3 | Time handling | PR04-03,06 | P1 | S | Yes |
| PR04-08 | WP4 | Option and launchers | PR04-04 | P0 | M | No |
| PR04-09 | WP4 | Findings STO-01..03 | PR04-06 | P1 | S | Yes |
| PR04-10 | WP5 | Contract and image smoke | PR04-04,06,08 | P0 | M | No |
| PR04-11 | WP5 | Docs and legal note | PR04-08 | P1 | S | Yes |

### PR-05

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR05-01 | WP1 | Serial transport | PR-02, S2-01 | P1 | M | Yes |
| PR05-02 | WP1 | Port enumerator | S2-01 | P1 | S | Yes |
| PR05-03 | WP1 | Replug detection | PR05-01 | P1 | S | No |
| PR05-04 | WP2 | Marauder identify and capabilities | S1-01, PR-03 | P1 | M | Yes |
| PR05-05 | WP2 | Marauder decoders | PR05-04 | P1 | M | Yes |
| PR05-06 | WP2 | Marauder encoder allow-list | PR05-04 | P1 | S | Yes |
| PR05-07 | WP3 | Manifest uart+udev | S2-01 | P1 | S | No |
| PR05-08 | WP3 | Managed device API (minimal) | PR05-01,02,04 | P1 | M | No |
| PR05-09 | WP3 | Findings SER-01..05 | PR05-01,04 | P1 | S | Yes |
| PR05-10 | WP4 | Image smoke with PTY device | PR05-01..08 | P1 | M | No |
| PR05-11 | WP4 | HIL record (2 boards) | PR05-10 | P1 | S | No |
| PR05-12 | WP5 | Marauder intrusive verb catalogue (WP-B) | PR05-06, S1-01 | P2 | M | No |

### PR-06

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR06-01 | WP1 | GhostESP identify/caps | S3-01, PR-05 | P2 | M | Yes |
| PR06-02 | WP1 | GhostESP decoders | PR06-01 | P2 | M | Yes |
| PR06-03 | WP2 | HIL record and docs | PR06-02 | P2 | S | No |
| PR06-04 | WP2 | GhostESP intrusive verb catalogue (WP-B) | PR06-02, PR05-12, S3-01 | P2 | M | No |

### PR-07

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR07-01 | WP1 | Survey lifecycle core | PR-01 | P1 | M | Yes |
| PR07-02 | WP1 | DB v11 tables | PR04-01 | P1 | M | No |
| PR07-03 | WP2 | Association and dedup | PR07-01,02 | P1 | L | No |
| PR07-04 | WP2 | Restart gap markers | PR07-02 | P1 | S | No |
| PR07-05 | WP3 | Admin routes /v1/surveys | PR07-01..03 | P1 | M | No |
| PR07-06 | WP3 | Bridge projection and minimal view | PR07-05 | P1 | M | No |
| PR07-07 | WP3 | Survey filter in exports | PR07-03 | P2 | S | Yes |
| PR07-08 | WP4 | Retention for surveys | PR07-02 | P1 | S | Yes |

### PR-08

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR08-01 | WP1 | WiGLE 1.6 export | B0 (#87) | P1 | S | Yes |
| PR08-02 | WP1 | GeoJSON export | B0 | P1 | S | Yes |
| PR08-03 | WP2 | Import provenance from WiGLE pre-header | — | P2 | S | Yes |
| PR08-04 | WP2 | Fixture corpus | — | P2 | S | Yes |

### PR-09

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR09-01 | WP1 | HA home location lookup | B0, PR-07 | P2 | S | Yes |
| PR09-02 | WP1 | NMEA parser | — | P2 | S | Yes |
| PR09-03 | WP2 | Device GNSS association | PR09-02, PR-05 | P2 | M | No |

### PR-10

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR10-01 | WP1 | Per-device discovery | PR-02, PR-03 | P1 | M | Yes |
| PR10-02 | WP1 | State, availability, removal | PR10-01 | P1 | S | No |
| PR10-03 | WP2 | Passive command topic and buttons | PR10-01 | P1 | M | No |
| PR10-04 | WP2 | Survey active switch | PR-07 | P2 | S | Yes |

### PR-11

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR11-01 | WP1 | Devices view managed section | PR-05 | P1 | M | Yes |
| PR11-02 | WP1 | Add-device wizard | PR11-01 | P1 | M | No |
| PR11-03 | WP2 | Survey views | PR-07, PR-09 (optional) | P1 | M | Yes |
| PR11-04 | WP3 | Browser test decision and smoke | PR11-01..03 | P2 | S | No |

### PR-12

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| PR12-01 | WP1 | Backup hooks | PR-04 | P1 | M | Yes |
| PR12-02 | WP1 | Integrity check and rebuild | PR12-01 | P1 | M | Yes |
| PR12-03 | WP2 | Disk floor | PR-04 | P1 | S | Yes |
| PR12-04 | WP3 | Chaos suite | PR-05, PR-07 | P1 | M | Yes |
| PR12-05 | WP3 | Performance budget | PR-04, PR-05 | P1 | M | Yes |
| PR12-06 | WP4 | Diagnostics registry summary | PR-02 | P2 | S | Yes |
| PR12-07 | WP4 | Compliance docs update | PR-04, PR-07 | P1 | S | Yes |
| PR12-08 | WP4 | AppArmor coordination | PR-05 | P1 | S | No |
| PR12-09 | WP4 | Operations runbook | PR12-01..03 | P2 | S | Yes |

### PR-13 — Further firmware adapters (spike-gated, owner D6)

Each firmware is an independent work package (its own GitHub PR), admitted only
after spike **S4** confirms a stable machine interface; otherwise it stays
import-only (PR-08). Passive WP-A merges before any intrusive WP-B, which is
gated by the three interlocks plus the own-equipment attestation (ADR-P15).

| Task | WP | Title | Depends on | Priority | Size | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| S4-01 | S | Confirm a machine interface per further firmware | — | P3 | M | Yes |
| P13-01 | WP-A | Managed adapter per firmware (passive) | S4-01, PR-05, PR-03 | P3 | L | Yes |
| P13-02 | WP-B | Intrusive verbs behind interlocks | P13-01 | P3 | M | No |
| P13-03 | WP-B | Operator own-equipment attestation | #78 | P3 | M | No |
| P13-04 | WP-A | M5PORKCHOP licence/stability waiver gate | S4-01 | P3 | S | No |

The BT Classic capability and per-transport routing (owner D4) is task
**P03-08** under PR-03.
