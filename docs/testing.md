# Testing strategy

Testing follows the project engineering standard: quality analysis, security
analysis and functional testing run as independent CI gates, and a green build
is treated as necessary but not sufficient for correctness.

## Layers

| Layer | What it covers | Where | Runs in CI |
| --- | --- | --- | --- |
| Unit (hardware-independent) | Protocol parser, bounded line framing and rate gates (`stream.py`), command validation, catalogue, identity/pseudonymity, legal interlock, onboarding | `bridge/tests/` (pytest) | ✅ `ci.yml` |
| Transport framing | The BLE and UART transports and the runner's time-request reply, with the radio and serial port replaced | `bridge/tests/test_transport_framing.py` | ✅ `ci.yml` |
| Unit (wardrive receiver core) | Upload parser and its resource limits, database, token registry and quotas, classification, enrichment, exports, device events | `receiver/tests/` (pytest) | ✅ `ci.yml` |
| Property-based fuzzing | Protocol parser against generated and malformed input | `bridge/tests/test_parser_fuzz.py` (Hypothesis); an Atheris harness under `bridge/tests/fuzz/` for local or isolated runs | ✅ `ci.yml` (Hypothesis) |
| Unified UI guard | Security headers and CSP on the `/app/` sub-app; source-level ban on HTML-string sinks in the frontend | `bridge/tests/test_webui_unified.py` | ✅ `ci.yml` |
| Core-sync | Vendored core copies are byte-identical to the bridge source | `bridge/tests/test_core_sync.py` + `scripts/sync_core.sh` | ✅ `ci.yml` |
| Version-sync | Integration manifest, add-on config and bridge package report the release version | `bridge/tests/test_version_sync.py` | ✅ `ci.yml` |
| Workflow shell syntax | Every workflow `run:` block parses (`bash -n`); the checker fails closed when it has nothing to check | `scripts/check_workflow_shell.py`, `bridge/tests/test_workflow_shell.py` | ✅ `quality.yml`, `ci.yml` |
| Static analysis | Lint (Ruff), types (mypy), Python SAST (Bandit, Semgrep) | repo-wide | ✅ `ci.yml`, `security.yml` |
| Dependency and configuration audit | Known-vulnerable dependencies, Dockerfile and config misconfiguration | OSV-Scanner, Trivy | ✅ `dependency-audit.yml` |
| Secret scanning | Credentials in tree and history | Gitleaks | ✅ `security.yml` |
| Distribution validation | Integration manifest, add-on config (HACS validation gated until public) | hassfest / add-on linter | ✅ `home-assistant.yml` |
| Integration in Home Assistant | `biscuit_recon` loaded into a real Home Assistant core: set-up and the per-entry key, the Bluetooth notify path and its limits, connection life cycle, entities, services, diagnostics | `tests/ha_integration/` (pytest-homeassistant-custom-component) | ✅ `home-assistant.yml` |
| Adapter layers (remaining) | `biscuit_recon` config flow and onboarding probe; `webui_app` request handlers | *roadmap* | ⏳ |
| Integration | BLE/serial/MQTT transports against a peer | *roadmap* (Priority 3) | ⏳ |
| Hardware-in-the-loop | A real Biscuit via adapter or ESPHome proxy | *roadmap* (Priority 3) | ⏳ isolated runner |

## Coverage policy

Coverage is **measured on the hardware-independent core** — the protocol
parser, command validation, catalogue and identity modules — which is the
security-sensitive, unit-testable surface. The gate (`pyproject.toml`,
`fail_under`) sits at 85% against that set; the core is at ~96%.

The wardrive receiver core has its own gate in `ci.yml`
(`--cov=wardrive_receiver --cov-fail-under=72`; currently ~73%). The floor
starts below the bridge's because `database.py` and `enrichment.py` arrived with
thinner tests; it ratchets up to 85% as they gain unit tests and must never be
lowered.

The I/O and transport layers (`ble_transport`, `uart_reader`, `mqtt_publisher`,
`webui`, `webui_app`, `runner`, `config`) are **excluded from the coverage
gate** because they require a BLE/serial/MQTT peer or an HTTP harness. They are
validated by integration and hardware-in-the-loop tests (see the
[roadmap](ROADMAP.md)). As those land, the modules are folded back into the
measured set and the threshold raised.

The Home Assistant suite reports coverage of the integration's own modules
(`tests/ha_integration/.coveragerc`; the vendored core is measured at its
source). It has no gate yet: the connection class, entities, set-up and
diagnostics are covered, the config flow and onboarding probe are not, and the
gate is set when those tests land (see the [roadmap](ROADMAP.md)).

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
