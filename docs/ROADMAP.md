# Roadmap

The ordered list of what is being worked on, what comes next, and what is
deliberately parked. It is the in-repository source of truth for sequencing;
design detail lives in the linked documents, not here.

Every item is held to four requirements: **best practice**, **industry
standard**, **defence in depth** and **general public accessible**. The fourth
means a standard Home Assistant install reaches a working state with next to
no set-up, and that anything weaker than the full design is chosen by the
operator, shown wherever it applies and recorded as a residual risk, never
applied silently
([ADR-0014](architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md)).

**Status key:** *in progress* (a pull request is open), *next* (committed, not
started), *deferred* (parked behind a named trigger), *speculative* (not
committed).

## Where the project is

Shipped and on `main`:

- The Biscuit control half: BLE↔MQTT bridge, Home Assistant add-on skeleton,
  the `the_cookie_jar` custom integration for the ESPHome Bluetooth-proxy path,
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

## Next — general public accessible

The first install from the app store on a real Home Assistant stopped at
start: the app's defaults need a TLS listener and a private CA that a standard
install does not have. Nothing else on this roadmap is usable until an install
can connect, so these items are ordered ahead of the remaining fold-in work.
The design, the evidence for it and the options rejected are in
[ADR-0014](architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md).
Listed in dependency order.

