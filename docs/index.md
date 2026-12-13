# the-cookie-jar

Home Assistant-controlled reconnaissance fleet for the "Biscuit" family of
devices, plus an add-on RF board design for proximity DIY C5 nodes.

This site is built from the Markdown under `docs/` with MkDocs. Start here:

- **[Architecture](architecture.md)** — components and how they fit together.
- **[BLE protocol](biscuit-ble-protocol.md)** — the confirmed control grammar.
- **[Command catalogue](command-catalogue.md)** — documented commands and the
  gated offensive subset.
- **[MQTT topics](mqtt-topics.md)** — the controller ↔ node data plane.
- **[Provisioning & OTA](provisioning-ota.md)** — bringing nodes online.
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
