# Terms of use — first-run legal acknowledgement

This directory holds the **first-run terms-of-use / legal acknowledgement**
that a Home Assistant user must read and explicitly accept once per Biscuit
device before any offensive countermeasure command can be armed or run. It is
one of the project's three interlocks for offensive capability:

1. **First-run terms acceptance** (this document) — once per device, recorded
   permanently.
2. **Master switch** (`attacks_enabled`) — off by default; cannot be armed until
   the terms are accepted.
3. **Per-invocation confirmation** — every single offensive command still
   requires an explicit confirm matching the command key, and is audit-logged.

See `docs/legal-interlock.md` for the full control model and how each condition
is enforced at each phase.

> [!WARNING]
> **These documents are templates, not vetted legal advice.**
> They were drafted to be clear and to point at the right legislation, but they
> have **not** been reviewed by a qualified lawyer. Before you distribute this
> software to anyone else, or rely on these terms, have them reviewed by a
> solicitor/attorney qualified in the relevant jurisdiction. Anthropic's Claude
> drafted them at the owner's request; they do not constitute legal advice and
> no solicitor–client relationship is created by them.

## Layout and versioning

```text
legal/terms/<region>/v<N>.md
```

- `<region>` is a supported region code (see below).
- `v<N>.md` is an immutable, numbered version. **Never edit a published
  version in place.** To change the wording, add `v<N+1>.md` and bump the
  region's current version in `bridge/biscuit_bridge/legal.py`.
- The exact bytes of each published version are anchored by a SHA-256 hash in
  `bridge/biscuit_bridge/legal.py` (`TERMS`). An acceptance records that hash,
  so every acceptance is provably tied to the precise text that was shown. If a
  file is edited after publication, the hash check fails loudly and the text is
  refused — this is deliberate.

Regenerate/verify the anchors after any change:

```bash
python scripts/terms_hash.py --check     # verify files match legal.py
python scripts/terms_hash.py             # print hashes to paste into legal.py
```

## Supported regions

| Code            | Applies to                                             |
|-----------------|--------------------------------------------------------|
| `uk_eu`         | United Kingdom and EU/EEA member states                |
| `us`            | United States                                          |
| `international` | Fallback for anywhere not covered above                |

Country/locale codes are mapped to a region by `legal.normalise_region()`.
Add a region by creating `legal/terms/<code>/v1.md`, adding it to `TERMS` and
`normalise_region()` in `legal.py`, and re-syncing the vendored core.

## Why acceptance is per device and permanent

The acknowledgement is about the operator's lawful authority to use offensive
capability against third parties. Recording it per device, permanently, and in
a tamper-evident ledger gives an auditable answer to "who accepted what terms,
for which device, under which region, and when" — the traceability the owner
requires.