| Item | Closes | Status |
| --- | --- | --- |
| Start-up refusal names the option and the file | The first install showed a bare `FileNotFoundError` traceback with neither | *done* (superseded by the next row: the same facts are now a set-up finding and the app keeps running) |
| Degraded start with coded set-up findings: a broker configuration that cannot be used stops the broker connection, not the app. The same findings (what was checked, the one action that fixes it) appear in the log, on a "Set-up needed" card on the page ingress opens and on the Overview page, and in the overview API. Codes `MQTT-01` to `MQTT-12` and `BLE-01` (no usable Bluetooth on the host; discovery backs off and a command fails with a short code, no traceback) are listed in `addon/README.md`; a finding the app keeps checking by itself says so and needs no restart | The app exits before its own interface can explain anything; a host without Bluetooth logged a warning every 30 seconds and a traceback per command | *done* |
| Connection profiles: one option, `mqtt_connection` (`ask`, `homeassistant`, `tls`). `homeassistant` takes the broker from the Supervisor's service registry, accepts the official Mosquitto app only unless another provider is named, and sends credentials only to an address inside the host's internal network. `tls` is today's behaviour. The manifest asks for `mqtt:want`. The standalone bridge's `tls = false` is the app's hidden `mqtt_plain_text` | A standard install cannot connect; the standalone bridge accepts plain text to any host without recording it | *done* (a fresh install asks once; an install with its CA certificate in place keeps verified TLS under `ask`) |
| Plain MQTT to the operator's own broker, by a hidden opt-in (`mqtt_plain_text`): this host or the local network only, an internet address refused (`MQTT-09`), checked and pinned before every attempt, tier `local` or `plain`, attacks still refused over MQTT (owner decision 4, 2026-12-16) | A broker that does not register with the Supervisor (EMQX) had no route without a certificate | *done* (alpha.6) |
| Tier shown and recorded: a warning at every start, a line on the Overview page, a diagnostic entity and the diagnostics download name the connection's tier; the residual risks go into [security](security.md) section 4 with a review trigger; the trust-boundary table, [quickstart](quickstart.md) and the app's documentation are rewritten around the two profiles | A weaker tier must be visible and recorded, not implied | *done* (the diagnostics download carries it since alpha.6) |
| Compensating controls for the `homeassistant` profile: attack-class commands are refused when they arrive over MQTT, on every profile and whatever login the app uses (owner decision, 2026-12-15; the app's own interface keeps them); the app's documentation says how to take the broker's plain ports off the local network | The shared account can read and write every topic, and any broker client can send the node commands | *done*. The planned recipe for an own login with an ACL is dropped: the Mosquitto app treats every login as a superuser and applies no access list (measured on its image in the smoke test, section 7; ADR-0014, "As implemented") |
| Stock-layout smoke test in the image job: a broker with one plain listener and the two system accounts, and a stand-in for the Supervisor's service endpoint, on both architectures | CI starts the app against the mutual-TLS layout only | *done* (smoke test sections 6 and 7) |
| `tls` profile with a publicly signed broker certificate: an empty `mqtt_ca_cert` means the system trust store (verification stays on); a guide for the Mosquitto app with a Let's Encrypt certificate and the host's public name | The `tls` profile needs a private CA even when the broker already has a certificate clients can verify | *next* |
| Choose the profile from the Set-up card: the bridge sets its own option through the Supervisor's `/addons/self/options` and restarts | The choice needs a visit to the Configuration tab | *next* (after the first three) |
| Upload receiver without a certificate in `/ssl`: a per-install CA and server certificate kept in `/data`, with the CA's fingerprint and download in the admin UI for nodes to pin. Needs its own decision record first | The receiver has the same barrier: it stays off until the operator supplies a certificate | *next* (design) |
| AppArmor profile for the app | A Supervisor best practice; it limits what a compromised bridge can reach | *done* ([ADR-0034](architecture/decisions/0034-one-product-the-app-installs-its-integration.md)) |
| The app reaches the Supervisor, and Home Assistant through it, over the socket it is given, and over the network with its token where there is none | Home Assistant is withdrawing the network way and the token, without a date for apps so far. Three things rest on them: the announced broker, Biscuits in Home Assistant and the sidebar entry | *done* |
| Say in the manifest that the app reaches Home Assistant through the Supervisor (`homeassistant_api_proxy: true`), or take Home Assistant's own socket | It is the default today. When Home Assistant changes that, an app that says nothing loses its connection to Home Assistant | *next* (once the app linter knows the setting, or a released Home Assistant listens on its socket) |
| No Supervisor token in the app's container: `supervisor_api_tcp: false` in the manifest | A secret that is not there cannot be taken. An older Supervisor does not know the setting and goes on giving the token | *next* (once the socket has been in a release and has worked on a real Home Assistant) |
| The app's programs without root: the bridge, the interface and the receiver on a user of their own, with only s6 and the integration's installer left as root | The app's programs run as root, held back by its AppArmor profile and the container alone | *next* |
| One product: the app installs and updates its Home Assistant integration, which is no longer called Biscuit Recon | One installation, one name, both halves always of the same release | *done* ([ADR-0034](architecture/decisions/0034-one-product-the-app-installs-its-integration.md)) |
| Release notes where an operator updates: the app's Changelog tab and update dialog read `addon/CHANGELOG.md`, a link to the one changelog release-please writes; the app shows the running version's notes under System → What's new from a copy in the image ([ADR-0017](architecture/decisions/0017-show-one-changelog-on-the-update-screens-and-in-the-app.md)) | An operator updating from Home Assistant saw "No changelog found" and nothing in the app | *done* (alpha.7) |

## Next — wardrive fold-in

The committed work to make this one add-on platform with one admin UI. Listed
in dependency order.

| Item | Closes | Status |
| --- | --- | --- |
| Add-on packaging: stage the bridge into the add-on build context in CI, build both architectures, test and scan the image, ship an add-on bundle with each release | The add-on image was not built or tested by CI, and could not be built or started by a current Supervisor | *done* (the receiver has been staged since the image started running it) |
| Runtime dependency lock: a hashed lock file for the add-on image so a rebuild installs the same wheels | `bridge/requirements.txt` holds version ranges; the image is pinned at its base but not at its Python packages | **done**: `addon/requirements.txt` pins every package with a hash for each file, the image installs it from PyPI only with `--require-hashes`, and the blocking vulnerability scan reads the pinned versions (it could not read the ranges). The standalone `bridge/Dockerfile` still installs the ranges |
| Bridge start-up resilience: retry the first broker connection with back-off instead of exiting | The bridge exited if the broker was unreachable when it started | **done**: it starts without the broker, retries with back-off (1 s to 60 s), restates its retained state on every connect and shows the broker state in the UI |
| Architecture decision records for the unified add-on platform, the separate ingest boundary, the web-component frontend, the fast-forward promotion model, add-on distribution and the integration's role | Decisions made but not recorded | *done* ([ADR-0006](architecture/decisions/0006-unified-add-on-platform.md) to [ADR-0011](architecture/decisions/0011-integration-as-proxy-transport.md)) |
| Receiver adapter re-platform onto the add-on runtime: bearer ingest listener and token handling; orchestrator (archive, quota, retention); admin API under `data/*` with MQTT-discovery entities and diagnostics | Review findings S1 (parse-once half), S2, S3, S6, S7, S8, S10 | *in progress*: the upload listener, tokens, retention and quarantine are done (`receiver/README.md`), so is node management in the admin UI (`docs/unified-ui.md`), the receiver runs in the add-on image as an optional second service (`addon/README.md`), and its counters are Home Assistant entities over MQTT discovery, counts only, with a "Retention problem" signal (`docs/mqtt-topics.md`); support diagnostics are done too (settings, versions, counts and sizes only, built on request, never stored, each one audited), split from the evidence export, which is now offered on its own, confirmed and audited (S3); the first-seen lookup is indexed (S2) and each observation records which lookup data labelled it, with remote lists loaded only when pinned and fetched only from fixed hosts by an administrator (S8); first-seen device events reach Home Assistant as one "New device seen" event entity, opt-in and off by default, pseudonymous (HMAC device key, no address, network name, position or node), at most 20 per upload |
| Data-subject rights and retention completeness: erase-by-MAC, suppress-by-SSID, retention covering the index, archives and exports (support diagnostics are never stored, so there is no bundle to cover) | UK GDPR storage limitation and erasure | *next*. The receiver's audit trail is deleted after 12 months, and does not say what was searched for (1.0.0-alpha.14, [ADR-0043](architecture/decisions/0043-what-people-wrote-lies-beside-the-upload.md)) |
| Unified UI stage 2: wardrive data views, to the feature set of `wardrive-manager_haos`, of which this app is the next version (observations, uploads, map with tiles off, devices, saved searches, export, review, signatures and lookup lists, settings) | Review finding S5 in the new surface | *in progress*, as three parts for alpha.7: **part 1** (dashboard, observations with review, device profiles, uploads with the original file and delete, audit log, index health and re-index; admin-only on the server; `docs/unified-ui.md`) is done; **part 2** (the map with tiles off unless a tile server is configured, markers, groups, heatmap and session tracks; saved searches kept by the receiver) is done, and the map now shows a collection of any size: counts by area, single observations up close, drives with their length, pinch zoom and review in place ([ADR-0029](architecture/decisions/0029-show-everything-recorded-on-the-map.md)); **part 3** (export as CSV, JSON or KML, share-safe by default and evidence only when confirmed, every export audited with its SHA-256; detection signatures; lookup lists added by SHA-256 from fixed hosts; one Settings area) is done; opt-in first-seen events for Home Assistant (off by default) are in review as their own pull request |
| Unified UI stage 3: control views (devices, scan, catalogue) with the command allow-list | | *in progress*: the Devices view is done. It lists the Biscuits this app's Bluetooth finds and those Home Assistant reaches through its proxies, and drives the full catalogue on either — offensive commands behind the master switch and a confirmation — routed through the integration's gated path for the second ([ADR-0016](architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)). The app now opens on this interface (`/` redirects to it) and its Overview lists the Biscuits with one step to a scan. Live results lists what a Biscuit hears, from memory ([ADR-0028](architecture/decisions/0028-list-what-a-biscuit-hears-in-the-app.md)), and lets the operator choose what to listen for, in turns where one scan does not hear it all ([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)); the catalogue reference view is next, and is added to the navigation only when it works |
| Unified UI stages 4–5: gated attack area with web-form terms acceptance; accessibility and map-fallback pass; retire `webui.py` and the legacy panel | Review finding S12; removes the last `innerHTML` / no-CSP surface | *in progress*: the single-page `webui.py` view and its three routes are **retired** (1.0.0-alpha.8), which removes the last `innerHTML` / no-CSP surface from the app, and every answer to a peer that may use the interface now carries the strict headers. Web-form terms acceptance, the accessibility pass and retiring the integration panel are *next* |

Review-finding identifiers (S1–S12) refer to the security review of the
wardrive receiver carried out before its import; S1 (core half), S4 and S9 were
closed by the import itself (see `receiver/README.md`).

### Hardening alongside the fold-in

Independent of each other; slotted between the items above.

| Item | Status |
| --- | --- |
| Audit the `the_cookie_jar` BLE/notify path for event-loop blocking and unbounded per-event work | **done**: bounded line framing shared with the bridge transports, coalesced entity updates, rate-limited time replies, per-entry MAC hash key (the default hashed mode failed without one), connection life cycle fixes, audit writes off the event loop |
| Web UI reachable through ingress only: the add-on's UI accepted any peer on the container network, where Home Assistant requires an ingress server to accept the Supervisor's gateway alone | **done**: allow-list enforced before any route, loopback by default outside the add-on, and the image job tests it on a network laid out like the Supervisor's |
| Cross-site request defence for the web UI: the command route accepted any POST a browser could be made to send, relying on ingress's session cookie alone | **done**: every state-changing request needs a custom header and must not be marked cross-site, on the legacy page and the unified UI alike |
| Tests for the adapter layers: a Home Assistant harness for `the_cookie_jar` (coordinator, config flow, diagnostics), handler tests for `webui_app`, receiver coverage floor 72% → 85% | *in progress*: the harness, the connection, set-up, entities, services and diagnostics are done (`tests/ha_integration/`); the claim steps of the config flow and the onboarding probe followed with the connection-failure fix, then the options flow with its terms step, the acceptance record and a 95% coverage floor for the integration; `webui_app` handlers and the receiver floor remain |
| `the_cookie_jar`: connect by itself after a start and after the link drops, and decide whether an idle Biscuit should count as gone | **done** ([ADR-0038](architecture/decisions/0038-the-integration-keeps-the-link.md)): the link is restored when the Biscuit is heard, a button leaves it to the phone app for ten minutes, and an idle Biscuit that is connected counts as there. How it behaves on a real Biscuit is a step of the [hardware checklist](testing-hardware.md) |
| Shared DPIA, privacy notice and Wireless Telegraphy Act 2006 s48 statement covering both halves of the platform | *next* (owner sign-off required) |
| OpenSSF Scorecard: `scorecard.yml` on every promotion to `main`, weekly and on branch-protection changes; SHA-pinned, job-scoped permissions, results to code scanning and published for the README badge | *in progress* |
| Image and release verification for users: exact `gh attestation verify` and `cosign verify` commands pinned to the release workflow's certificate identity (`release-please.yml` on `refs/heads/main`) and the GitHub Actions OIDC issuer, in `SECURITY.md` and [image publishing](security/image-publishing.md#verifying-an-image). Keep them in every future install or release document, and update them in the same pull request if the release workflow's path, its branch or the signing method changes | *in progress* |

## The beta — core first, then the other receivers

The [first beta](beta.md) covers the app and a Biscuit. Its second stage adds the other
receivers, one after the other. Each is merged switched off, only listens, and is announced
to testers once it has run on real hardware inside the app.

| Item | Status |
| --- | --- |
| First stage: `1.0.0-beta.1`, for invited testers | *next*, after the release before it has passed [the list for a real Biscuit](testing-hardware.md) |
| Boards beside the Biscuit, over USB or through Home Assistant: GhostESP, Evil-M5, an 802.15.4 listener. Marauder's results follow once its output has been recorded from a board | *in progress*, not in the app yet |
| Software radio in the app: one RTL-SDR stick, receive only | *in progress*, not in the app yet |
| Gateway: a small PC that holds boards and radios and hands them to the app over the network | *in progress*, not in the app yet |
| One layer for the Biscuit and the boards, which anything other than listening on a board needs | after the second stage |
| Mesh radios (MeshCore, Meshtastic) | after the second stage |

## Before launch — owner review

Owner decisions, held until closer to launch (owner, 16 December 2026). No
pull request changes these before then.

| Item | Trigger | Status |
| --- | --- | --- |
| Review the `staging`, `main` and `v*` rulesets: bypass actors, required checks, the `required_deployments` rule ([governance §2](security/governance.md)). The Admin bypass stays on `dev` by owner decision | Before launch | *deferred* (owner) |
| Legal review with the owner's legal representation: DPIA and privacy notice. The notice to the device vendor about the firmware analysis this repository publishes was sent on 28 December 2026; no response yet | Before the first beta. The repository has been public since 14 December 2026 without it, a recorded risk ([governance §1c](security/governance.md)) | *deferred* (owner) |

## Later — deferred behind a trigger

| Item | Trigger | Status |
| --- | --- | --- |
| Rest of the go-public work: a published docs site, a request for a listing in HACS's default store, a tightened Actions allow-list ([repo setup §1b](security/repo-setup.md)) | Before the first beta | *deferred* |
| Leave alpha: `"prerelease": false` → stable `1.0.0`; supported-versions and backport policy | Fold-in complete and one clean upgrade cycle | *deferred* |
| Hardware-in-the-loop validation (below) | Owner's independent hardware validation completes | *deferred* |
| Transport integration tests (BLE / serial / MQTT against a peer), then fold the I/O layers into the coverage gate | A peer for each: Mosquitto for MQTT, a simulated Biscuit for Bluetooth; serial needs one | *in progress*: MQTT and Bluetooth are done and in the coverage gate |
| Bluetooth library to bleak 3.x, then the app base image to the next Python | The library passes the tests against a simulated Biscuit and against a private D-Bus; the release that carries it is checked on a real Biscuit, through the local adapter and a Bluetooth proxy | *in progress*: the library is moved and the lock with it. The image is next: move it to the next Python minor and re-lock on it (`scripts/lock_addon.sh`) |
| Update dialog shows only the new release's notes, not the whole changelog. Home Assistant cuts the section out only when its heading is exactly `## <version>`; release-please writes `## [<version>](<compare link>) (<date>)` ([ADR-0017](architecture/decisions/0017-show-one-changelog-on-the-update-screens-and-in-the-app.md)) | release-please can write a plain version heading, or Home Assistant Core matches a linked one | *deferred* |
| Software radio platform: several receivers in one console, receive-only and separate from the app ([overview](sdr/README.md), [its own roadmap](sdr/DEVELOPMENT_ROADMAP.md)) | The formats exist; the programs follow in pull requests of their own | *in progress* |
| Second maintainer: required approvals 0 → 1, Code Owner review on every ruleset | A second maintainer exists | *deferred* |
| Tamper-resistant (append-only) storage for the acceptance ledger and audit log | A high-assurance deployment needs it | *deferred* |
| Offline or self-hosted basemap for the map view | After unified UI stage 2 | *deferred* |
| Complexity metrics, DAST against the ingest listener, Atheris fuzzing on an isolated runner | After the adapter re-platform | *deferred* |
| Compare the records read from the firmware (Find My, Meta, nyanBOX, Biscuit, iBeacon) with a device's own output | A Biscuit has run each of these scans and its lines were captured ([protocol](biscuit-ble-protocol.md#read-from-the-firmware-not-seen-from-a-device-yet)) | *deferred* |
| Firmware capability outside the documented BLE surface (GPS/GPX logging, 802.15.4 scanning, foxhunt) | A documented, confirmed command for each ([protocol](biscuit-ble-protocol.md)) | *speculative* |
| Platform-side forwarding of captures to external sinks | After the adapter re-platform; needs its own privacy assessment | *speculative* |
| Encryption at rest for the wardrive database | The DPIA concludes host and backup encryption are insufficient | *speculative* |

### Hardware-in-the-loop (HIL) validation

End-to-end validation against real Biscuit hardware and a live Home Assistant
instance is **deferred**; the owner validates devices independently for now, with
[the list for a real Biscuit](testing-hardware.md) and its record, so automated
HIL is not a near-term dependency. When picked up it should cover:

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
| Keep the repository variable `PUBLISH_ADDON_IMAGE` at `true` and the GHCR package public ([image publishing](security/image-publishing.md)) | Every release: the manifest names the image, so a release is held as a draft without the variable, and installs fail without a public package |
| Legal review of the terms templates in `legal/terms/`; sign-off of the DPIA and privacy notice | The first beta |
| Provenance confirmation for the imported receiver modules and the bundled registry seed data | The first beta |

Decided on 2026-12-15 and recorded:

- **What a fresh install does about its broker connection**
  ([ADR-0014](architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md)).
  It asks once: the app starts, connects to nothing and explains the two
  profiles until the operator chooses one. No install is put on the local
  tier by default or by an upgrade.
- **Attack-class commands over MQTT under the Supervisor's shared broker
  account**
  ([ADR-0014](architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md)).
  Refused. They stay available from the app's own interface, which ingress
  authenticates. Scanning commands are unaffected.
- **The same refusal on every profile and login** (ADR-0014, "As
  implemented" and owner decision 3). Refused everywhere: the Mosquitto app
  applies no access list, and the bridge cannot check what any broker
  enforces. Since
  [ADR-0036](architecture/decisions/0036-decide-by-class-who-may-use-a-command.md)
  so are the commands that transmit, capture or manage the Biscuit.

Decided on 2026-12-14 and recorded:

- **The repository is public** (recorded on 2026-12-26 in
  [governance §1c](security/governance.md)), before the conditions this page had
  named were all met. The entry says which are open and when the decision is
  reviewed.
- **Add-on distribution**
  ([ADR-0013](architecture/decisions/0013-install-the-add-on-from-the-published-image.md),
  which supersedes
  [ADR-0010](architecture/decisions/0010-add-on-distribution-private-phase.md)).
  The repository is an app repository and the Supervisor pulls the signed
  image that each release publishes to GHCR
  ([ADR-0012](architecture/decisions/0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md)).
  The release bundle remains as the build-from-source install. No Docker Hub
  mirror.
- **Name and slug**
  ([ADR-0006](architecture/decisions/0006-unified-add-on-platform.md)). "The
  Cookie Jar" / `the_cookie_jar`.
- **Role of the `the_cookie_jar` integration**
  ([ADR-0011](architecture/decisions/0011-integration-as-proxy-transport.md)).
  Bluetooth-proxy transport only, with no operator interface of its own
  beyond three buttons for passive scans and stop
  ([ADR-0015](architecture/decisions/0015-passive-scan-buttons-on-the-biscuit-recon-device.md))
  and one that releases the Biscuit
  ([ADR-0038](architecture/decisions/0038-the-integration-keeps-the-link.md)).
  The app's interface shows and fully drives the Biscuits it reaches, through
  two admin-only WebSocket commands that route every command through the
  integration's own gated path, so the attack interlocks and audit log are the
  single gate
  ([ADR-0016](architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).
