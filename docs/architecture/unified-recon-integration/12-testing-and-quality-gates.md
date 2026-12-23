# 12 — Testing and quality gates

## 1. Existing gates (keep as they are)

All jobs listed in 01 §6 stay required. Nothing in the programme lowers a
threshold: bridge core coverage 85 %, receiver 83 % (ratchet to 85 %), HA
integration 95 %.

## 2. Gaps and what the programme adds

| Gap | Addition | Tooling decision | PR |
| --- | --- | --- | --- |
| No serial transport tests | PTY-based tests (`os.openpty`), no new dependency | stdlib | PR-05 |
| No real-device protocol oracle for new firmware | Transcript corpus with provenance and redaction | files + test | PR-05, PR-06 |
| `runner.py` excluded from coverage | Sessions, registry, dispatcher, adapters are measured; add `platform/`, `adapters/`, `transports/serial.py` (via PTY) to the coverage source | `pyproject.toml` | PR-01..05 |
| No contract drift checks for new schemas | Schema drift test | pytest | PR-01 |
| No browser test in CI for the app UI | Decide in PR-11: Playwright + bundled Chromium in `ci.yml`, or keep recorded manual rig. Recommendation: add one Playwright smoke (Chromium is in CI images; pin version; `--trace off`) | to decide | PR-11 |
| No chaos or performance budget tests | Nightly `test_chaos_sessions.py`, `test_perf_budget.py` | pytest marker `slow`, scheduled workflow job | PR-12 |
| Upgrade-path test | alpha.6 `/data` fixture start in image smoke | `addon_smoke.sh` | PR-04 |
| SBOM / container scan | Exists (release CycloneDX+SPDX, Trivy) | unchanged | — |

## 3. Minimum gate per PR category

| Category | Must pass |
| --- | --- |
| Contracts/docs (PR-01) | ruff, mypy, bridge pytest + drift test, markdownlint, mkdocs strict, ADR validation, Gitleaks |
| Bridge runtime (PR-02, PR-03, PR-05, PR-06, PR-10) | Everything in `ci.yml`, `security.yml`, `quality.yml`, `codeql.yml`; `home-assistant.yml` (integration tests + image smoke both arches + Trivy) |
| Receiver/storage (PR-04, PR-07, PR-08) | `ci.yml` receiver gate, upgrade fixture, `home-assistant.yml` image smoke, OSV on lock |
| Manifest/packaging (PR-04, PR-05, PR-12) | Above + add-on linter + packaging contract + rating review note |
| UI (PR-11) | Above + source guard + route-walk + browser smoke |

No PR merges with a failing test, a new High/Critical finding without a
documented time-limited exception (engineering standard §10), or a skipped
test added to make CI green.

## 4. Hardware validation (manual, recorded)

| Board | Firmware | PRs | Checks |
| --- | --- | --- | --- |
| Biscuit DIY C5 (owner's) | Biscuit v1.7.52+ | PR-02, PR-03 | connect, scan, stop, disconnect, time sync, attack refused without interlocks |
| Marauder v8 or Mini (ESP32-C5) | Marauder ≥ corpus version | PR-05, PR-09 | identify, scanall, sniffbt, stop, gpsdata (if GPS), unplug/replug |
| ESP32 classic or CYD (CH340) | Marauder | PR-05 | identity with no USB serial (by-path fallback) |
| GhostESP C5 + one S3 | GhostESP 2.2.x tagged | PR-06 | as Marauder |

Record template: board, firmware, host (HAOS version, hardware), app version,
steps, result, date, who. Stored in the PR body and copied to
`docs/devices/<adapter>.md`. Mock results are labelled "emulated" everywhere.
