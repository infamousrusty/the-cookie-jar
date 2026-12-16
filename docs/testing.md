# Testing strategy

Testing follows the project engineering standard: quality analysis, security
analysis and functional testing run as independent CI gates, and a green build
is treated as necessary but not sufficient for correctness.

## Layers

| Layer | What it covers | Where | Runs in CI |
| --- | --- | --- | --- |
| Unit (hardware-independent) | Protocol parser, bounded line framing and rate gates (`stream.py`), command validation, catalogue, identity/pseudonymity, legal interlock, onboarding | `bridge/tests/` (pytest) | ✅ `ci.yml` |
| Transport framing | The BLE and UART transports and the runner's time-request reply, with the radio and serial port replaced | `bridge/tests/test_transport_framing.py` | ✅ `ci.yml` |
| Unit (wardrive receiver core) | Upload parser and its resource limits, database, token registry and quotas, classification, enrichment, exports, device events; the first-seen lookup (what counts as the same device, one index probe per device in the upload checked against SQLite's own query plan, failure instead of a table read when the index is missing, upgrade of an index made by the previous version); lookup provenance (each observation records the data that labelled it, any change that could alter a label changes the digest) and the rule that a remote list is loaded only when pinned to its content | `receiver/tests/` (pytest) | ✅ `ci.yml` |
| Wardrive receiver service | The upload listener as a trust boundary, against a real HTTP server: TLS policy, lock-out, bearer authentication, quotas that fail closed, size caps and deadlines, single off-loop parse, idempotent replay, archive-then-index with rollback; retention (what is deleted and when, interrupted runs, restarts, deletion from the database file itself) and quarantine of archives that cannot be indexed; the admin socket and its permissions; the command line; the service process over TLS, certificate reload, the retention timer and clean shutdown | `receiver/tests/test_service_*.py` (pytest + aiohttp) | ✅ `ci.yml` |
| Property-based fuzzing | Protocol parser against generated and malformed input | `bridge/tests/test_parser_fuzz.py` (Hypothesis); an Atheris harness under `bridge/tests/fuzz/` for local or isolated runs | ✅ `ci.yml` (Hypothesis) |
| Web UI access | Who may connect to the UI: allow-list parsing and validation, refusal of a network bind without one, and enforcement on a real connection for every route (the peer is the connection's address, never a request header); refusal of any state-changing request a page on another site could send, on the command route included | `bridge/tests/test_webui_access.py` | ✅ `ci.yml` |
| Upload-node management | The path from a browser to the receiver's admin socket, with the real UI in front of a stand-in receiver on a real Unix socket: which operations exist and that nothing else on the socket is reachable, input checked before the socket, cross-site writes refused, answers reduced to an allow-list, error codes mapped not echoed, oversized, malformed, redirecting or slow answers treated as an outage, and the token never logged | `bridge/tests/test_receiver_admin.py` | ✅ `ci.yml` |
| Upload-node management against the real receiver | The same UI in front of the real service: a node registered in the UI uploads with its token until it is rotated, disabled or revoked; the limits, id and token formats and error codes the two packages must agree on | `receiver/tests/test_admin_ui_contract.py` | ✅ `ci.yml` |
| Receiver support diagnostics | The document a user attaches to a bug report: an upload and a node with marked values leave no mark in it; its exact shape; the bind address as a kind, proxies as a count, a retention run by six named values; nothing written to disk; an audit row for each one made; a damaged index, an unreadable archive or a failed audit write still give a document that says what is missing, with the error text in neither the document nor the log, while a defect is a 500 and not an "unavailable" part. In the bridge, against a hostile stand-in: the second allow-list (a value of the wrong kind becomes null, anything added is dropped), the download route under the write guard, and each failure mapped to its status. Then the real UI in front of the real service: the file equals what the receiver made, and a refused request writes no audit row | `receiver/tests/test_service_diagnostics.py`, `bridge/tests/test_receiver_diagnostics.py` | ✅ `ci.yml` |
| Receiver data views | The data API as a trust boundary in the receiver: every filter refused when unknown, repeated, out of range or malformed; stats, uploads, observations, devices, sessions and the audit trail; a review written with its actor; the original returned byte for byte, audited first and refused when the audit cannot be written, 410 when the archive is gone, a symbolic link never followed; delete only with the id repeated, archive before rows, nothing deleted when the archive cannot be removed; re-index; a database error answered without its text. In the bridge, against a hostile stand-in on a real Unix socket: admin-only on every data and receiver route (a test walks the router), the write guard, each answer cut to its fields, malformed answers reported as an outage, error codes compared and never echoed, filters rebuilt, the streamed original's headers and its 256 MiB ceiling, declared and actual. Then the real UI in front of the real service end to end, and the error codes the receiver can send all known to the bridge | `receiver/tests/test_service_data_api.py`, `receiver/tests/test_data_ui_contract.py`, `bridge/tests/test_receiver_data.py` | ✅ `ci.yml` |
| Map and saved searches | The map's points as a trust boundary: the drawn fields only, the shared filters and the map exclusion, refusals not clamped (limit, paging, `has_gps`); in the bridge, only points with a real position are passed on, and a malformed answer is an outage. Saved searches: saved, listed, replaced and deleted; names unique ignoring case; at most 50; filters checked as a live request on the way in and again when the file is read, so a hand-edited entry is skipped; a damaged file reported and never overwritten; a failed write changes nothing; the file owner-only. The tile server: each accepted and refused template, the one origin added to `img-src` and every other directive unchanged, a refused template reported without stopping the bridge, the app option passed through and unable to break out of its key; the tile URL and projection functions of `map.js` run in Node. Then the real UI in front of the real service end to end | `receiver/tests/test_service_map_and_searches.py`, `receiver/tests/test_data_ui_contract.py`, `bridge/tests/test_receiver_data.py`, `bridge/tests/test_map_tiles.py`, `bridge/tests/test_addon_packaging.py` | ✅ `ci.yml` |
| Export, lookup lists and signatures | Export as a trust boundary: share-safe replaces addresses and network names and drops notes, positions kept to the decimals asked; evidence only with its confirmation; each format refused or accepted; the spreadsheet formula guard on every leading character it covers, including the full-width forms; KML that parses as XML whatever a captured name holds; the 10,000-row cap reported; the audit row with its SHA-256 written first and no file when it cannot be. Lookup lists: an added list labels the next upload and records its data set; a wrong SHA-256, a host or scheme outside the allow-list, a list of the wrong kind, a duplicate and the 17th list refused with nothing changed; update only with a new SHA-256, remove only with the id repeated; a restart reloads the lists and drops one whose stored digest was altered; a damaged file reported and never overwritten. The fetcher against a real TLS server: the document returned, a redirect not followed, an error status, 4 MiB declared and streamed, an untrusted certificate. Signatures in order with their origin and the 500 cap. In the bridge, against a hostile stand-in: the export streamed with its headers and refused past 64 MiB, declared and actual, headers that do not match the request treated as an outage, lookup and signature answers cut to their fields, every new route admin-only. Then the real UI in front of the real service end to end | `receiver/tests/test_service_export_and_lookups.py`, `receiver/tests/test_data_ui_contract.py`, `bridge/tests/test_receiver_data.py` | ✅ `ci.yml` |
| Unified UI guard | Security headers and CSP on the `/app/` sub-app; source-level ban on HTML-string sinks in the frontend; the overview stays an allow-listed projection, set-up findings included (code, problem and fix, nothing else) | `bridge/tests/test_webui_unified.py` | ✅ `ci.yml` |
| Core-sync | Vendored core copies are byte-identical to the bridge source | `bridge/tests/test_core_sync.py` + `scripts/sync_core.sh` | ✅ `ci.yml` |
| MQTT connection | The bridge against a real Mosquitto broker: starting with no broker and joining it later, an outage and the full restatement of retained state after it, refused credentials, a certificate that does not verify, a broker that requires a client certificate the bridge does not have, clean shutdown and the Last Will, the topic tree, and the upload receiver's retained topics restated after a broker restart and withdrawn when the receiver is switched off. The `homeassistant` profile against the same broker with a plain listener and a registry the test controls: joining the announced broker and publishing the `local` tier, waiting with `MQTT-01` until a broker is announced and then joining without a restart, an announced address outside the host getting no connection at all (a listening socket stands there and sees none), the account being read again after the broker refuses the old one, a defect while reading the registry not ending the retries, and the node's own login lifting the shared-account restriction | `bridge/tests/test_mqtt_broker.py` (pytest + Mosquitto) | ✅ `ci.yml` |
| Connection profiles | The Supervisor's service entry read from a stand-in HTTP server (token sent, 400, 401, 403, other statuses, no answer, oversized and malformed bodies, the `addon` and `app` keys; no request without a token) and validated field by field; which broker each of `ask`, `homeassistant` and `tls` selects, including that an install with its CA certificate in place keeps verified TLS under `ask` and that `tls = false` is accepted for a loopback broker only; the announced broker's rules (everything about a plain connection comes from the entry, provider allow-list, own account against shared account, TLS when announced); the address check (every resolved address inside the allowed networks, IPv4-mapped IPv6, the checked address is the one connected to); attack commands refused and audited over MQTT on every profile and login and accepted from the interface, and scanning accepted over MQTT on every profile; the launcher passing the option through and the manifest declaring `mqtt:want` | `bridge/tests/test_broker_profiles.py`, `bridge/tests/test_addon_packaging.py` | ✅ `ci.yml` |
| Set-up findings | A broker setting the bridge cannot use, one case per code (no profile chosen; CA certificate missing, not a file, unreadable or not a certificate; half a client-certificate pair; a missing, mismatched or passphrase-protected pair; verification switched off): the finding names the setting, the path and the fix, in the add-on's option names when the launcher started it; a publisher holding a finding never starts the MQTT client; and the first install replayed as a real process, which stays up, serves the finding from both pages' APIs, logs it once, opens no connection to a listening socket standing where the broker would be, and stops cleanly. A setting the bridge cannot run with at all is still one line and exit 78 | `bridge/tests/test_startup_errors.py` | ✅ `ci.yml` |
| Upload receiver entities | What the bridge publishes about the receiver and when: the state is rebuilt from named whole numbers, so a field the receiver adds is not passed on; an incomplete answer is an outage, not a partial state; published on change, restated after a receiver outage and on a broker reconnect; offline stated once and logged when it is news, with a grace for a receiver still starting; the polled call does not fetch the node list | `bridge/tests/test_receiver_entities.py`, `bridge/tests/test_receiver_admin.py` | ✅ `ci.yml` |
| Upload receiver entities against the real receiver | The bridge's poller in front of the real service: down, up, an upload, a retention run, down; the real status carries every number the entities need, and no node name, id or token is in what is published | `receiver/tests/test_admin_ui_contract.py` | ✅ `ci.yml` |
| MQTT discovery read by Home Assistant | The discovery messages the bridge would publish, fed byte for byte to a real Home Assistant core's MQTT integration: every message becomes an entity; the receiver's sensors show the published numbers with their units and classes, are unavailable unless both the bridge and the receiver are up, and belong to a second device linked to the node's; "Retention problem" is on, off or unknown; switching the receiver off removes its entities and leaves the node's | `tests/ha_integration/test_mqtt_discovery.py` | ✅ `home-assistant.yml` |
| Version-sync | Integration manifest, add-on config and bridge package report the release version | `bridge/tests/test_version_sync.py` | ✅ `ci.yml` |
| Add-on packaging contract | Digest-pinned base and Supervisor labels in the Dockerfile; manifest starts under the image's own init and ships no secret; `addon/run.sh` renders `options.json` into a configuration the real loader accepts, keeps secrets out of it, rejects a value of the wrong type and cannot be steered by an option value, starts the bridge whatever is or is not under `/ssl` (certificates are the bridge's to check and report) and tells it that it runs as the app, and admits the ingress gateway to the UI and nobody else; the manifest, the release workflow and the image label agree on the published image name; the release bundle is reproducible and its manifest has no registry image; the upload receiver as an s6 service: off by default, HTTPS only with no option to turn that off, its launcher's rendering checked with the receiver's own loader, and the restart policy (a refusal or a stop is not restarted, a crash is, a crash loop is stopped) | `bridge/tests/test_addon_packaging.py` | ✅ `ci.yml` |
| Add-on image (amd64 and aarch64) | The image builds from the staged context; the shipped package is byte-identical to `bridge/biscuit_bridge`; the bridge suite passes on the image's own interpreter (a newer Python, on musl); the app starts under s6 against a real Mosquitto broker running the repository's reference configuration and ACL with mutual TLS, announces itself, serves the UI with its CSP to the ingress gateway's address and refuses every other peer, keeps secrets out of the log, reuses its hash key when the container is recreated and goes offline cleanly on stop; both shipped packages are byte-identical to their sources and both test suites pass on the image's interpreter; the receiver stays off by default, and switched on it issues a node token through the admin UI, accepts an upload over TLS with it, refuses one without it, does not answer plain HTTP, is restarted by s6 after being killed while the bridge stays online, and shuts down cleanly; its entities are announced and its counters reach the broker through the reference ACL, follow an upload, carry no node name or token, and are not announced while it is off; the manifest's defaults with the CA certificate in place (an install from before `mqtt_connection` existed) keep verified mutual TLS and are told to choose `tls`, and choosing it removes the reminder; the first install, the manifest's defaults with nothing in `/ssl`: the app stays up under s6, answers the ingress gateway with the `MQTT-02` finding naming the option and both choices, logs it once, opens no broker connection and stops cleanly; and the stock install, the `homeassistant` profile on the Supervisor's network layout with a broker that has one plain listener and the two system accounts and a stand-in for the Supervisor's service registry: the app waits with `MQTT-01` while no broker is registered, joins it without a restart once one is, reports the `local` tier and the shared account in the UI, the log (with the tier's limit), a retained topic and an entity, writes the service password nowhere, asks the Supervisor for nothing but the MQTT entry, and goes offline cleanly; the Mosquitto app's own image (pinned), started against a stand-in for the Supervisor with a login for this app and the access list its documentation describes: the customize folder is read, the list restricts no login (measured, so a later image that applies it fails the test), this app joins the broker it announced with its own login, an attack command sent over MQTT by another login is refused, and the Mosquitto app withdraws its service entry on stop; on the `tls` profile, an attack command sent over MQTT by Home Assistant's own account is refused too | `scripts/addon_smoke.sh` | ✅ `home-assistant.yml` |
| Add-on image vulnerability scan | Fixable HIGH and CRITICAL vulnerabilities, and embedded secrets, in the built image for each architecture | Trivy (image) | ✅ `home-assistant.yml` |
| Published add-on image | The two rows above run again on the release build before it is pushed (one shared action, `.github/actions/addon-image`); the multi-arch index references exactly the images that run built; its signature verifies against the release workflow's identity on `main` | `release-please.yml` (jobs `addon-image`, `addon-image-index`) | ✅ on every release (the release is held as a draft if the image would not be pushed) |
| Workflow shell syntax | Every workflow `run:` block parses (`bash -n`); the checker fails closed when it has nothing to check | `scripts/check_workflow_shell.py`, `bridge/tests/test_workflow_shell.py` | ✅ `quality.yml`, `ci.yml` |
| Link check during a release | The external link check skips exactly one link, the changelog comparison that ends at a version whose tag does not exist yet, and checks it again once the tag exists; a version or repository name it does not expect, or an unanswered tag lookup, is an error and never an exclusion | `scripts/lychee_pending_release.sh`, `bridge/tests/test_lychee_pending_release.py` | ✅ `ci.yml` (the script runs in `docs.yml`) |
| Static analysis | Lint (Ruff), types (mypy), Python SAST (Bandit, Semgrep) | repo-wide | ✅ `ci.yml`, `security.yml` |
| Dependency and configuration audit | Known vulnerabilities in the exact versions the app image installs (the lock, `addon/requirements.txt`), Dockerfile and config misconfiguration | OSV-Scanner, Trivy | ✅ `dependency-audit.yml` |
| App image dependency lock | The Dockerfile installs one file, from PyPI only, with `--require-hashes` and no source builds; every pin is an exact version with a SHA-256 for each file; the lock satisfies the bridge's and the receiver's version ranges (so a raised floor, such as the receiver's aiohttp security floor, cannot be forgotten), was compiled for the image's Python version and names no index or URL; the lock script refuses another interpreter. In the built image, on each architecture: every locked package is installed at the locked version | `bridge/tests/test_addon_packaging.py`, `scripts/addon_smoke.sh` | ✅ `ci.yml`, `home-assistant.yml` |
| Secret scanning | Credentials in tree and history | Gitleaks | ✅ `security.yml` |
| Distribution validation | Integration manifest, add-on config (HACS validation gated until public) | hassfest / add-on linter | ✅ `home-assistant.yml` |
| Integration in Home Assistant | `biscuit_recon` loaded into a real Home Assistant core: set-up and the per-entry key, the Bluetooth notify path and its limits, connection life cycle, entities, services and what they refuse, diagnostics; the options flow with the terms step (nothing is armed or recorded until the terms are accepted by name, the acceptance is per device, region and terms version, and a damaged acceptance record is never an acceptance and is never added to); the three interlocks at the moment an attack command is sent; the acceptance record on disk on its own | `tests/ha_integration/` (pytest-homeassistant-custom-component) | ✅ `home-assistant.yml`, coverage floor 95% |
| Adapter layers (remaining) | `biscuit_recon` config flow and onboarding probe; `webui_app` request handlers | *roadmap* | ⏳ |
| Integration | BLE and serial transports against a peer (the MQTT connection layer is covered by the broker tests above, and MQTT over mutual TLS by the add-on image job) | *roadmap* (Priority 3) | ⏳ |
| Hardware-in-the-loop | A real Biscuit via adapter or ESPHome proxy | *roadmap* (Priority 3) | ⏳ isolated runner |

## Coverage policy

Coverage is **measured on the hardware-independent core** — the protocol
parser, command validation, catalogue and identity modules — which is the
security-sensitive, unit-testable surface, and on the MQTT publisher, which is
tested against a real broker. The gate (`pyproject.toml`, `fail_under`) sits at
85% against that set; it is at ~96%. Without the `mosquitto` binary the broker
tests are skipped and a local run falls below the gate; CI installs the broker
and fails if it is missing.

The wardrive receiver has its own gate in `ci.yml`
(`--cov=wardrive_receiver --cov-fail-under=83`; currently ~84%). It measures the
whole package, the upload service included (its modules are at 93% or above,
except the process wiring in `server.py`). The floor sits below the bridge's
because `database.py` and `enrichment.py` arrived with thinner tests; it
ratchets up to 85% as they gain unit tests and must never be lowered.

The receiver service tests are written against properties, and each security
control was checked by breaking it on purpose and confirming a test fails. A
new control in the upload path needs a test that fails without it.

The I/O and transport layers (`ble_transport`, `uart_reader`, `webui`,
`webui_app`, `runner`, `config`) are **excluded from the coverage gate**
because they require a BLE or serial peer or an HTTP harness. They are
validated by integration and hardware-in-the-loop tests (see the
[roadmap](ROADMAP.md)). As those land, the modules are folded back into the
measured set and the threshold raised.

The Home Assistant suite measures the integration's own modules
(`tests/ha_integration/.coveragerc`; the vendored core is measured at its
source) and fails below **95%**. It stands at 99%: the config flow, the
options flow and the acceptance record are covered in full, and what is left
is defensive code a test cannot reach through the integration's own interface.

Coverage is a signal, not a proof: it is used alongside meaningful assertions,
regression tests and review. Crash-inducing fuzz inputs (Priority 3) are
retained as regression cases.

## Running locally

```bash
pip install -r requirements-dev.txt -r bridge/requirements.txt -r receiver/requirements.txt
pytest --cov                 # bridge unit tests + coverage gate
pytest receiver/tests --cov=wardrive_receiver --cov-fail-under=83
pytest bridge/tests/test_core_sync.py   # core-sync only
```

The MQTT connection tests need the broker binary (`apt-get install mosquitto`,
`brew install mosquitto`); each test starts its own on a loopback port.

On Ubuntu 25.04 and later, AppArmor confines `/usr/sbin/mosquitto` to the
configuration under `/etc/mosquitto`, so a test broker cannot read the files
pytest writes for it and fails with "Unable to open config file". Leave the
profile on and add one rule through its own extension point, as CI does:

```bash
echo 'owner /tmp/pytest-of-*/** rwk,' | sudo tee /etc/apparmor.d/local/mosquitto
sudo apparmor_parser --replace /etc/apparmor.d/mosquitto
```

The Home Assistant suite needs its own environment, because the harness pins
its own pytest and a full Home Assistant core (Python 3.14 for the pinned
release):

```bash
python3.14 -m venv .venv-ha && . .venv-ha/bin/activate
pip install -r requirements-ha-test.txt
python scripts/ha_test_requirements.py > ha-components.txt   # Bluetooth stack
pip install -r ha-components.txt
pytest -c tests/ha_integration/pytest.ini tests/ha_integration
```

`scripts/ha_test_requirements.py` reads the requirements of the Home Assistant
components the integration depends on from the installed core's own manifests,
so the Bluetooth stack under test is the one that release ships. The harness
fails a test that leaves a timer or task behind, which is how the suite shows
that unloading the entry cancels the pending entity update.

See `CONTRIBUTING.md` for the full local-check list.
