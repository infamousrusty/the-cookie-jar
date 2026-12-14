# Wardrive receiver

The `wardrive_receiver` package is the central ingest-and-index service for
wardriving uploads produced by Biscuit nodes. It is being folded into this
repository's single Home Assistant **add-on**, The Cookie Jar, alongside the
bridge (ingress admin UI, a separate bearer-token ingest port for nodes,
entities via MQTT discovery), under one engineering, CI and release standard.
See ADR-0006 and ADR-0007 under `docs/architecture/decisions/`.

## Provenance and licence

The core modules here were imported from
[`infamousrusty/wardrive-manager_haos`](https://github.com/infamousrusty/wardrive-manager_haos)
at commit `9fd9604` (integration v2.6.1) and are maintained here going forward.
The upstream repository shipped without a `LICENSE`; as part of this repository
the code is licensed under this repo's root **Apache-2.0** licence
(`../LICENSE`), resolving the review's licensing finding.

## The pure-logic core

Home-Assistant-independent and importable with no network or event loop:

| Module | Responsibility |
| --- | --- |
| `parser.py` | Strict, resource-bounded parsing of CSV / JSON / Biscuit DATA streams |
| `database.py` | SQLite schema, normalisation, migrations, queries, backup/restore |
| `security.py` | Hashed per-node token registry, token generation, rolling-hour quotas, export privacy |
| `classification.py` | Explainable, offline rule-based classification |
| `enrichment.py` | Offline IEEE OUI / Bluetooth SIG lookups |
| `lookup_lists.py` | Validation of administrator-managed enrichment lists |
| `exports.py` | CSV / JSON / KML serialisation with formula-injection mitigation |
| `events.py` | Pseudonymous first-seen device-event payloads (HMAC-keyed) |
| `models.py`, `saved_searches.py` | Canonical records and bounded saved-search filters |

Review findings fixed in this layer:

- **S1** — `parser.py` enforces record-count, line-length and JSON
  nesting-depth limits (`ParserLimits`); `parse_upload` returns the format, the
  records and the envelope metadata from a single load, and
  `database.ingest_upload_sync` accepts those records instead of parsing again.
- **S4** — device-event keys are HMAC-SHA256 under a per-install secret
  (`events.derive_device_key`), not a reversible plain digest.
- **S6** — the registry refuses trivially weak tokens (`token_is_strong`) and
  generates its own (`generate_token`, 256 bits).
- **S9** — `security.share_safe_export_privacy` adds SSID suppression and
  note-dropping to the existing MAC-redaction / coordinate-rounding profile.

## The service (`wardrive_receiver/service/`)

The runtime adapter: a process of its own (ADR-0006, ADR-0007) that serves the
upload endpoint for nodes and a local-only administration socket.

```bash
pip install -r receiver/requirements.txt
PYTHONPATH=receiver python -m wardrive_receiver serve --config receiver.toml
PYTHONPATH=receiver python -m wardrive_receiver add "Node North"   # prints the token once
PYTHONPATH=receiver python -m wardrive_receiver list
```

It is **not yet part of the add-on image**. Retention, quarantine and
first-seen events (the rest of the orchestrator) land first, then the image
runs it as a second service beside the bridge.

| Module | Responsibility |
| --- | --- |
| `settings.py` | TOML configuration with strict validation: unknown keys, wrong types and unsafe combinations stop the start |
| `ingest.py` | The upload endpoint and the order of its checks |
| `limits.py` | Per-peer lock-out and the receiver-wide request ceiling |
| `receiver.py` | Credentials, quotas, parse once, archive then index, all on a worker pool |
| `archive.py` | The raw archive: staged, flushed, renamed into place |
| `state.py` | Atomic, owner-only JSON state |
| `admin.py` | Node administration over a Unix socket |
| `server.py` | TLS, the two listeners, certificate reload, shutdown |
| `cli.py` | `serve`, and the client commands for the admin socket |

### Upload endpoint

`POST /api/biscuit_wardrive/v1/ingest` with `Authorization: Bearer <token>`.
The body is one capture: WiGLE CSV, Biscuit observations JSON, or a Biscuit
`DATA:` stream. `GET` on the same path is an authenticated reachability check
that spends none of the node's budget.

The path is the one the imported integration served. The response bodies below
are this implementation's; the upstream handlers were not available to copy, so
**a node or app that parses the response needs checking against it**.

A request is refused as early and as cheaply as possible, in this order:

| Step | Check | Refusal |
| --- | --- | --- |
| 1 | Arrived over TLS (directly, or vouched for by a configured proxy) | `403 https_required`, before any credential is read |
| 2 | Peer not locked out: 20 failed attempts a minute, counted per IPv4 address or IPv6 /64 | `429 too_many_failed_attempts` + `Retry-After`. A correct token is refused too (S6) |
| 3 | Bearer token matches a stored digest, compared in constant time | `401 unauthorized` |
| 4 | Node's hourly budget has room; receiver-wide ceiling; a free upload slot | `429 source_quota_exceeded`, `429 receiver_rate_limited`, `503 busy`, each with `Retry-After` |
| 5 | Budget spent and written to disk | `503 quota_state_unavailable` if the write fails (fail closed) |
| 6 | `Idempotency-Key` syntax; no `Content-Encoding`; declared length; body streamed against the cap and a deadline | `400`, `415`, `413 payload_too_large`, `408 body_timeout` |
| 7 | One parse, in a worker thread; archive quota; archive; index | `400 <parser code>`, `415`, `409 idempotency_key_reused`, `507 archive_quota_exceeded`, `500 storage_error` |

Success is `200` with `{"status": "accepted" | "duplicate", "upload_id",
"records", "format", "sha256"}`.

Properties worth knowing:

- **`Expect: 100-continue` is answered only after step 5.** An unauthenticated
  client is never invited to send its body.
- **Idempotency is transactional.** With an `Idempotency-Key`, the upload id is
  derived from the node and the key, so replay detection is the index's own
  primary key. A replay returns `duplicate`; the same key with different bytes
  is `409`. There is no separate idempotency table to fall out of step, and a
  key is remembered for as long as its upload is retained. Without a key,
  identical uploads are stored twice: nodes should send one.
- **A `5xx` means nothing was stored.** If indexing fails the archived upload is
  removed again, so a retry cannot duplicate it. An upload archived just before
  a crash is indexed at the next start, before the listener opens.
- **The archive is not walked per upload (S2).** Its size is measured once at
  start and kept as a running total.
- **A token rotated or revoked while a body is arriving stores nothing.** The
  credential is re-checked after the body, immediately before the upload is
  stored.
- **Bodies are not decompressed.** A `Content-Encoding` other than `identity`
  is `415`, so the size cap always applies to the bytes the parser will see.
- **Logs carry no token, no digest and no captured data.** Accepted uploads log
  ids and counts; a guessing run logs one line per lock-out, not one per
  attempt. There is no access log.

### Tokens

Tokens are generated by the service (`secrets.token_urlsafe(32)`), returned
once by the command that creates or rotates them, and stored only as SHA-256
digests in `sources.json` (S6, S7). There is no way to choose a token and no
way to read one back.

Node administration goes through the admin socket, a Unix socket (mode 0600 in
a directory the service requires to be 0700 and its own). There is no network
path to it. The service is the only writer of the credential state: a change is
made on a copy, written to disk, and only then put into effect, so memory and
disk never disagree about which tokens work.

### Configuration

```toml
[ingest]
host = "127.0.0.1"            # default; an IP address to bind
port = 8443
tls_cert = "/ssl/fullchain.pem"   # serve TLS directly (both or neither)
tls_key = "/ssl/privkey.pem"
require_https = true          # default
trusted_proxies = []          # CIDR ranges whose X-Forwarded-* are believed
max_payload_mib = 10          # 1 to 100
max_concurrent = 2            # 1 to 8 uploads in memory at once
aggregate_per_minute = 120    # 10 to 600
body_timeout = 120            # seconds, 5 to 900

[storage]
data_dir = "/data/receiver"
max_archive_mib = 2048        # 64 to 102400

[admin]
socket = "/run/wardrive-receiver/admin.sock"
```

With `require_https` on, the service will not start unless it has a
certificate or a trusted proxy: a listener that could never accept an upload is
a misconfiguration, not a secure default. A renewed certificate is picked up
within five minutes without a restart.

Behind a reverse proxy, list the proxy in `trusted_proxies`. Only then are
`X-Forwarded-For` (right-most address that is not itself a proxy) and
`X-Forwarded-Proto` (last value) used; from anyone else they are ignored. A
range that would trust every address is refused. RFC 7239 `Forwarded` is not
read.

### Known limits

- Parsing is CPU-bound and runs in a worker thread of this process. A large
  upload can slow other uploads while it is parsed. That is why the receiver is
  not in the bridge's process: it cannot stall node control.
- Memory is bounded by `max_concurrent` × `max_payload_mib` plus the parser's
  working set, which for JSON is several times the payload. Raise either with
  the host's memory in mind.
- Idle and half-sent connections are closed after 15 seconds, which needs
  aiohttp 3.14.4 or newer (`requirements.txt`, and a test pins it). There is no
  cap on the number of simultaneous connections; for exposure to the internet,
  put a reverse proxy in front.
- An upload with a valid format and no records is accepted and stored (a drive
  that saw nothing is a legitimate export).

## Still to come

The rest of the adapter, in order: the orchestrator's retention purge on a
timer, quarantine for unreadable archives and first-seen device events (S2
remainder, S10); running the service in the add-on image; the admin API under
`data/*` with MQTT-discovery entities and split diagnostics (S3); lookup-list
pinning (S8).

## Coverage

The receiver tests run under this repo's CI with a dedicated coverage gate
(`--cov=wardrive_receiver --cov-fail-under=80`). The floor sits below the
bridge's 85% and ratchets up as `database.py` and `enrichment.py` gain unit
tests. See `../docs/testing.md`.
