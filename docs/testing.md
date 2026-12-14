# Testing strategy

Testing follows the project engineering standard: quality analysis, security
analysis and functional testing run as independent CI gates, and a green build
is treated as necessary but not sufficient for correctness.

## Layers

| Layer | What it covers | Where | Runs in CI |
| --- | --- | --- | --- |
| Unit (hardware-independent) | Protocol parser, command validation, catalogue, identity/pseudonymity, legal interlock, onboarding | `bridge/tests/` (pytest) | ✅ `ci.yml` |
| Unit (wardrive receiver core) | Upload parser and its resource limits, database, token registry and quotas, classification, enrichment, exports, device events | `receiver/tests/` (pytest) | ✅ `ci.yml` |
| Property-based fuzzing | Protocol parser against generated and malformed input | `bridge/tests/test_parser_fuzz.py` (Hypothesis); an Atheris harness under `bridge/tests/fuzz/` for local or isolated runs | ✅ `ci.yml` (Hypothesis) |
| Unified UI guard | Security headers and CSP on the `/app/` sub-app; source-level ban on HTML-string sinks in the frontend | `bridge/tests/test_webui_unified.py` | ✅ `ci.yml` |
| Core-sync | Vendored core copies are byte-identical to the bridge source | `bridge/tests/test_core_sync.py` + `scripts/sync_core.sh` | ✅ `ci.yml` |
| MQTT connection | The bridge against a real Mosquitto broker: starting with no broker and joining it later, an outage and the full restatement of retained state after it, refused credentials, a certificate that does not verify, clean shutdown and the Last Will, and the topic tree | `bridge/tests/test_mqtt_broker.py` (pytest + Mosquitto) | ✅ `ci.yml` |
| Version-sync | Integration manifest, add-on config and bridge package report the release version | `bridge/tests/test_version_sync.py` | ✅ `ci.yml` |
| Workflow shell syntax | Every workflow `run:` block parses (`bash -n`); the checker fails closed when it has nothing to check | `scripts/check_workflow_shell.py`, `bridge/tests/test_workflow_shell.py` | ✅ `quality.yml`, `ci.yml` |
| Static analysis | Lint (Ruff), types (mypy), Python SAST (Bandit, Semgrep) | repo-wide | ✅ `ci.yml`, `security.yml` |
| Dependency and configuration audit | Known-vulnerable dependencies, Dockerfile and config misconfiguration | OSV-Scanner, Trivy | ✅ `dependency-audit.yml` |
| Secret scanning | Credentials in tree and history | Gitleaks | ✅ `security.yml` |
| Distribution validation | Integration manifest, add-on config (HACS validation gated until public) | hassfest / add-on linter | ✅ `home-assistant.yml` |
| Adapter layers | `biscuit_recon` coordinator, config flow and diagnostics under a Home Assistant harness; `webui_app` request handlers | *roadmap* | ⏳ |
| Integration | BLE and serial transports against a peer | *roadmap* (Priority 3) | ⏳ |
| Hardware-in-the-loop | A real Biscuit via adapter or ESPHome proxy | *roadmap* (Priority 3) | ⏳ isolated runner |

## Coverage policy

Coverage is **measured on the hardware-independent core** — the protocol
parser, command validation, catalogue and identity modules — which is the
security-sensitive, unit-testable surface, and on the MQTT publisher, which is
tested against a real broker. The gate (`pyproject.toml`, `fail_under`) sits at
85% against that set; it is at ~96%. Without the `mosquitto` binary the broker
tests are skipped and a local run falls below the gate; CI installs the broker
and fails if it is missing.

The wardrive receiver core has its own gate in `ci.yml`
(`--cov=wardrive_receiver --cov-fail-under=72`; currently ~73%). The floor
starts below the bridge's because `database.py` and `enrichment.py` arrived with
thinner tests; it ratchets up to 85% as they gain unit tests and must never be
lowered.

The I/O and transport layers (`ble_transport`, `uart_reader`, `webui`,
`webui_app`, `runner`, `config`) are **excluded from the coverage gate**
because they require a BLE or serial peer or an HTTP harness. They are
validated by integration and hardware-in-the-loop tests (see the
[roadmap](ROADMAP.md)). As those land, the modules are folded back into the
measured set and the threshold raised.

Coverage is a signal, not a proof: it is used alongside meaningful assertions,
regression tests and review. Crash-inducing fuzz inputs (Priority 3) are
retained as regression cases.

## Running locally

```bash
pip install -r requirements-dev.txt -r bridge/requirements.txt
pytest --cov                 # bridge unit tests + coverage gate
pytest receiver/tests --cov=wardrive_receiver --cov-fail-under=72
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

See `CONTRIBUTING.md` for the full local-check list.
