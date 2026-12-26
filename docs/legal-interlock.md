# First-run legal interlock

Offensive countermeasures in this project are gated by **three independent
interlocks**. All three must be satisfied for any offensive command to execute.
This document describes them, how each is enforced at the right phase, and the
audit trail they produce.

They cover the 26 attack commands of the catalogue and no others. Which commands
transmit without being covered is listed in
[what the commands can do](command-catalogue.md#what-the-commands-can-do), and who
may use those in [who may use a command](command-catalogue.md#who-may-use-a-command).

> This document and the terms in `legal/terms/` are engineering/compliance
> framing and **templates** — not vetted legal advice. Have the terms reviewed
> by a qualified lawyer before distributing this software. See
> `legal/terms/README.md`.

## The three interlocks

| # | Interlock | Scope | Default | Where enforced |
|---|-----------|-------|---------|----------------|
| 1 | **First-run terms acceptance** | Once per device (per region + terms version) | Not accepted | `legal.py` registry + an immutable acceptance ledger |
| 2 | **Master switch** (`attacks_enabled`) | Per deployment/device | Off | Config option / add-on option |
| 3 | **Per-invocation confirmation** (`confirm` == command key) | Every single command | Required each time | `commands.plan()` |

Interlock 1 is the new first-run legal acknowledgement. It replaces the need to
re-accept the terms on every run — but it does **not** replace interlock 3: the
per-command confirmation is still required for every offensive command, every
time.

The decision lives in the shared, unit-tested core so both runtimes (the Home
Assistant custom integration and the add-on/bridge) enforce it identically:

```python
# commands.plan() — all three required, evaluated most-fundamental first
if spec.attack:
    if not terms_accepted:
        raise CommandError("terms_not_accepted")
    if not attacks_enabled:
        raise CommandError("attacks_disabled")
    if confirm != spec.key:
        raise CommandError("attack_requires_confirm")
```

## Enforcing the right condition at each phase

The owner's requirement is that *the appropriate condition is met at each
phase*. The interlocks map onto the lifecycle so that the relevant gate is
checked at the point it matters:

1. **First run / configuration phase.** Before the master switch can be armed,
   the region's terms of use must be read and explicitly accepted for that
   device. In the HA integration this is a mandatory step in the options flow:
   enabling `attacks_enabled` without a current acceptance on record routes the
   user through the terms step, and the switch cannot be armed until they
   accept. The standalone bridge records it with
   `python -m biscuit_bridge.accept_terms --config bridge.toml --accept --by "<name/role>"`,
   run from a checkout of this repository, which holds the texts. **The app
   cannot record it yet**, so on the app's own Bluetooth path this interlock
   stays closed and every offensive command is refused. The acceptance is
   written to the **immutable ledger** and mirrored to the **audit log**.

2. **Arming phase.** The master switch (`attacks_enabled`) is a deliberate,
   explicit action, off by default. It cannot be set without phase 1.

3. **Invocation phase.** Every offensive command must carry an explicit
   `confirm` equal to the command key. At this point the runtime **re-verifies**
   that first-run acceptance is still on record for the device and region (not
   only trusting that it was checked at configuration time) and that the master
   switch is armed — defence in depth. Every command is written to the
   [audit log](audit-log.md) before it is sent, and every refusal as well, with who
   asked and by which way in. An attack that cannot be written there is not sent.

A command is refused the moment any one condition is not met, with a specific
reason: `terms_not_accepted`, `attacks_disabled`, or `attack_requires_confirm`.
The one for an attack that cannot be put on record is `audit_unavailable`.

## Region-appropriate, versioned terms

The terms of use are worded appropriately for each region and versioned. The
canonical text lives at `legal/terms/<region>/v<N>.md`:

- `uk_eu` — United Kingdom & EU/EEA (Computer Misuse Act 1990 / Directive
  2013/40/EU, Investigatory Powers Act 2016 / national interception law,
  Wireless Telegraphy Act 2006 / RED, UK GDPR + DPA 2018 / EU GDPR + ePrivacy).
- `us` — United States (CFAA 18 U.S.C. §1030, Wiretap Act 18 U.S.C. §2511, FCC
  §333 interference rules, state law).
- `international` — fallback: lawful-authority and authorised-use-only framing
  with no jurisdiction-specific citations; the operator is responsible for
  their local law.

A region is selected per device (defaulting from the HA instance country, or the
add-on's `[legal].region`). Country codes and locales are mapped to a region by
`legal.normalise_region()`. Add a region by creating
`legal/terms/<code>/v1.md`, registering it in `legal.TERMS` and
`normalise_region()`, and re-syncing the vendored core.

Each published version is anchored to the SHA-256 of its canonical text in
`legal.TERMS`. An acceptance records that hash, so it is provably bound to the
exact wording shown. Editing a published file breaks the anchor and the text is
refused — change wording only by adding a new version. Verify anchors with
`python scripts/terms_hash.py --check`.

## The permanent, immutable audit record

On acceptance, two records are written:

1. **The acceptance ledger** (`biscuit-acceptance.jsonl`) — the permanent,
   per-device record. It is append-only and **hash-chained**: each entry links
   to the previous entry's hash, so truncation, reordering, or editing any past
   record is detectable (`legal.verify_chain`). Each record captures:

   - `device_id` — the Biscuit (BLE address in HA; node id in the add-on),
   - `region` and `terms_version` and `terms_sha256`,
   - `accepted_by` — who accepted (name/role),
   - `accepted_at` — UTC timestamp,
   - `source` and `interlock_version`,
   - `prev_hash` / `record_hash` — the chain links.

   The ledger is read **fail-closed**: if its integrity check fails, or the
   file cannot be read at all (a line that is not a JSON object, bytes that
   are not text, no permission), every device is treated as *not accepted* and
   offensive commands are refused, and audited as refused, until the ledger is
   restored. Nothing is ever appended to a ledger in that state: the terms step
   in Home Assistant says the acceptance could not be recorded, and the
   bridge's `accept_terms` command fails with an `AcceptanceError` that names
   the file and the reason.

2. **[The audit log](audit-log.md)** (`biscuit-audit.log`) — a `terms_accepted` line
   cross-referencing the ledger entry (including its `record_hash`), in the same
   log that every offensive command attempt is written to, so one log tells the
   whole story.

> **Hardening note.** The hash chain makes the ledger *tamper-evident*. For
> *tamper-resistant* (true WORM) storage, ship the ledger to append-only /
> immutable storage (e.g. an append-only log service, or read-only media) as a
> deployment control. This is recommended for high-assurance use.

## Required owner follow-up

- **Legal review** of every file in `legal/terms/` by a qualified lawyer in each
  relevant jurisdiction before distribution.
- A **CODEOWNERS** entry making `legal/` and `legal/terms/` owner-review-required
  (to be added alongside the repository's CODEOWNERS in the CI/governance
  workstream), so terms wording cannot change without explicit review.
