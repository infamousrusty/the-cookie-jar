# 07 — PR dependency graph

## 1. Graph

Solid edge = hard prerequisite (must be merged first). Dashed = soft
(the PR can merge without it but gains a feature once it is in). Rounded
nodes = non-PR validation spikes on owner hardware. `B0` = GitHub #81–#88
merged.

```mermaid
flowchart TD
  B0(["B0: alpha.6 + #84–#88 merged"])
  S1(["S1 Marauder transcripts<br/>(owner HW)"])
  S2(["S2 serial in HAOS container<br/>(uart+udev, by-id)"])
  S3(["S3 GhostESP transcripts<br/>(owner HW)"])
  S4(["S4 further-firmware interface<br/>(owner HW, per firmware)"])
  P01["PR-01 Contracts + ADRs"]
  P02["PR-02 Registry + sessions"]
  P03["PR-03 Capabilities + dispatcher<br/>+ Biscuit adapter"]
  P04["PR-04 Live persistence"]
  P05["PR-05 Serial + Marauder"]
  P06["PR-06 GhostESP (conditional)"]
  P07["PR-07 Survey engine"]
  P08["PR-08 WiGLE/GeoJSON + provenance"]
  P09["PR-09 HA zone + GNSS"]
  P10["PR-10 HA entities"]
  P11["PR-11 Control + survey views"]
  P12["PR-12 Hardening"]
  P13["PR-13 Further adapters<br/>(spike-gated, per firmware)"]

  P01 --> P02
  P01 --> P04
  B0 --> P02
  B0 --> P04
  B0 --> P08
  P02 --> P03
  P03 --> P05
  S1 --> P05
  S2 --> P05
  P05 --> P06
  S3 --> P06
  P04 --> P07
  P02 --> P07
  P05 --> P09
  P07 --> P09
  P02 --> P10
  P03 --> P10
  P07 -.-> P10
  P03 --> P11
  P05 --> P11
  P07 --> P11
  P09 -.-> P11
  P08 -.-> P07
  P04 --> P12
  P05 --> P12
  P07 --> P12
  P05 --> P13
  P03 --> P13
  P08 -.-> P13
  S4 --> P13

  classDef crit fill:#fde2e2,stroke:#c0392b,stroke-width:2px;
  class P01,P02,P03,P05,P11,P12 crit
```

## 2. Critical path

`PR-01 → PR-02 → PR-03 → PR-05 → PR-11 → PR-12`, gated externally by
**S1** and **S2** before PR-05. Its length is set by PR-02 and PR-05 (both
L). Second-longest chain: `PR-01 → PR-04 → PR-07 → PR-11`.

Architectural blockers (can invalidate the design if they fail):

| Blocker | Affects | What failure would mean |
| --- | --- | --- |
| S2: `/dev/serial/by-id` and exclusive open behave as documented inside the app container | PR-05, PR-06, PR-11 | Fall back to by-path identity and stronger operator binding; design holds, UX worsens |
| S1: Marauder scan output parseable across ≥2 versions | PR-05 | Restrict support to versions in the corpus; if unparseable, swap order: GhostESP first (PR-06 becomes PR-05) |
| Admin-socket throughput for live batches (PR-04 acceptance b) | PR-04, PR-07 | Larger batches or a local JSONL spool picked up by the receiver |
| `runner.py` refactor keeps BLE behaviour identical (PR-02 compat snapshot + HIL) | Everything after PR-02 | Must be resolved before any adapter work |

## 3. Parallel lanes

| Lane | PRs | Can run alongside | Shared files to watch |
| --- | --- | --- | --- |
| A Device core | PR-02 → PR-03 → PR-05 → PR-06 → PR-13 (spike-gated) | Lane B | `runner.py`, `webui_app/server.py`, `adapters/*` |
| B Data | PR-04 → PR-07 → PR-09 | Lane A after PR-01 | `database.py`, `service/admin.py`, `addon/config.yaml` (PR-04 vs PR-05: both add manifest keys → merge second rebases) |
| C Formats | PR-08 | Anything after #87 | `exports.py` (PR-07 also edits; PR-08 first is cleaner) |
| D HA surface | PR-10 | After PR-03, alongside PR-05/PR-07 | `mqtt_publisher.py` |
| E UI | PR-11 | Last of the feature PRs | `static/*.js`, `server.py` |
| F Hardening | PR-12 | After A and B | manifest, smoke script |

Recommended staffing for a solo maintainer with agent help: run **A and B
in parallel** (different files except the manifest), slot **C** whenever a
reviewer has a gap, then **D**, **E**, **F**.

## 4. Suggested merge order

1. PR-01
2. PR-08 (independent, small)
3. PR-02 and PR-04 (parallel; either order)
4. PR-03
5. PR-07
6. PR-05 (after S1, S2)
7. PR-10
8. PR-09
9. PR-11
10. PR-06 (when S3 is done; may slip without blocking anything)
11. PR-12
12. PR-13 work packages (P3; each after its own spike S4, independent, may
    land any time after PR-05 — Bruce, Evil-M5, Piglet, M5PORKCHOP; a WP that
    cannot confirm a stable interface stays import-only via PR-08)
