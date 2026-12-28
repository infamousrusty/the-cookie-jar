# The Cookie Jar

See, scan with and look after Biscuits from Home Assistant, one of them or a
fleet. It is one app to install; the app brings the Home Assistant integration it
needs.

This site is built from the Markdown under `docs/` with MkDocs. Start here:

- **[Quick start](quickstart.md)** — install the app, add a Biscuit, scan.
- **[Adding a Biscuit](onboarding.md)** — the claim, and taking over from Biscuit
  Recon.
- **[The app's interface](unified-ui.md)** — its pages, routes and safeguards.
- **[Architecture](architecture.md)** — components and how they fit together.
- **[BLE protocol](biscuit-ble-protocol.md)** — the confirmed control grammar.
- **[Command catalogue](command-catalogue.md)** — documented commands and the
  gated offensive subset.
- **[MQTT topics](mqtt-topics.md)** — the controller ↔ node data plane.
- **[Provisioning & OTA](provisioning-ota.md)** — bringing nodes online.
- **[Known limitations](known-limitations.md)** — what it does not do, or not yet.
- **[The first beta](beta.md)** — what it covers, and what a tester does.
- **[Security](security.md)** — threat model and controls.
- **[Legal & compliance](legal-compliance.md)** — lawful-use rules.
- **[Testing](testing.md)** — how the code is validated.
- **[Quality gates](security/quality-gates.md)** — vulnerability thresholds.
- **[Decisions](architecture/decisions/README.md)** — architecture decision
  records.

!!! warning "Security tool"
    This project can drive offensive radio capabilities on the underlying
    device. Those commands are gated and audited (see
    [the gating decision](architecture/decisions/0005-attack-command-gating.md));
    use them only where you are authorised to. Read the legal-compliance notes
    first.
