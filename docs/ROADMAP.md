# Roadmap

The ordered list of what is being worked on, what comes next, and what is
deliberately parked. It is the in-repository source of truth for sequencing;
design detail lives in the linked documents, not here.

**Status key:** *in progress* (a pull request is open), *next* (committed, not
started), *deferred* (parked behind a named trigger), *speculative* (not
committed).

## Where the project is

Shipped and on `main`:

- The Biscuit control half: BLE↔MQTT bridge, Home Assistant add-on skeleton,
  the `biscuit_recon` custom integration for the ESPHome Bluetooth-proxy path,
  the first-run legal interlock and the three attack interlocks.
- The engineering standard in CI: SHA-pinned actions, lint/type/test gates,
  Gitleaks, Bandit, Semgrep, OSV-Scanner, Trivy and parser fuzzing
  ([quality gates](security/quality-gates.md)).
- The release pipeline (draft → attach → verify → tag → publish, checksums,
  two SBOMs) and the first release, `v1.0.0-alpha.1`.
- The `dev → staging → main` fast-forward promotion flow, with an
  approve-only promotion PR and a recovery runbook
  ([governance §1](security/governance.md)).
- The wardrive pure-logic core under `receiver/` and stage 1 of the
  [unified UI](unified-ui.md).

## Now — prove the release path

The release-path defects found after `v1.0.0-alpha.1` are fixed and on `main`:
the pre-release track holds on `1.0.0-alpha.N`, the release version is stamped
into the integration manifest, add-on config and bridge package, the release
tag waits for the released commit's required checks, and the release PR is
opened on `dev` so that `main` only ever moves by fast-forward
([governance §4](security/governance.md)). What is left is to run it for real.

| Item | Status |
| --- | --- |
| Cut `v1.0.0-alpha.2` through the new path. First real run of the `dev`-targeted release PR, the release-on-promotion step and tag creation under the `v*` tag ruleset | *next* (owner merges the release PR and promotes) |
| Deletion-only ruleset on `dev`, `staging` and `main` with no bypass actors ([repository setup §3a](security/repo-setup.md)) | *next* (owner setting) |

## Next — wardrive fold-in

The committed work to make this one add-on platform with one admin UI. Listed
in dependency order.

| Item | Closes | Status |
| --- | --- | --- |
| Add-on packaging: stage the bridge into the add-on build context in CI, build both architectures, test and scan the image, ship an add-on bundle with each release | The add-on image was not built or tested by CI, and could not be built or started by a current Supervisor | *done* (the receiver has been staged since the image started running it) |
| Runtime dependency lock: a hashed lock file for the add-on image so a rebuild installs the same wheels | `bridge/requirements.txt` holds version ranges; the image is pinned at its base but not at its Python packages | *next* |
| Bridge start-up resilience: retry the first broker connection with back-off instead of exiting | The bridge exited if the broker was unreachable when it started | **done**: it starts without the broker, retries with back-off (1 s to 60 s), restates its retained state on every connect and shows the broker state in the UI |
| Architecture decision records for the unified add-on platform, the separate ingest boundary, the web-component frontend, the fast-forward promotion model, add-on distribution and the integration's role | Decisions made but not recorded | *done* ([ADR-0006](architecture/decisions/0006-unified-add-on-platform.md) to [ADR-0011](architecture/decisions/0011-integration-as-proxy-transport.md)) |
| Receiver adapter re-platform onto the add-on runtime: bearer ingest listener and token handling; orchestrator (archive, quota, retention); admin API under `data/*` with MQTT-discovery entities and diagnostics | Review findings S1 (parse-once half), S2, S3, S6, S7, S8, S10 | *in progress*: the upload listener, tokens, retention and quarantine are done (`receiver/README.md`), so is node management in the admin UI (`docs/unified-ui.md`), and the receiver runs in the add-on image as an optional second service (`addon/README.md`); the entities and diagnostics are next |
| Data-subject rights and retention completeness: erase-by-MAC, suppress-by-SSID, retention covering the index, archives, diagnostics bundles and exports | UK GDPR storage limitation and erasure | *next* |
| Unified UI stage 2: wardrive data views (observations, uploads, map with tiles off, devices, saved searches, export, review) | Review finding S5 in the new surface | *next* |
| Unified UI stage 3: control views (devices, scan, catalogue) with the command allow-list | | *next* |
| Unified UI stages 4–5: gated attack area with web-form terms acceptance; accessibility and map-fallback pass; retire `webui.py` and the legacy panel | Review finding S12; removes the last `innerHTML` / no-CSP surface | *next* |

Review-finding identifiers (S1–S12) refer to the security review of the
wardrive receiver carried out before its import; S1 (core half), S4 and S9 were
closed by the import itself (see `receiver/README.md`).

### Hardening alongside the fold-in

Independent of each other; slotted between the items above.

| Item | Status |
| --- | --- |
| Audit the `biscuit_recon` BLE/notify path for event-loop blocking and unbounded per-event work | **done**: bounded line framing shared with the bridge transports, coalesced entity updates, rate-limited time replies, per-entry MAC hash key (the default hashed mode failed without one), connection life cycle fixes, audit writes off the event loop |
| Web UI reachable through ingress only: the add-on's UI accepted any peer on the container network, where Home Assistant requires an ingress server to accept the Supervisor's gateway alone | **done**: allow-list enforced before any route, loopback by default outside the add-on, and the image job tests it on a network laid out like the Supervisor's |
| Cross-site request defence for the web UI: the command route accepted any POST a browser could be made to send, relying on ingress's session cookie alone | **done**: every state-changing request needs a custom header and must not be marked cross-site, on the legacy page and the unified UI alike |
| Tests for the adapter layers: a Home Assistant harness for `biscuit_recon` (coordinator, config flow, diagnostics), handler tests for `webui_app`, receiver coverage floor 72% → 85% | *in progress*: the harness, the connection, set-up, entities, services and diagnostics are done (`tests/ha_integration/`); the config flow, the onboarding probe, a coverage gate for the integration, `webui_app` handlers and the receiver floor remain |
| `biscuit_recon`: reconnect by itself after the link drops (today the drop is shown and the next command reconnects), and re-evaluate the stale window on a timer and decide whether an idle Biscuit should count as stale | *next* (needs a hardware answer: does an idle Biscuit send anything?) |
| Shared DPIA, privacy notice and Wireless Telegraphy Act 2006 s48 statement covering both halves of the platform | *next* (owner sign-off required) |

