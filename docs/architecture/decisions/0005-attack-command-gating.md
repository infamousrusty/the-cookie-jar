---
status: accepted
date: 2026-12-13
deciders: infamousrusty
---

# 0005. Gate the offensive-command surface (defence in depth)

## Context and problem statement

The Biscuit firmware exposes offensive capabilities (deauthentication, beacon
and BLE spam, Evil Portal, karma, credential/handshake capture). The documented
command catalogue therefore includes attack syntax. These carry legal weight
(see `docs/legal-compliance.md`) and must never fire accidentally,
automatically, or on the default surface, while lawful scanning/observability
must remain easy.

## Decision drivers

- Scanning/observability is the default; attacks are the exception.
- No accidental or automated offensive transmission.
- Every attempt must be auditable.

## Considered options

- Expose all catalogue commands uniformly and rely on user discipline.
- Classify commands and apply graduated controls to the offensive subset.

## Decision outcome

Chosen option: "Graduated controls". Commands are classified in the catalogue
(`attack`, `audit`, `capture`, `active`). Offensive (`attack`) commands require
**all** of:

1. a **master switch**, default **off** (`attacks_enabled: false`);
2. an **explicit per-invocation confirmation** (the confirmation token must
   equal the command key); and
3. a **mandatory audit-log entry** of every attempt (allowed or refused).

Offensive commands are never on the default surface, never automated, and never
trigger-fired. `capture`/`audit` commands are audit-logged; scanning is
unrestricted. These controls are covered by unit tests
(`bridge/tests/test_attacks.py`).

### Consequences

- Good: three independent barriers before any offensive transmission; full
  audit trail.
- Good: lawful scanning is frictionless.
- Bad / trade-off: operators performing authorised offensive testing must
  enable the master switch and confirm each command — deliberate friction.
- Security impact: the primary safety and lawful-use control of the project;
  weakening it is a CODEOWNERS-reviewed, ADR-worthy change.

## More information

- `bridge/biscuit_bridge/catalogue.py`, `bridge/biscuit_bridge/commands.py`
- `docs/command-catalogue.md`, `docs/legal-compliance.md`, `docs/security.md`
