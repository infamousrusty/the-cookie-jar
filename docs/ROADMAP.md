# Roadmap

Planned work that is intentionally deferred. Items here are not yet
implemented; they record decisions so the context is not lost.

## Validation

### Hardware-in-the-loop (HIL) validation — *deferred*

End-to-end validation against real Biscuit hardware and a live Home Assistant
instance is **deferred**. The owner will independently validate Biscuit devices
and Home Assistant for now, so automated HIL is not a near-term dependency.

When picked up, HIL should cover:

- a real BLE run against a Biscuit over both paths (local adapter **and**
  ESPHome Bluetooth Proxy, proxy-only);
- the custom integration against a live HA instance (config flow, services,
  sensors, binary sensor, diagnostics);
- confirmation of ESP32-C5 ESPHome support and board pin-outs for the
  recon-node firmware;
- the first-run legal interlock exercised on hardware (acceptance recorded,
  attack refused until all three interlocks are satisfied).

This unblocks raising the coverage floor on the I/O layers (`ble_transport`,
`uart_reader`, `mqtt_publisher`, `runner`, `webui`, `config`) that are currently
excluded from the coverage gate pending integration/HIL tests.

## Features

### Incoming-data endpoints — *deferred*

Ingesting data *into* the fleet from external/incoming endpoints is roadmap, not
current scope. The present system is observation-and-control outbound to
Biscuits plus telemetry to Home Assistant.

### Add-on web-form terms acceptance — *planned*

The Home Assistant custom integration captures the first-run legal acceptance
interactively in its config flow. The standalone bridge / add-on currently
records acceptance via a headless CLI
(`python -m biscuit_bridge.accept_terms`). A guided web-form acceptance in the
add-on UI (`webui.py`) is planned so add-on operators get the same interactive
experience.

## Cross-references

- The **dev → staging → main release flow** and repository governance settings
  (branch protection, environments, best-practice/defence-in-depth repo
  configuration) are being implemented in the CI/security-standard workstream
  (see `SECURITY.md` and the GitHub Actions standard), not here, to avoid
  duplicating that effort.