## Later — deferred behind a trigger

| Item | Trigger | Status |
| --- | --- | --- |
| **Go public** — one gated bundle: GitHub Advanced Security / CodeQL, Dependency Review, native secret scanning with push protection, SLSA build-provenance attestation, HACS validation and listing, environment required reviewers, a tightened Actions allow-list, private vulnerability reporting, a published docs site | The DPIA is signed and the legacy UI is retired. Going public is a deliberate data-protection trade-off, not only a feature unlock | *deferred* |
| Leave alpha: `"prerelease": false` → stable `1.0.0`; supported-versions and backport policy | Fold-in complete and one clean upgrade cycle | *deferred* |
| Hardware-in-the-loop validation (below) | Owner's independent hardware validation completes | *deferred* |
| Transport integration tests (BLE / serial / MQTT against a peer), then fold the I/O layers into the coverage gate | A test peer or isolated runner exists | *deferred* |
| Second maintainer: required approvals 0 → 1, Code Owner review on every ruleset | A second maintainer exists | *deferred* |
| Tamper-resistant (append-only) storage for the acceptance ledger and audit log | A high-assurance deployment needs it | *deferred* |
| Offline or self-hosted basemap for the map view | After unified UI stage 2 | *deferred* |
| OpenSSF Scorecard, complexity metrics, DAST against the ingest listener, Atheris fuzzing on an isolated runner | After the adapter re-platform; Scorecard needs a public repository | *deferred* |
| Firmware capability outside the documented BLE surface (GPS/GPX logging, 802.15.4 scanning, foxhunt) | A documented, confirmed command for each ([protocol](biscuit-ble-protocol.md)) | *speculative* |
| Platform-side forwarding of captures to external sinks | After the adapter re-platform; needs its own privacy assessment | *speculative* |
| Encryption at rest for the wardrive database | The DPIA concludes host and backup encryption are insufficient | *speculative* |

### Hardware-in-the-loop (HIL) validation

End-to-end validation against real Biscuit hardware and a live Home Assistant
instance is **deferred**; the owner validates devices independently for now, so
automated HIL is not a near-term dependency. When picked up it should cover:

- a real BLE run against a Biscuit over both paths (local adapter **and**
  ESPHome Bluetooth Proxy, proxy-only);
- the custom integration against a live Home Assistant instance (config flow,
  services, sensors, binary sensor, diagnostics);
- confirmation of ESP32-C5 ESPHome support and board pin-outs for the
  recon-node firmware;
- the first-run legal interlock exercised on hardware (acceptance recorded,
  attack refused until all three interlocks are satisfied);
- which GATT field carries the device serial (see [onboarding](onboarding.md)),
  and the UART command framing, both still unconfirmed on hardware.

This unblocks raising the coverage floor on the I/O layers (`ble_transport`,
`uart_reader`, `mqtt_publisher`, `runner`, `webui`, `webui_app`, `config`) that
are excluded from the coverage gate pending integration and HIL tests.

## Open decisions (repository owner)

These need the owner, not a pull request. Until each is decided, the dependent
items above cannot start.

| Decision | Blocks |
| --- | --- |
| Add the two `Add-on image` jobs to the required checks on `dev`, `staging`, `main` and the `v*` tag ruleset ([repo setup §3c](security/repo-setup.md)) | Nothing; until then a broken image does not block a merge |
| Ruleset bypass scope (see [governance §2](security/governance.md)) | Nothing; a recorded residual risk |
| Going public, and when | The go-public bundle |
| Set the repository variable `PUBLISH_ADDON_IMAGE` to `true` (decided, see below; the setting itself is the owner's) ([image publishing](security/image-publishing.md)) | The first signed image; until then no image is pushed or signed |
| Legal review of the terms templates in `legal/terms/`; sign-off of the DPIA and privacy notice | Any distribution |
| Provenance confirmation for the imported receiver modules and the bundled registry seed data | Any distribution |

Decided on 2026-12-14 and recorded:

- **Add-on distribution during the private phase**
  ([ADR-0010](architecture/decisions/0010-add-on-distribution-private-phase.md)).
  The add-on installs from a bundle that each release ships; CI builds, tests
  and scans the image. Home Assistant's own guidance prefers pre-built
  registry images. The pipeline that publishes a signed image to GHCR exists
  ([ADR-0012](architecture/decisions/0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md)).
- **Image publishing during the private phase.** Each release publishes the
  signed image to GHCR now, with the package kept **private**, so the push,
  signing and attestation path is proven before anything depends on it. The
  add-on still installs from the bundle. No Docker Hub mirror for now. Making
  the package public and pointing the add-on at it is part of the go-public
  bundle.
- **Name and slug**
  ([ADR-0006](architecture/decisions/0006-unified-add-on-platform.md)). "The
  Cookie Jar" / `the_cookie_jar`.
- **Role of the `biscuit_recon` integration**
  ([ADR-0011](architecture/decisions/0011-integration-as-proxy-transport.md)).
  Bluetooth-proxy transport only, with no operator interface of its own.
