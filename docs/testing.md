# Testing strategy

Testing follows the project engineering standard: quality analysis, security
analysis and functional testing run as independent CI gates, and a green build
is treated as necessary but not sufficient for correctness.

## Layers

| Layer | What it covers | Where | Runs in CI |
| --- | --- | --- | --- |
| Unit (hardware-independent) | Protocol parser, command validation, catalogue, identity/pseudonymity | `bridge/tests/` (pytest) | ✅ `ci.yml` |
| Core-sync | Vendored core copies are byte-identical to the bridge source | `bridge/tests/test_core_sync.py` + `scripts/sync_core.sh` | ✅ `ci.yml` |
| Static analysis | Lint (Ruff), types (mypy), Python SAST (Bandit) | repo-wide | ✅ `ci.yml`, `security.yml` |
| Secret scanning | Credentials in tree and history | Gitleaks | ✅ `security.yml` |
| Distribution validation | Integration manifest, HACS, add-on config | hassfest / HACS / add-on linter | ✅ `home-assistant.yml` |
| Integration | BLE/serial/MQTT transports against a peer | *roadmap* (Priority 3) | ⏳ |
| Hardware-in-the-loop | A real Biscuit via adapter or ESPHome proxy | *roadmap* (Priority 3) | ⏳ isolated runner |

## Coverage policy

Coverage is **measured on the hardware-independent core** — the protocol
parser, command validation, catalogue and identity modules — which is the
security-sensitive, unit-testable surface. The gate (`pyproject.toml`,
`fail_under`) currently sits at 85% against that set; the core is at ~93%.

The I/O and transport layers (`ble_transport`, `uart_reader`, `mqtt_publisher`,
`webui`, `runner`, `config`) are **excluded from the coverage gate** because
they require a BLE/serial/MQTT peer. They are validated by integration and
hardware-in-the-loop tests (Priority 3). As those land, the modules are folded
back into the measured set and the threshold raised.

Coverage is a signal, not a proof: it is used alongside meaningful assertions,
regression tests and review. Crash-inducing fuzz inputs (Priority 3) are
retained as regression cases.

## Running locally

```bash
pip install -r requirements-dev.txt -r bridge/requirements.txt
pytest --cov                 # unit tests + coverage gate
pytest bridge/tests/test_core_sync.py   # core-sync only
```

See `CONTRIBUTING.md` for the full local-check list.
