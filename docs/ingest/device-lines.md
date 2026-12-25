# Device lines: JSON by schema version

!!! info "Status: design, not yet implemented"

## 1. Summary

A small JSON format, one object a line, that any firmware or script can print.
A board that speaks it needs no adapter of its own: the app reads the declared
schema and version and picks the matching decoder. The
[gateway's](bluetooth-gateway.md) built-in scan uses it.

It works over every route that carries lines, and as a file.

## 2. The format

```json
{"schema":"cookiejar.lines","v":1,"t":"hello","fw":"gateway","ver":"0.1.0","board":"esp32c6"}
{"t":"wifi","ms":15230,"mac":"02:00:00:00:00:01","ssid_hex":"6578616d706c65","rssi":-61,"ch":36,"auth":"WPA2_PSK"}
{"t":"ble","ms":15310,"mac":"02:00:00:00:00:02","name_hex":"","rssi":-78,"addr_type":"random"}
{"t":"status","ms":60000,"dropped":0}
```

| Line | Purpose |
| --- | --- |
| `hello` | First line, and on request. Names the schema, its version and the sender |
| `wifi`, `ble` | One observation. Becomes a [live observation v1](../contracts/README.md) |
| `status` | Counters |
| `error` | A code from a fixed list. No free text |

Rules:

- **Names are hex.** A name taken from the air cannot break the line or imitate
  another field.
- The sender gives raw addresses; the app applies the operator's privacy setting
  before anything is stored or shown. A sender does not hash on its own, because
  its hashes would match nothing else.
- `ms` is time since start, `ts` a UTC time for senders with a clock.
- At most 512 bytes a line, nesting of one level, no repeated keys.
- Coordinates are optional, and only accepted with their accuracy.

## 3. Versions

- The schema is published as JSON Schema beside the other contracts, generated
  from the Python code and checked in CI.
- Within a version, changes only add. Unknown fields are ignored, unknown line
  types are counted and dropped
  ([ADR-0024](../architecture/decisions/0024-contract-versioning.md)).
- An unknown schema or version is **refused with a clear message**. Nothing is
  guessed.
- Version 2 would get its own decoder beside version 1.

## 4. Other people's JSON

Some tools print JSON of their own. Each gets a named decoder in the same table:

| Schema | Source | Status |
| --- | --- | --- |
| `cookiejar.lines` 1 | The gateway, own scripts | This page |
| `biscuit-observations` 1 | Biscuit export | Exists in the receiver |
| `evil-m5.wifi` | Evil-M5 console | [DEV-04](../devices/evil-m5.md) |
| `readsb.aircraft`, `rtl_433` | SDR decoders | [SDR](sdr.md) |

When a format does not name itself, the operator chooses it. The app does not
recognise a format by its shape on a live link. The receiver's existing upload
route does accept plain lists of records, and that stays as it is.

Decoders are part of the repository, reviewed and tested. The app does not load
decoders or mappings from elsewhere at run time.

## 5. Work

1. Schema, decoder and tests, including a fuzz test of the decoder.
2. A small reference sender in Python for tests and for people who write their
   own.

## 6. Accepted when

- The example above gives two correct observations.
- An unknown version, a line that is too long, a repeated key and a hostile name
  are each refused or neutralised, with a test.
- The same lines give the same observations over a cable, over the gateway and
  from a file.
